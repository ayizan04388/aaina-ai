import hashlib
import os
import secrets
import sqlite3
import time

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import APIRouter, Cookie, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.db import get_db

router = APIRouter()
ph = PasswordHasher()
DUMMY_HASH = ph.hash(secrets.token_hex(16))

SESSION_SECONDS = 7 * 24 * 60 * 60  # 7 din
COOKIE_SECURE = os.getenv("COOKIE_SECURE") == "1"  # HTTPS par 1 karna hai

MAX_FAILS = 5
FAIL_WINDOW = 5 * 60  # 5 minute
failed_logins = {}


class RegisterIn(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_]{3,30}$")
    password: str = Field(min_length=10, max_length=128)


class LoginIn(BaseModel):
    username: str = Field(max_length=30)
    password: str = Field(max_length=128)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@router.post("/register", status_code=201)
def register(body: RegisterIn):
    username = body.username.lower()
    password_hash = ph.hash(body.password)
    try:
        with get_db() as db:
            db.execute(
                "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                (username, password_hash),
            )
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Ye username pehle se maujood hai")
    return {"username": username}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response):
    username = body.username.lower()
    now = int(time.time())
    key = (request.client.host, username)
    fails = [t for t in failed_logins.get(key, []) if now - t < FAIL_WINDOW]
    if len(fails) >= MAX_FAILS:
        raise HTTPException(429, "Bahut zyada galat koshish, 5 minute baad try karein")

    with get_db() as db:
        user = db.execute(
            "SELECT id, password_hash FROM users WHERE username = ?", (username,)
        ).fetchone()

    try:
        ph.verify(user["password_hash"] if user else DUMMY_HASH, body.password)
        ok = user is not None
    except VerifyMismatchError:
        ok = False
    if not ok:
        failed_logins[key] = fails + [now]
        raise HTTPException(401, "Username ya password galat hai")

    failed_logins.pop(key, None)
    token = secrets.token_urlsafe(32)
    with get_db() as db:
        db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        db.execute(
            "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (hash_token(token), user["id"], now + SESSION_SECONDS),
        )
    response.set_cookie(
        "session",
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="strict",
    )
    return {"username": username}


@router.post("/logout")
def logout(response: Response, session: str | None = Cookie(default=None)):
    if session:
        with get_db() as db:
            db.execute(
                "DELETE FROM sessions WHERE token_hash = ?", (hash_token(session),)
            )
    response.delete_cookie("session")
    return {"status": "logged out"}