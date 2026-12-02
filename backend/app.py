import os
import sqlite3
from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, time
from pathlib import Path
from secrets import compare_digest
from typing import Annotated

from anyio import CapacityLimiter, Lock, create_task_group, to_thread
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles

from .kite import KiteMarketData
from .live_dashboard import LiveDashboard
from .models import Feedback, FeedbackReceipt, Signal, Snapshot
from .replay import Replay, database_path, replay_cutoff
from .store import FeedbackKeyConflict, Store

FRONTEND_DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
PAGE_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)
NO_STORE = {"Cache-Control": "no-store"}
_BASIC = HTTPBasic(realm="TIE", auto_error=False)
FeedbackKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    day = os.getenv("TIE_REPLAY_DATE")
    local_time = os.getenv("TIE_REPLAY_TIME")
    live_enabled = os.getenv("TIE_LIVE") == "1"
    if live_enabled and day:
        raise ValueError("TIE_LIVE and TIE_REPLAY_DATE select exclusive modes.")
    if local_time and not day:
        raise ValueError("TIE_REPLAY_TIME requires TIE_REPLAY_DATE.")
    app.state.replay_day = date.fromisoformat(day) if day else None
    app.state.replay_as_of = (
        replay_cutoff(app.state.replay_day, time.fromisoformat(local_time) if local_time else None)
        if day else None
    )
    app.state.local_username = os.getenv("TIE_LOCAL_USERNAME") or "operator"
    app.state.local_password = os.getenv("TIE_LOCAL_PASSWORD")
    app.state.database_path = database_path()
    app.state.store = None
    app.state.store_initialization = Lock()
    app.state.read_limiter = CapacityLimiter(4)
    app.state.write_limiter = CapacityLimiter(1)
    app.state.live_enabled = live_enabled
    app.state.live = None
    key, token = os.getenv("KITE_API_KEY"), os.getenv("KITE_ACCESS_TOKEN")
    if not (live_enabled and app.state.local_password and key and token):
        yield
        return

    live = LiveDashboard(KiteMarketData(key, token), app.state.database_path)
    app.state.live = live
    async with create_task_group() as workers:
        workers.start_soon(to_thread.run_sync, live.run)
        try:
            yield
        finally:
            live.stop()


async def _local_credentials(request: Request) -> HTTPBasicCredentials | None:
    if request.app.state.local_password:
        try:
            return await _BASIC(request)
        except HTTPException:
            # Use the same challenge and response headers for invalid Basic credentials.
            return None
    return None


BasicCredentials = Annotated[HTTPBasicCredentials | None, Depends(_local_credentials)]


def _require_login(request: Request, credentials: BasicCredentials) -> str:
    state = request.app.state
    if not state.local_password:
        raise HTTPException(status_code=503, detail="Local API authentication is not configured", headers=NO_STORE)
    if credentials is not None:
        username_matches = compare_digest(credentials.username.encode(), state.local_username.encode())
        password_matches = compare_digest(credentials.password.encode(), state.local_password.encode())
        if username_matches and password_matches:
            return state.local_username
    raise HTTPException(
        status_code=401,
        detail="Local authentication required",
        headers={**NO_STORE, "WWW-Authenticate": 'Basic realm="TIE"'},
    )


AuthenticatedActor = Annotated[str, Depends(_require_login)]


async def _storage[T](request: Request, operation: Callable[[Store], T], *, write: bool = False) -> T:
    state = request.app.state
    try:
        async with state.store_initialization:
            if state.store is None:
                state.store = await to_thread.run_sync(
                    Store, state.database_path, limiter=state.write_limiter,
                )
        # A SQLite writer waiting for a lock leaves read and default workers available.
        limiter = state.write_limiter if write else state.read_limiter
        return await to_thread.run_sync(operation, state.store, limiter=limiter)
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="Local storage unavailable", headers=NO_STORE) from None


app = FastAPI(title="TIE", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")


@app.get("/")
def bootstrap_page(request: Request, credentials: BasicCredentials) -> FileResponse:
    if request.app.state.local_password:
        _require_login(request, credentials)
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
    return JSONResponse({"status": "ok"}, headers=NO_STORE)


@app.get("/api/v1/snapshot")
async def snapshot(request: Request, response: Response, credentials: BasicCredentials) -> Snapshot:
    state = request.app.state
    if state.live_enabled or state.replay_day is not None or state.local_password:
        _require_login(request, credentials)
    response.headers.update(NO_STORE)
    if state.live_enabled:
        if state.live is None:
            raise HTTPException(status_code=503, detail="Live Kite credentials are not configured", headers=NO_STORE)
        return state.live.snapshot()
    if state.replay_day is None:
        return Snapshot(mode="demo", as_of=datetime.now(UTC), stale=True)
    replay = await _storage(request, lambda store: Replay(store, state.replay_day, state.replay_as_of))
    return replay.frame(state.replay_as_of).snapshot()


@app.get("/api/v1/signals", dependencies=[Depends(_require_login)], response_model_exclude_none=True)
async def signals(request: Request, response: Response) -> list[Signal]:
    response.headers.update(NO_STORE)
    return await _storage(request, Store.signals)


@app.post("/api/v1/signals/{id}/feedback")
async def save_feedback(
    id: str,
    feedback: Feedback,
    request: Request,
    response: Response,
    actor: AuthenticatedActor,
    idempotency_key: FeedbackKey,
) -> FeedbackReceipt:
    try:
        receipt = await _storage(
            request,
            lambda store: store.save_feedback(id, feedback, actor=actor, idempotency_key=idempotency_key),
            write=True,
        )
    except FeedbackKeyConflict:
        raise HTTPException(
            status_code=409,
            detail="Idempotency key was already used for different feedback",
            headers=NO_STORE,
        ) from None
    if receipt is None:
        raise HTTPException(status_code=404, detail="Unknown signal", headers=NO_STORE)
    response.headers.update(NO_STORE)
    return receipt
