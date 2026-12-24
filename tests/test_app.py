import os
import sqlite3
from types import SimpleNamespace

import pytest

os.environ["GEMINI_API_KEY"] = "test-key"  # asli Gemini kabhi call nahi hota

from fastapi.testclient import TestClient  # noqa: E402
from google.genai import errors, types  # noqa: E402

from app import auth, config, db, main  # noqa: E402
from app.limits import Limiter  # noqa: E402
from app.tools import run_tool  # noqa: E402

PASSWORD = "testpass12345"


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
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")  # asli database safe
    db.init_db()
    monkeypatch.setattr(config, "ALLOW_REGISTER", True)
    monkeypatch.setattr(config, "COOKIE_SECURE", False)
    monkeypatch.setattr(auth, "failed_logins", Limiter(5, 300))
    monkeypatch.setattr(auth, "login_tries", Limiter(30, 300))
    monkeypatch.setattr(auth, "register_tries", Limiter(5, 3600))
    monkeypatch.setattr(main, "chat_limit", Limiter(20, 60))
    fake = FakeGemini()
    monkeypatch.setattr(main, "client", fake)
    return fake


def register(client, name, password=PASSWORD):
    return client.post("/register", json={"username": name, "password": password})


def login(client, name, password=PASSWORD):
    return client.post("/login", json={"username": name, "password": password})


def say(client, text="hello"):
    return client.post("/chat", json={"message": text})


def user(name):
    client = TestClient(main.app)
    assert register(client, name).status_code == 201
    assert login(client, name).status_code == 200
    return client


# ---- account ----
def test_password_is_hashed():
    register(TestClient(main.app), "guru")
    row = sqlite3.connect(db.DB_PATH).execute("SELECT password_hash FROM users").fetchone()
    assert row[0].startswith("$argon2id$") and PASSWORD not in row[0]


@pytest.mark.parametrize("name,password,code", [
    ("ab", PASSWORD, 422), ("bad name!", PASSWORD, 422), ("guru", "short", 422),
])
def test_register_rules(name, password, code):
    assert register(TestClient(main.app), name, password).status_code == code


def test_same_username_any_case_is_refused():
    client = TestClient(main.app)
    assert register(client, "guru").status_code == 201
    assert register(client, "GURU").status_code == 409


def test_register_can_be_closed(monkeypatch):
    monkeypatch.setattr(config, "ALLOW_REGISTER", False)
    assert register(TestClient(main.app), "guru").status_code == 403


def test_register_is_limited_per_ip():
    client = TestClient(main.app)
    codes = [register(client, f"user{i}").status_code for i in range(6)]
    assert codes == [201] * 5 + [429]


def test_wrong_password_lock():
    client = TestClient(main.app)
    register(client, "guru")
    assert [login(client, "guru", "galat").status_code for _ in range(5)] == [401] * 5
    assert login(client, "guru").status_code == 429


def test_unknown_user_gets_same_answer():
    client = TestClient(main.app)
    register(client, "guru")
    a, b = login(client, "guru", "galat"), login(client, "nobody", "galat")
    assert (a.status_code, a.json()) == (b.status_code, b.json())


def test_cookie_is_protected(monkeypatch):
    monkeypatch.setattr(config, "COOKIE_SECURE", True)
    client = TestClient(main.app)
    register(client, "guru")
    cookie = login(client, "guru").headers["set-cookie"].lower()
    assert all(x in cookie for x in ("httponly", "samesite=strict", "secure"))


def test_token_is_not_stored_and_dies_on_logout():
    client = user("guru")
    token = client.cookies["session"]
    stored = sqlite3.connect(db.DB_PATH).execute("SELECT token_hash FROM sessions").fetchone()[0]
    assert stored != token
    client.post("/logout")
    client.cookies.set("session", token)
    assert say(client).status_code == 401


def test_expired_session_is_refused():
    client = user("guru")
    with db.get_db() as conn:
        conn.execute("UPDATE sessions SET expires_at = 1")
    assert say(client).status_code == 401


@pytest.mark.parametrize("method,path", [
    ("POST", "/chat"), ("GET", "/history"), ("DELETE", "/history"),
])
def test_login_needed(method, path):
    r = TestClient(main.app).request(method, path, json={"message": "x"})
    assert r.status_code == 401


# ---- chat ----
def test_chat_remembers_and_deletes(gemini):
    client = user("guru")
    say(client, "pehla")
    say(client, "doosra")
    assert [c.parts[0].text for c in gemini.seen[-1]] == ["pehla", "ok", "doosra"]
    assert client.delete("/history").json() == {"deleted": 4}
    assert client.get("/history").json() == {"messages": []}


def test_users_never_see_each_other(gemini):
    a, b = user("usera"), user("userb")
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


def test_gemini_error_hides_details(gemini):
    client = user("guru")
    gemini.script = [errors.APIError(500, {"error": {"message": "SECRET DETAIL"}})]
    r = say(client)
    assert r.status_code == 502 and "SECRET" not in r.text
    assert client.get("/history").json() == {"messages": []}


def test_tool_loop_stops(gemini):
    client = user("guru")
    gemini.script = [("get_time", {})] * 50
    assert say(client).status_code == 502
    assert len(gemini.seen) == main.MAX_TOOL_ROUNDS


def test_message_size_and_rate_limit():
    client = user("guru")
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
    assert "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert "test-key" not in r.text


def test_docs_are_closed_by_default():
    if config.ENABLE_DOCS:
        pytest.skip("ENABLE_DOCS=1 is laptop par on hai")
    client = TestClient(main.app)
    assert client.get("/docs").status_code == client.get("/openapi.json").status_code == 404
