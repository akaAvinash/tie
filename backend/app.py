import os
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .models import Feedback, FeedbackReceipt, Signal, Snapshot
from .replay import Replay, database_path, replay_cutoff
from .store import Store

FRONTEND_DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
PAGE_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    day = os.getenv("TIE_REPLAY_DATE")
    local_time = os.getenv("TIE_REPLAY_TIME")
    if local_time and not day:
        raise ValueError("TIE_REPLAY_TIME requires TIE_REPLAY_DATE.")
    app.state.replay_day = date.fromisoformat(day) if day else None
    app.state.replay_as_of = (
        replay_cutoff(app.state.replay_day, time.fromisoformat(local_time) if local_time else None)
        if day else None
    )
    app.state.store = Store(database_path())
    yield


app = FastAPI(title="TIE", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


@app.get("/")
def bootstrap_page() -> FileResponse:
    return FileResponse(
        FRONTEND_DIST / "index.html",
        headers={
            "Cache-Control": "no-cache",
            "Content-Security-Policy": PAGE_POLICY,
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.get("/health")
def health() -> JSONResponse:
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


@app.get("/api/v1/snapshot")
def snapshot(request: Request) -> Snapshot:
    state = request.app.state
    if state.replay_day is None:
        return Snapshot(mode="demo", as_of=datetime.now(UTC), stale=True)
    replay = Replay(state.store, state.replay_day, state.replay_as_of)
    return replay.frame(state.replay_as_of).snapshot()


@app.get("/api/v1/signals", response_model_exclude_none=True)
def signals(request: Request) -> list[Signal]:
    return request.app.state.store.signals()


@app.post("/api/v1/signals/{id}/feedback")
def save_feedback(id: str, feedback: Feedback, request: Request) -> FeedbackReceipt:
    receipt = request.app.state.store.save_feedback(id, feedback)
    if receipt is None:
        raise HTTPException(status_code=404, detail="Unknown signal")
    return receipt
