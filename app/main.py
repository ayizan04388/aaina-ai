import os

from dotenv import load_dotenv
from fastapi import Depends, FastAPI
from google import genai
from pydantic import BaseModel, Field

from app.auth import router as auth_router
from app.db import init_db
from app.deps import current_user

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

init_db()
app = FastAPI(title="Aaina AI")
app.include_router(auth_router)


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=4000)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/chat")
def chat(body: ChatIn, user: dict = Depends(current_user)):
    resp = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=body.message,
    )
    return {"reply": resp.text}