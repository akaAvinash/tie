import sqlite3
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

from .market import MINUTE, Bar, Instrument
from .models import Feedback, FeedbackReceipt, Signal

_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS instrument_master (
    day TEXT NOT NULL,
    symbol TEXT NOT NULL,
    token INTEGER NOT NULL,
    lot_size INTEGER NOT NULL,
    expiry TEXT,
    strike REAL,
    side TEXT,
    PRIMARY KEY (day, symbol)
);
CREATE TABLE IF NOT EXISTS spot_minutes (
    time INTEGER PRIMARY KEY,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS signals (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    revision INTEGER PRIMARY KEY,
    signal_id TEXT NOT NULL REFERENCES signals (id),
    saved_at TEXT NOT NULL,
    verdict TEXT NOT NULL,
    note TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS feedback_signal_revision ON feedback (signal_id, revision);
CREATE TABLE IF NOT EXISTS feedback_requests (
    signal_id TEXT NOT NULL REFERENCES signals (id),
    actor TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    revision INTEGER NOT NULL UNIQUE REFERENCES feedback (revision),
    PRIMARY KEY (signal_id, actor, idempotency_key)
);
PRAGMA user_version = 1;
COMMIT;
"""


class FeedbackKeyConflict(Exception):
    """The same submission key was already used for different feedback."""


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._database_uri = path.absolute().as_uri()
        with self._connection(create=True, ensure_schema=True):
            pass

    @contextmanager
    def _connection(self, *, create: bool = False, ensure_schema: bool = False):
        mode = "rwc" if create else "rw"
        with closing(sqlite3.connect(f"{self._database_uri}?mode={mode}", uri=True)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            # A restored legacy file is upgraded on the write path, leaving reads available.
            if ensure_schema and db.execute("PRAGMA user_version").fetchone()[0] < 1:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(_SCHEMA)
            yield db

    def save_instruments(self, day: date, instruments: list[Instrument]) -> None:
        key = day.isoformat()
        with self._connection(ensure_schema=True) as db:
            db.execute("DELETE FROM instrument_master WHERE day = ?", (key,))
            db.executemany(
                "INSERT INTO instrument_master VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (key, item.symbol, item.token, item.lot_size,
                     item.expiry.isoformat() if item.expiry else None, item.strike, item.side)
                    for item in instruments
                ],
            )

    def instruments(self, day: date) -> list[Instrument]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT symbol, token, lot_size, expiry, strike, side "
                "FROM instrument_master WHERE day = ? ORDER BY symbol",
                (day.isoformat(),),
            ).fetchall()
        return [
            Instrument(symbol, token, lot, date.fromisoformat(expiry) if expiry else None, strike, side)
            for symbol, token, lot, expiry, strike, side in rows
        ]

    def save_minutes(self, bars: list[Bar]) -> None:
        with self._connection(ensure_schema=True) as db:
            db.executemany(
                "INSERT INTO spot_minutes VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(time) DO UPDATE SET "
                "open = excluded.open, high = excluded.high, low = excluded.low, close = excluded.close",
                [(int(bar.time.timestamp()), bar.open, bar.high, bar.low, bar.close) for bar in bars],
            )

    def minutes(self, start: datetime, as_of: datetime) -> list[Bar]:
        with self._connection() as db:
            rows = db.execute(
                "SELECT time, open, high, low, close FROM spot_minutes "
                "WHERE time BETWEEN ? AND ? ORDER BY time",
                (start.timestamp(), (as_of - MINUTE).timestamp()),
            ).fetchall()
        return [Bar(datetime.fromtimestamp(at, UTC), opening, high, low, close)
                for at, opening, high, low, close in rows]

    def save_signal(self, signal: Signal) -> None:
        """Insert an immutable signal. Subsequent feedback is stored separately."""
        with self._connection(ensure_schema=True) as db:
            db.execute(
                "INSERT INTO signals VALUES (?, ?, ?)",
                (
                    signal.id,
                    signal.created_at.isoformat(timespec="microseconds"),
                    signal.model_dump_json(exclude_none=True, exclude={"feedback"}),
                ),
            )

    def signals(self) -> list[Signal]:
        with self._connection() as db:
            rows = db.execute(
                """SELECT signals.payload, feedback.verdict, feedback.note
                   FROM signals
                   LEFT JOIN feedback ON feedback.revision = (
                       SELECT MAX(revision) FROM feedback WHERE signal_id = signals.id
                   )
                   ORDER BY signals.created_at DESC, signals.id""",
            ).fetchall()
        result = []
        for payload, verdict, note in rows:
            signal = Signal.model_validate_json(payload)
            if verdict is not None:
                signal.feedback = Feedback(verdict=verdict, note=note)
            result.append(signal)
        return result

    def save_feedback(
        self, signal_id: str, feedback: Feedback, *, actor: str, idempotency_key: str,
    ) -> FeedbackReceipt | None:
        request_identity = (signal_id, actor, idempotency_key)
        with self._connection(ensure_schema=True) as db:
            # The lookup, revision and submission key must commit together across concurrent retries.
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT feedback.revision, feedback.saved_at, feedback.verdict, feedback.note
                   FROM feedback_requests JOIN feedback USING (revision)
                   WHERE feedback_requests.signal_id = ? AND actor = ? AND idempotency_key = ?""",
                request_identity,
            ).fetchone()
            if existing is None:
                saved_at = datetime.now(UTC)
                write = db.execute(
                    """INSERT INTO feedback (signal_id, saved_at, verdict, note)
                       SELECT id, ?, ?, ? FROM signals WHERE id = ?""",
                    (saved_at.isoformat(), feedback.verdict, feedback.note, signal_id),
                )
                if write.rowcount == 0:
                    return None
                revision = write.lastrowid
                db.execute(
                    "INSERT INTO feedback_requests VALUES (?, ?, ?, ?)",
                    (*request_identity, revision),
                )
            else:
                revision, saved_timestamp, verdict, note = existing
                if (verdict, note) != (feedback.verdict, feedback.note):
                    raise FeedbackKeyConflict()
                saved_at = datetime.fromisoformat(saved_timestamp)
        return FeedbackReceipt(**feedback.model_dump(), revision=revision, saved_at=saved_at)
