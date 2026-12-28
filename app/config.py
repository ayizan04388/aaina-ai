import os

from dotenv import load_dotenv

load_dotenv()


def flag(name: str) -> bool:
    return os.getenv(name) == "1"


def number(name: str, default: int) -> int:
    return int(os.getenv(name) or default)


ON_RENDER = os.getenv("RENDER") == "true"  # Render khud set karta hai
DATABASE_URL = os.getenv("DATABASE_URL", "")  # khaali ho to laptop wali SQLite file
COOKIE_SECURE = ON_RENDER or flag("COOKIE_SECURE")
ENABLE_DOCS = flag("ENABLE_DOCS") and not ON_RENDER
ALLOW_REGISTER = os.getenv("ALLOW_REGISTER", "1") == "1"
ALLOW_DEMO = os.getenv("ALLOW_DEMO", "1") == "1"

MAIL_URL = os.getenv("MAIL_URL", "")  # google_mail.gs ka Web app URL
MAIL_SECRET = os.getenv("MAIL_SECRET", "")
CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "")

# Roz ki hadd, taaki koi poora free quota khatam na kar de
DAILY_CHATS = number("DAILY_CHATS", 300)
DAILY_CHATS_PER_USER = number("DAILY_CHATS_PER_USER", 50)
DAILY_EMAILS = number("DAILY_EMAILS", 90)  # Gmail ki hadd 100 hai
DEMO_MESSAGES = number("DEMO_MESSAGES", 8)

if ON_RENDER and not DATABASE_URL:
    raise RuntimeError("Render par DATABASE_URL zaroori hai, warna data mit jayega")
if MAIL_URL and not MAIL_URL.startswith("https://script.google.com/"):
    raise RuntimeError("MAIL_URL https://script.google.com/ se shuru hona chahiye")
