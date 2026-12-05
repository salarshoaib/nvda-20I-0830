"""Development-only stand-in for a Slack incoming webhook: records what Alertmanager posts."""
from fastapi import FastAPI, Request

app = FastAPI()
RECEIVED: list[dict] = []


@app.post("/slack")
async def slack(request: Request):
    body = await request.json()
    RECEIVED.append({"text": body.get("text"), "title": (body.get("attachments") or [{}])[0].get("title")})
    return "ok"


@app.get("/received")
def received():
    return RECEIVED
