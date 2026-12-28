# Aaina AI

A personal AI assistant that remembers your chats, keeps your notes and replies in your language (English, Hinglish or Hindi). Built with Python, FastAPI and Gemini.

**Live demo: https://aaina-ai.onrender.com** (press **Try the demo**, no account needed)

The site runs on a free server that sleeps when nobody uses it, so the first load can take a minute.

![Aaina home page with a 3D peacock in a mirror frame](docs/home.jpg)

## What it does

- **Chat with memory:** the last 20 messages go to Gemini with each new one, and chats stay saved per user.
- **Tools the model can call:** India time, an exact calculator, and notes (save, list, delete).
- **Accounts:** email and password, confirmed with a 6-digit code sent by email. Password reset works the same way.
- **Demo:** 8 messages without an account, deleted afterwards.
- **3D interface:** a peacock that follows what you type and covers its eyes at the password box.

![Create account page, the peacock hides its eyes while the password is typed](docs/signup.jpg)

## How it works

```mermaid
flowchart LR
    B[Browser] -->|HTTPS| F[FastAPI on Render]
    F --> P[(Postgres on Neon)]
    F -->|chat and tool calls| G[Gemini API]
    F -->|login codes| S[Google Apps Script] --> M[Gmail]
```

1. `POST /chat` checks the login and the daily limits, then loads the user's recent messages.
2. Gemini either answers or asks for a tool. The server runs only tools on a fixed list and sends the result back, for up to 5 rounds.
3. The message and the reply are saved, and the page shows the answer.

| File | Job |
|---|---|
| `app/main.py` | Pages, chat, the tool loop, security headers |
| `app/auth.py` | Sign-up, email codes, login, demo, account deletion |
| `app/tools.py` | The tools Gemini may use |
| `app/db.py` | Postgres on the server, SQLite on a laptop |
| `app/mailer.py`, `google_mail.gs` | Sending codes through Gmail |
| `app/page.html` | The whole interface in one file, with three.js and fonts built in |
| `tests/test_app.py` | 53 tests that never touch the real database, email or Gemini |

## Security

- Passwords are hashed with Argon2id. Session tokens and email codes are stored only as hashes.
- Five wrong logins lock that login for 3 hours.
- Codes last 10 minutes, work once and allow 5 tries.
- Every query is limited to the logged-in user, and a two-user test checks it.
- The calculator reads the expression as a syntax tree and never uses `eval`.
- Strict Content-Security-Policy, HttpOnly and SameSite cookies, and daily limits on chats and emails.

Aaina is a portfolio project. Messages go to Google Gemini, so please don't type passwords or private details.

## Run it on your computer

Needs Python 3.13 or newer and a free [Gemini API key](https://aistudio.google.com/apikey). On Windows:

```
git clone https://github.com/ayizan04388/aaina-ai.git
cd aaina-ai
python -m venv venv
venv\Scripts\pip install -r requirements-dev.txt
copy .env.example .env
```

Put your key in `.env` as `GEMINI_API_KEY`, then:

```
venv\Scripts\python -m uvicorn app.main:app
```

Open http://127.0.0.1:8000. Without email settings, sign-up codes appear in the server window.

Run the tests with `venv\Scripts\python -m pytest -q`.

## Settings

| Name | Needed | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | Yes | Key for the Gemini API |
| `DATABASE_URL` | On the server | Postgres address. Empty means a local SQLite file |
| `MAIL_URL`, `MAIL_SECRET` | On the server | Web app address and secret of `google_mail.gs` |
| `CONTACT_EMAIL` | On the server | Shown in the privacy notice |
| `ALLOW_REGISTER`, `ALLOW_DEMO` | No | Set to `0` to close sign-up or the demo |
