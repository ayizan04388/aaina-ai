import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

# Tests kabhi asli database, email ya Gemini ko nahi chhute
os.environ.update(
    GEMINI_API_KEY="test-key",
    MAIL_URL="",
    MAIL_SECRET="",
    DATABASE_URL=os.getenv("TEST_DATABASE_URL", ""),
    ALLOW_REGISTER="1",
    ALLOW_DEMO="1",
    ENABLE_DOCS="0",
    COOKIE_SECURE="0",
)

from fastapi.testclient import TestClient  # noqa: E402
from google.genai import errors, types  # noqa: E402

from app import auth, config, db, main  # noqa: E402
from app.limits import Limiter  # noqa: E402
from app.mailer import MailError, send_mail  # noqa: E402
from app.tools import run_tool  # noqa: E402

PASSWORD = "testpass12345"
A, B = "a@example.com", "b@example.com"


class FakeGemini:
    """Pehle se likhe jawab deta hai; tuple matlab tool call."""

    def __init__(self):
        self.script, self.seen = [], []
        self.models = self

    def generate_content(self, model, contents, config):
        self.seen.append(contents)
        item = self.script.pop(0) if self.script else "ok"
        if isinstance(item, Exception):
            raise item
        if isinstance(item, tuple):
            call = types.FunctionCall(id="c1", name=item[0], args=item[1])
            part = types.Part(function_call=call)
        else:
            part = types.Part(text=item)
        content = types.Content(role="model", parts=[part])
        return types.GenerateContentResponse(
            candidates=[types.Candidate(content=content)]
        )

    def tool_result(self):
        return self.seen[-1][-1].parts[0].function_response.response


@pytest.fixture(autouse=True)
def gemini(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    db.init_db()
    with db.get_db() as conn:
        for table in ("users", "codes", "login_locks", "usage_counts"):
            conn.execute(f"DELETE FROM {table}")
    for name, old in vars(auth).items():
        if isinstance(old, Limiter):
            monkeypatch.setattr(auth, name, Limiter(old.limit, old.window))
    monkeypatch.setattr(main, "chat_limit", Limiter(20, 60))
    fake = FakeGemini()
    monkeypatch.setattr(main, "client", fake)
    return fake


@pytest.fixture(autouse=True)
def inbox(monkeypatch):
    mails = []
    monkeypatch.setattr(auth, "send_mail", lambda to, code="": mails.append((to, code)))
    return mails


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(auth, "code_gap", Limiter(100, 60))


def new():
    return TestClient(main.app)


def code_in(mail):
    assert re.fullmatch(r"\d{6}", mail[1])
    return mail[1]


def wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


def signup(client, email):
    return client.post("/signup", json={"email": email, "adult": True})


def verify(client, email, code, password=PASSWORD):
    body = {"email": email, "code": code, "password": password}
    return client.post("/signup/verify", json=body)


def login(client, email, password=PASSWORD):
    return client.post("/login", json={"email": email, "password": password})


def say(client, text="hello"):
    return client.post("/chat", json={"message": text})


def one(sql):
    with db.get_db() as conn:
        return conn.execute(sql).fetchone()


@pytest.fixture
def user(inbox):
    def make(email):
        client = new()
        assert signup(client, email).status_code == 200
        assert verify(client, email, code_in(inbox[-1])).status_code == 201
        return client

    return make


# ---- signup with email code ----
def test_signup_logs_in_and_hashes_password(user):
    client = user("Guru@Example.com ")
    assert client.get("/me").json() == {"email": "guru@example.com", "demo": False}
    stored = one("SELECT password_hash FROM users")["password_hash"]
    assert stored.startswith("$argon2id$") and PASSWORD not in stored


def test_no_account_without_right_code(inbox):
    client = new()
    signup(client, A)
    code = code_in(inbox[-1])
    assert code not in one("SELECT code_hash FROM codes")["code_hash"]
    assert verify(client, A, wrong(code)).status_code == 400
    assert verify(client, B, code).status_code == 400
    assert one("SELECT COUNT(*) AS n FROM users")["n"] == 0


def test_code_dies_after_five_wrong_tries(inbox):
    client = new()
    signup(client, A)
    code = code_in(inbox[-1])
    for _ in range(5):
        assert verify(client, A, wrong(code)).status_code == 400
    assert verify(client, A, code).status_code == 400


def test_code_expires_and_works_once(inbox, no_wait):
    client = new()
    signup(client, A)
    with db.get_db() as conn:
        conn.execute("UPDATE codes SET expires_at = 1")
    assert verify(client, A, code_in(inbox[-1])).status_code == 400
    signup(client, A)
    code = code_in(inbox[-1])
    assert verify(client, A, code).status_code == 201
    assert verify(new(), A, code).status_code == 400


def test_signup_code_cannot_reset_password(user, inbox, no_wait):
    user(A)
    signup(new(), A)
    assert inbox[-1] == (A, "")  # malik ko khabar, code nahi
    body = {"email": A, "code": "000000", "password": "newpass12345"}
    assert new().post("/password/reset", json=body).status_code == 400


def test_signup_does_not_reveal_accounts(user, no_wait):
    user(A)
    r1, r2 = signup(new(), A), signup(new(), B)
    assert (r1.status_code, r1.json()) == (r2.status_code, r2.json())


@pytest.mark.parametrize("body", [
    {"email": "nope", "adult": True},
    {"email": "a@b", "adult": True},
    {"email": "a@example.com\nBcc: x@example.com", "adult": True},
    {"email": A},
    {"email": A, "adult": False},
])
def test_signup_rules(body, inbox):
    assert new().post("/signup", json=body).status_code == 422
    assert inbox == []


def test_codes_are_limited(inbox):
    client = new()
    assert signup(client, A).status_code == 200
    assert signup(client, A).status_code == 429  # 1 minute ruko
    codes = [signup(client, f"u{i}@example.com").status_code for i in range(12)]
    assert codes.count(200) <= 9 and codes[-1] == 429


def test_signup_can_be_closed(monkeypatch):
    monkeypatch.setattr(config, "ALLOW_REGISTER", False)
    assert signup(new(), A).status_code == 403


def test_mail_failure_is_clear(monkeypatch):
    def broken(*_):
        raise MailError("SECRET")

    monkeypatch.setattr(auth, "send_mail", broken)
    r = signup(new(), A)
    assert r.status_code == 503 and "SECRET" not in r.text


@pytest.fixture
def google(monkeypatch):
    """Nakli Google: POST par redirect, phir GET par jawab, jaise asli mein hota hai."""
    seen, reply = [], {"body": b'{"ok":true}'}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            self.send_response(302)
            self.send_header("location", "/answer")
            self.end_headers()

        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(reply["body"])

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "MAIL_URL", f"http://127.0.0.1:{server.server_port}/exec")
    monkeypatch.setattr(config, "MAIL_SECRET", "s3")
    yield seen, reply
    server.shutdown()


def test_mail_goes_through_google(google):
    send_mail(A, "012345")
    assert google[0] == [{"secret": "s3", "to": A, "code": "012345"}]


@pytest.mark.parametrize("body", [b'{"ok":false}', b"<html>login</html>", b"[]"])
def test_google_refusal_is_an_error(google, body):
    google[1]["body"] = body
    with pytest.raises(MailError):
        send_mail(A, "012345")


def test_daily_email_limit(google, monkeypatch):
    monkeypatch.setattr(config, "DAILY_EMAILS", 1)
    send_mail(A, "012345")
    with pytest.raises(MailError):
        send_mail(A, "012345")
    assert len(google[0]) == 1


# ---- login and password ----
def test_login_locks_for_hours_after_five_wrong_tries(user):
    user(A)
    client = new()
    assert [login(client, A, "galat").status_code for _ in range(5)] == [401] * 5
    assert login(client, A).status_code == 423  # sahi password bhi nahi chalega
    left = one("SELECT expires_at FROM login_locks")["expires_at"] - time.time()
    assert 2.9 * 3600 < left <= 3 * 3600
    with db.get_db() as conn:
        conn.execute("UPDATE login_locks SET expires_at = 1")
    assert login(client, A).status_code == 200


def test_right_password_clears_the_count(user):
    user(A)
    for _ in range(2):
        assert [login(new(), A, "galat").status_code for _ in range(4)] == [401] * 4
        assert login(new(), A).status_code == 200


def test_reset_opens_the_lock(user, inbox, no_wait):
    user(A)
    for _ in range(6):
        login(new(), A, "galat")
    new().post("/password/forgot", json={"email": A})
    body = {"email": A, "code": code_in(inbox[-1]), "password": "newpass12345"}
    assert new().post("/password/reset", json=body).status_code == 200
    assert login(new(), A, "newpass12345").status_code == 200


def test_unknown_email_gets_same_answer(user):
    user(A)
    r1, r2 = login(new(), A, "galat"), login(new(), B, "galat")
    assert (r1.status_code, r1.json()) == (r2.status_code, r2.json())


def test_reset_changes_password_and_ends_old_logins(user, inbox, no_wait):
    old = user(A)
    client = new()
    assert client.post("/password/forgot", json={"email": A}).status_code == 200
    body = {"email": A, "code": code_in(inbox[-1]), "password": "newpass12345"}
    assert client.post("/password/reset", json=body).status_code == 200
    assert old.get("/me").status_code == 401
    assert client.get("/me").status_code == 200
    assert login(new(), A).status_code == 401
    assert login(new(), A, "newpass12345").status_code == 200


def test_forgot_does_not_reveal_accounts(user, inbox, no_wait):
    user(A)
    count = len(inbox)
    r = new().post("/password/forgot", json={"email": B})
    assert (r.status_code, r.json()) == (200, {"sent": True}) and len(inbox) == count


def test_cookie_is_protected(user, monkeypatch):
    user(A)
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    cookie = login(new(), A).headers["set-cookie"].lower()
    assert all(x in cookie for x in ("httponly", "samesite=strict", "secure"))


def test_token_is_not_stored_and_dies_on_logout(user):
    client = user(A)
    token = client.cookies["session"]
    assert one("SELECT token_hash FROM sessions")["token_hash"] != token
    client.post("/logout")
    client.cookies.set("session", token)
    assert say(client).status_code == 401


def test_expired_session_is_refused(user):
    client = user(A)
    with db.get_db() as conn:
        conn.execute("UPDATE sessions SET expires_at = 1")
    assert say(client).status_code == 401


@pytest.mark.parametrize("method,path", [
    ("POST", "/chat"), ("GET", "/history"), ("DELETE", "/history"),
    ("GET", "/me"), ("POST", "/account/delete"),
])
def test_login_needed(method, path):
    assert new().request(method, path, json={"message": "x"}).status_code == 401


def test_delete_account_removes_everything(user, gemini):
    client, other = user(A), user(B)
    gemini.script = [("add_note", {"content": "x"}), "saved"]
    say(client)
    say(other)
    assert client.post("/account/delete", json={"password": "galat"}).status_code == 403
    assert client.post("/account/delete", json={"password": PASSWORD}).status_code == 200
    assert client.get("/me").status_code == 401
    assert one("SELECT COUNT(*) AS n FROM notes")["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM messages")["n"] == 2  # sirf doosre user ke
    assert other.get("/me").status_code == 200


def test_client_ip(monkeypatch):
    request = SimpleNamespace(
        headers={"cf-connecting-ip": "9.9.9.9"}, client=SimpleNamespace(host="1.1.1.1")
    )
    assert auth.client_ip(request) == "1.1.1.1"  # laptop par header par bharosa nahi
    monkeypatch.setattr(config, "ON_RENDER", True)
    assert auth.client_ip(request) == "9.9.9.9"


# ---- demo and daily limits ----
def test_demo_has_few_messages_and_leaves_nothing():
    client = new()
    assert client.post("/demo").status_code == 201
    assert client.get("/me").json() == {"email": None, "demo": True, "left": 8}
    assert say(client).json()["left"] == 7
    client.delete("/history")  # chat mitane se limit wapas nahi milti
    assert [say(client).status_code for _ in range(8)] == [200] * 7 + [403]
    client.post("/logout")
    assert one("SELECT COUNT(*) AS n FROM users")["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM messages")["n"] == 0


def test_old_demos_are_cleaned(user):
    new().post("/demo")
    with db.get_db() as conn:
        conn.execute("UPDATE sessions SET expires_at = 1")
    user(A)
    assert one("SELECT COUNT(*) AS n FROM users")["n"] == 1


def test_demo_is_limited_per_ip():
    client = new()
    assert [client.post("/demo").status_code for _ in range(6)] == [201] * 5 + [429]


def test_daily_limits(user, gemini, monkeypatch):
    a, b = user(A), user(B)
    monkeypatch.setattr(config, "DAILY_CHATS_PER_USER", 2)
    monkeypatch.setattr(config, "DAILY_CHATS", 3)
    assert [say(a).status_code for _ in range(3)] == [200, 200, 429]
    assert [say(b).status_code for _ in range(2)] == [200, 503]
    assert len(gemini.seen) == 3


# ---- chat ----
def test_chat_remembers_and_deletes(user, gemini):
    client = user(A)
    say(client, "pehla")
    say(client, "doosra")
    assert [c.parts[0].text for c in gemini.seen[-1]] == ["pehla", "ok", "doosra"]
    assert client.delete("/history").json() == {"deleted": 4}
    assert client.get("/history").json() == {"messages": []}


def test_users_never_see_each_other(user, gemini):
    a, b = user(A), user(B)
    gemini.script = [("add_note", {"content": "raaz"}), "saved"]
    say(a, "note karo")
    note_id = gemini.tool_result()["saved_note_id"]
    assert b.get("/history").json() == {"messages": []}
    gemini.script = [("list_notes", {}), "x"]
    say(b)
    assert gemini.tool_result() == {"notes": []}
    gemini.script = [("delete_note", {"note_id": note_id}), "x"]
    say(b)
    assert gemini.tool_result() == {"deleted": False}
    b.delete("/history")
    assert len(a.get("/history").json()["messages"]) == 2


def test_gemini_error_hides_details(user, gemini):
    client = user(A)
    gemini.script = [errors.APIError(500, {"error": {"message": "SECRET DETAIL"}})]
    r = say(client)
    assert r.status_code == 502 and "SECRET" not in r.text
    assert client.get("/history").json() == {"messages": []}


def test_tool_loop_stops(user, gemini):
    client = user(A)
    gemini.script = [("get_time", {})] * 50
    assert say(client).status_code == 502
    assert len(gemini.seen) == main.MAX_TOOL_ROUNDS


def test_message_size_and_rate_limit(user):
    client = user(A)
    assert say(client, "x" * 4001).status_code == 422
    assert say(client, "").status_code == 422
    codes = [say(client).status_code for _ in range(21)]
    assert codes == [200] * 20 + [429]


# ---- tools ----
def test_calculator():
    assert run_tool("calculate", {"expression": "18*250/100"}, 1) == {"result": "45.0"}
    assert run_tool("calculate", {"expression": "0.1+0.2"}, 1) == {"result": "0.3"}


@pytest.mark.parametrize("bad", [
    "__import__('os').system('dir')", "9**9**9", "1/0", "open('.env').read()", "abc",
])
def test_calculator_refuses(bad):
    assert "error" in run_tool("calculate", {"expression": bad}, 1)


def test_only_allowed_tools_run():
    assert "error" in run_tool("shell", {"command": "dir"}, 1)
    assert "error" in run_tool("list_notes", {"user_id": 2}, 1)


# ---- page and headers ----
def test_page_and_security_headers():
    r = TestClient(main.app).get("/")
    csp = r.headers["content-security-policy"]
    assert r.status_code == 200 and "Aaina" in r.text
    notice = TestClient(main.app).get("/privacy")
    assert notice.status_code == 200 and "{{" not in notice.text
    assert "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "test-key" not in r.text


def test_docs_are_closed_by_default():
    client = TestClient(main.app)
    assert client.get("/docs").status_code == client.get("/openapi.json").status_code == 404
