import os

from dotenv import load_dotenv

load_dotenv()


def flag(name: str) -> bool:
    return os.getenv(name) == "1"


COOKIE_SECURE = flag("COOKIE_SECURE")  # HTTPS par 1 karna hai
ALLOW_REGISTER = flag("ALLOW_REGISTER")  # 1 na ho to naye account band
ENABLE_DOCS = flag("ENABLE_DOCS")  # sirf laptop par 1, production mein kabhi nahi
