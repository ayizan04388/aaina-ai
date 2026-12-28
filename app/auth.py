import hashlib
import re
import secrets
import time
from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Cookie,
    Depends,
    HTTPException,
    Request,
    Response,
)
from pydantic import AfterValidator, BaseModel, Field
from typing import Annotated, Literal

from app import config
from app.db import get_db, now_text
from app.limits import Limiter
from app.mailer import MailError, send_mail

router = APIRouter()
ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
hash_slots = BoundedSemaphore(4)  # chhote server ki memory bachane ke liye
DUMMY_HASH = ph.hash(secrets.token_hex(16))

SESSION_SECONDS = 7 * 24 * 60 * 60  # 7 din
DEMO_SECONDS = 2 * 60 * 60  # 2 ghante
CODE_SECONDS = 10 * 60  # 10 minute
CODE_ATTEMPTS = 5
LOGIN_ATTEMPTS = 5  # itni galat koshish ke baad login band
LOCK_SECONDS = 3 * 60 * 60  # 3 ghante

failed_account = Limiter(50, 60 * 60)  # ek email, kisi bhi IP se
login_tries = Limiter(30, 5 * 60)  # ek IP
code_gap = Limiter(1, 60)  # ek email ko minute mein 1 code
code_email = Limiter(5, 60 * 60)  # ek email ko ghante mein 5
code_ip = Limiter(10, 60 * 60)  # ek IP se ghante mein 10
verify_ip = Limiter(30, 60 * 60)
demo_ip = Limiter(5, 60 * 60)

SLOW_DOWN = "Bahut zyada koshish, thodi der baad try karein"


def clean_email(value: str) -> str:
    value = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9._%+-]{1,64}@[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,24}", value):
        raise ValueError("email sahi nahi hai")
    return value


Email = Annotated[str, Field(max_length=254), AfterValidator(clean_email)]
NewPassword = Annotated[str, Field(min_length=10, max_length=128)]
Code = Annotated[str, Field(pattern=r"^[0-9]{6}$")]


class SignupIn(BaseModel):
    email: Email
    adult: Literal[True]  # 18+ aur privacy notice


class EmailIn(BaseModel):
    email: Email


class CodeIn(BaseModel):
    email: Email
    code: Code
    password: NewPassword


class LoginIn(BaseModel):
    email: Email
    password: Annotated[str, Field(max_length=128)]


class DeleteIn(BaseModel):
    password: Annotated[str, Field(max_length=128)] = ""


def client_ip(request: Request) -> str:
    # Render par asli IP Cloudflare batata hai; laptop par seedha connection
    if config.ON_RENDER:
        return request.headers.get("cf-connecting-ip") or request.client.host
    return request.client.host


def make_hash(text: str) -> str:
    with hash_slots:
        return ph.hash(text)


def matches(hashed: str, text: str) -> bool:
    try:
        with hash_slots:
            return ph.verify(hashed, text)
    except VerifyMismatchError:
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db, response: Response, user_id: int, seconds: int):
    now = int(time.time())
    token = secrets.token_urlsafe(32)
    # demo khatam to uska sara data bhi khatam
    db.execute(
        """DELETE FROM users WHERE is_demo = 1 AND id IN
        (SELECT user_id FROM sessions WHERE expires_at < ?)""",
        (now,),
    )
    db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    week_ago = time.strftime("%Y-%m-%d", time.gmtime(now - 7 * 24 * 60 * 60))
    db.execute("DELETE FROM usage_counts WHERE day < ?", (week_ago,))
    db.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (hash_token(token), user_id, now + seconds),
    )
    response.set_cookie(
        "session",
        token,
        max_age=seconds,
        httponly=True,
        secure=config.COOKIE_SECURE,
        samesite="strict",
    )


def current_user(session: str | None = Cookie(default=None, include_in_schema=False)):
    if session:
        with get_db() as db:
            user = db.execute(
                """SELECT users.id, users.email, users.is_demo FROM sessions
                JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?""",
                (hash_token(session), int(time.time())),
            ).fetchone()
        if user:
            return dict(user)
    raise HTTPException(401, "Pehle login karein")


# ---------- email code (OTP) ----------
def limit_codes(request: Request, email: str):
    if not code_ip.allow(client_ip(request)):
        raise HTTPException(429, SLOW_DOWN)
    if not code_gap.allow(email) or not code_email.allow(email):
        raise HTTPException(429, SLOW_DOWN)


def new_code(email: str, purpose: str) -> str:
    code = f"{secrets.randbelow(1_000_000):06d}"
    code_hash, now = make_hash(code), int(time.time())
    with get_db() as db:
        db.execute("DELETE FROM codes WHERE expires_at < ?", (now,))
        db.execute(
            """INSERT INTO codes (email, purpose, code_hash, attempts, expires_at)
            VALUES (?, ?, ?, 0, ?)
            ON CONFLICT (email, purpose) DO UPDATE SET
            code_hash = excluded.code_hash, attempts = 0, expires_at = excluded.expires_at""",
            (email, purpose, code_hash, now + CODE_SECONDS),
        )
    return code


def check_code(request: Request, email: str, purpose: str, code: str):
    if not verify_ip.allow(client_ip(request)):
        raise HTTPException(429, SLOW_DOWN)
    with get_db() as db:  # koshish pehle gini jati hai, phir jaanch
        row = db.execute(
            """UPDATE codes SET attempts = attempts + 1
            WHERE email = ? AND purpose = ? AND attempts < ? AND expires_at > ?
            RETURNING code_hash""",
            (email, purpose, CODE_ATTEMPTS, int(time.time())),
        ).fetchone()
    if row and matches(row["code_hash"], code):
        with get_db() as db:  # ek code sirf ek baar
            used = db.execute(
                "DELETE FROM codes WHERE email = ? AND purpose = ? AND code_hash = ?",
                (email, purpose, row["code_hash"]),
            ).rowcount
        if used == 1:
            return
    raise HTTPException(400, "Code galat hai ya purana ho gaya")


def lock_key(request: Request, email: str) -> str:
    return hash_token(f"{client_ip(request)} {email}")


def count_try(key: str):
    # koshish pehle gini jati hai; database mein, taaki server restart se lock na khule
    now = int(time.time())
    with get_db() as db:
        db.execute("DELETE FROM login_locks WHERE expires_at <= ?", (now,))
        row = db.execute(
            """INSERT INTO login_locks (key_hash, tries, expires_at) VALUES (?, 1, ?)
            ON CONFLICT (key_hash) DO UPDATE SET
            tries = login_locks.tries + 1, expires_at = excluded.expires_at
            WHERE login_locks.tries < ? RETURNING tries""",
            (key, now + LOCK_SECONDS, LOGIN_ATTEMPTS),
        ).fetchone()
    if not row:
        raise HTTPException(423, "5 galat koshish ho gayi, login 3 ghante baad khulega")


def clear_tries(key: str):
    with get_db() as db:
        db.execute("DELETE FROM login_locks WHERE key_hash = ?", (key,))


def find_user(email: str):
    with get_db() as db:
        return db.execute(
            "SELECT id, password_hash FROM users WHERE email = ?", (email,)
        ).fetchone()


@router.post("/signup")
def signup(body: SignupIn, request: Request):
    if not config.ALLOW_REGISTER:
        raise HTTPException(403, "Naye account abhi band hain")
    limit_codes(request, body.email)
    try:
        # dono haalat mein ek hi jawab, taaki koi emails ka pata na laga sake
        code = new_code(body.email, "signup")
        send_mail(body.email, "" if find_user(body.email) else code)
    except MailError:
        raise HTTPException(503, "Email abhi nahi ja raha") from None
    return {"sent": True}


@router.post("/signup/verify", status_code=201)
def signup_verify(body: CodeIn, request: Request, response: Response):
    if not config.ALLOW_REGISTER:
        raise HTTPException(403, "Naye account abhi band hain")
    check_code(request, body.email, "signup", body.code)
    password_hash = make_hash(body.password)
    with get_db() as db:
        row = db.execute(
            """INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)
            ON CONFLICT (email) DO NOTHING RETURNING id""",
            (body.email, password_hash, now_text()),
        ).fetchone()
        if not row:
            raise HTTPException(400, "Code galat hai ya purana ho gaya")
        start_session(db, response, row["id"], SESSION_SECONDS)
    return {"email": body.email}


@router.post("/password/forgot")
def forgot(body: EmailIn, request: Request, tasks: BackgroundTasks):
    limit_codes(request, body.email)

    def work():
        if find_user(body.email):
            code = new_code(body.email, "reset")
            try:
                send_mail(body.email, code)
            except MailError:
                pass

    tasks.add_task(work)  # jawab ka samay bhi email ka raaz na khole
    return {"sent": True}


@router.post("/password/reset")
def reset(body: CodeIn, request: Request, response: Response):
    check_code(request, body.email, "reset", body.code)
    password_hash = make_hash(body.password)
    with get_db() as db:
        row = db.execute(
            "UPDATE users SET password_hash = ? WHERE email = ? RETURNING id",
            (password_hash, body.email),
        ).fetchone()
        if not row:
            raise HTTPException(400, "Code galat hai ya purana ho gaya")
        db.execute("DELETE FROM sessions WHERE user_id = ?", (row["id"],))
        start_session(db, response, row["id"], SESSION_SECONDS)
    clear_tries(lock_key(request, body.email))
    return {"email": body.email}


# ---------- login ----------
@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    if failed_account.blocked(body.email) or not login_tries.allow(client_ip(request)):
        raise HTTPException(429, SLOW_DOWN)
    key = lock_key(request, body.email)
    count_try(key)
    user = find_user(body.email)
    if not matches(user["password_hash"] if user else DUMMY_HASH, body.password) or not user:
        failed_account.add(body.email)
        raise HTTPException(401, "Email ya password galat hai")
    clear_tries(key)
    with get_db() as db:
        start_session(db, response, user["id"], SESSION_SECONDS)
    return {"email": body.email}


@router.post("/demo", status_code=201)
def demo(request: Request, response: Response):
    if not config.ALLOW_DEMO:
        raise HTTPException(403, "Demo abhi band hai")
    if not demo_ip.allow(client_ip(request)):
        raise HTTPException(429, SLOW_DOWN)
    with get_db() as db:
        row = db.execute(
            "INSERT INTO users (is_demo, created_at) VALUES (1, ?) RETURNING id",
            (now_text(),),
        ).fetchone()
        start_session(db, response, row["id"], DEMO_SECONDS)
    return {"demo": True}


@router.post("/logout")
def logout(
    response: Response,
    session: str | None = Cookie(default=None, include_in_schema=False),
):
    if session:
        with get_db() as db:
            db.execute(
                """DELETE FROM users WHERE is_demo = 1 AND id IN
                (SELECT user_id FROM sessions WHERE token_hash = ?)""",
                (hash_token(session),),
            )
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(session),))
    response.delete_cookie("session")
    return {"status": "logged out"}


@router.post("/account/delete")
def delete_account(
    body: DeleteIn, response: Response, user: dict = Depends(current_user)
):
    if not user["is_demo"]:
        key = hash_token(f"delete {user['id']}")
        count_try(key)
        if not matches(find_user(user["email"])["password_hash"], body.password):
            raise HTTPException(403, "Password galat hai")
        clear_tries(key)
    with get_db() as db:
        db.execute("DELETE FROM codes WHERE email = ?", (user["email"],))
        db.execute("DELETE FROM users WHERE id = ?", (user["id"],))
    response.delete_cookie("session")
    return {"deleted": True}
