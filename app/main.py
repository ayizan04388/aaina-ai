from fastapi import FastAPI

app = FastAPI(title="Aaina AI")


@app.get("/health")
def health():
    return {"status": "ok"}