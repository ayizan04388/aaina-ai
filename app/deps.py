import time

from fastapi import Cookie, HTTPException

from app.auth import hash_token
from app.db import get_db


def current_user(session: str | None = Cookie(default=None)):
    if session:
        with get_db() as db:
            user = db.execute(
                """SELECT users.id, users.username FROM sessions
                JOIN users ON users.id = sessions.user_id
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?""",
                (hash_token(session), int(time.time())),
            ).fetchone()
        if user:
            return dict(user)
    raise HTTPException(401, "Pehle login karein")
