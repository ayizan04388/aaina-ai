import json
import logging
import urllib.request

from app import config
from app.db import count_up, get_db

log = logging.getLogger("uvicorn.error")


class MailError(Exception):
    pass


def send_mail(to: str, code: str = ""):
    """Code bhejta hai. Code khaali ho to "account pehle se hai" wali mail jaati hai.
    Mail ka text google_mail.gs mein likha hai, taaki secret leak ho to bhi koi
    is raaste se apni marzi ki mail na bhej sake."""
    if not config.MAIL_URL:
        if config.ON_RENDER:
            raise MailError("email service set nahi hai")
        log.warning("LOCAL TEST EMAIL | %s", code or "account pehle se hai")
        return
    with get_db() as db:
        if count_up(db, "email") > config.DAILY_EMAILS:
            raise MailError("aaj ki email limit poori")
    request = urllib.request.Request(
        config.MAIL_URL,
        data=json.dumps({"secret": config.MAIL_SECRET, "to": to, "code": code}).encode(),
        headers={"content-type": "application/json"},
    )
    try:
        # Google pehle redirect karta hai, urllib use khud follow karta hai
        with urllib.request.urlopen(request, timeout=25) as response:
            sent = json.loads(response.read(10_000)).get("ok") is True
    except (OSError, ValueError, AttributeError) as e:
        log.error("Email nahi gaya: %s", type(e).__name__)
        raise MailError("email nahi gaya") from None
    if not sent:
        log.error("Email nahi gaya: Google script ne mana kiya")
        raise MailError("email nahi gaya")
