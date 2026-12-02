"""Laptop live market-data worker and the authenticated dashboard's current view."""

import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Event, Lock

from .kite import KiteAuthenticationError, KiteError, KiteMarketData
from .kite_stream import KiteLiveFeed
from .live_market import LiveMarket, LiveSnapshot, MarketQuote
from .market import IST, MINUTE, NIFTY_SPOT, Instrument, session_bounds
from .models import Direction, Signal, Snapshot
from .options import OptionQuote, SpotSetup, rank_options
from .replay import WARMUP_DAYS
from .signal_engine import DEFAULT_CONFIG, AlertState, evaluate, gate_alert
from .store import Store

_LOG = logging.getLogger(__name__)
_LIVE_ID_PREFIX = "live:"
_SAMPLE_INTERVAL = timedelta(seconds=1)
_MAX_SNAPSHOT_AGE = timedelta(seconds=3)
_MAX_QUOTE_AGE = DEFAULT_CONFIG.quote_max_age


def _now() -> datetime:
    return datetime.now(UTC)


def _contract_subscriptions(instruments: list[Instrument], spot: float, day: date) -> tuple[Instrument, ...]:
    eligible = [
        item for item in instruments
        if item.expiry is not None and day <= item.expiry <= day + timedelta(days=14)
        and item.strike is not None
    ]
    expiries = sorted({item.expiry for item in eligible})[:2]
    return tuple(
        item
        for expiry in expiries
        for side in ("CE", "PE")
        for item in sorted(
            (option for option in eligible if option.expiry == expiry and option.side == side),
            key=lambda option: (abs(option.strike - spot), option.symbol),
        )[:8]
    )


def _option_quote(quote: MarketQuote, as_of: datetime) -> OptionQuote:
    return OptionQuote(
        instrument=quote.instrument,
        time=quote.quote_time,
        available_at=quote.available_at or as_of,
        bid=quote.bid,
        ask=quote.ask,
        bid_quantity=quote.bids[0].quantity if quote.bids else None,
        ask_quantity=quote.asks[0].quantity if quote.asks else None,
        volume=quote.volume,
        open_interest=quote.oi,
    )


class LiveResearch:
    """Evaluate market samples and persist each alert before publishing it."""

    def __init__(self, store: Store):
        self._store = store
        live_signals = [signal for signal in store.signals() if signal.id.startswith(_LIVE_ID_PREFIX)]
        self._active = next(iter(live_signals), None)
        # Setup IDs include the local session date, and restart must not re-emit a saved alert.
        self._alert_state = AlertState(
            frozenset(
                signal.id.removeprefix(_LIVE_ID_PREFIX)
                for signal in live_signals
            ),
            self._active.created_at if self._active is not None else None,
        )

    def snapshot(self, market: LiveSnapshot) -> Snapshot:
        spot = market.spot.last_price if market.spot is not None else None
        stale = market.stale or spot is None
        decision = evaluate(
            market.fifteen_minute, market.five_minute, as_of=market.as_of, feed_stale=stale,
        )
        payload = Snapshot(
            mode="live", as_of=market.as_of, stale=stale, regime=decision.regime,
            evidence_score=decision.evidence_score, candles=list(market.fifteen_minute),
            candles_5m=list(market.five_minute),
            option_quote_status="stale" if stale else "unavailable",
        )
        if stale:
            return payload
        if market.quotes:
            payload.option_quote_status = "available"
        levels = decision.levels
        side = decision.option_side
        if levels is None or side is None or decision.setup_id is None:
            return payload
        direction: Direction = "BUY_CE" if side == "CE" else "BUY_PE"
        # Reject a setup if spot has already moved through a proposed level or eroded reward/risk.
        reward = levels.target - spot if side == "CE" else spot - levels.target
        risk = spot - levels.invalidation if side == "CE" else levels.invalidation - spot
        if risk <= 0 or reward / risk < DEFAULT_CONFIG.minimum_reward_risk:
            return payload
        ranking = rank_options(
            SpotSetup(direction, spot, levels.target, levels.invalidation),
            (_option_quote(quote, market.as_of) for quote in market.quotes),
            as_of=market.as_of,
        )
        payload.candidates = [option.contract for option in ranking.candidates]
        if not ranking.candidates:
            return payload

        signal_id = _LIVE_ID_PREFIX + decision.setup_id
        if self._active is not None and self._active.id == signal_id:
            # Keep the saved entry immutable while the option ranker validates its current book.
            contract = self._active.contract
            if contract is not None and any(item.symbol == contract.symbol for item in payload.candidates):
                payload.signal = self._active
                payload.direction = self._active.direction
            return payload

        chosen = ranking.candidates[0]
        gate = gate_alert(
            decision, eligible_side=chosen.contract.side, quote_time=chosen.contract.quote_time,
            state=self._alert_state,
        )
        if gate.next_state is None:
            return payload
        alert = Signal(
            id=signal_id, created_at=decision.as_of, direction=direction,
            outcome="pending", reasons=list(decision.reasons), contract=chosen.contract,
            entry=chosen.entry, target=chosen.target, stop=chosen.stop, spot_entry=spot,
            spot_target=levels.target, spot_invalidation=levels.invalidation,
            evidence_score=decision.evidence_score, judge_status="off",
        )
        self._store.save_signal(alert)
        self._alert_state = gate.next_state
        self._active = alert
        payload.signal = alert
        payload.direction = direction
        return payload


class LiveDashboard:
    """Run the read-only feed in one background worker per laptop process."""

    def __init__(self, client: KiteMarketData, database_path: Path, *, clock: Callable[[], datetime] = _now):
        self._client = client
        self._database_path = database_path
        self._clock = clock
        self._stop = Event()
        self._lock = Lock()
        self._latest = Snapshot(mode="live", as_of=clock(), stale=True, candles_5m=[], option_quote_status="stale")
        self._spot_time: datetime | None = None
        self._latest_option_time: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    def snapshot(self) -> Snapshot:
        with self._lock:
            latest = self._latest
            spot_time = self._spot_time
            option_time = self._latest_option_time
        now = self._clock()
        if (
            latest.stale or not timedelta(0) <= now - latest.as_of <= _MAX_SNAPSHOT_AGE
            or now.replace(second=0, microsecond=0) != latest.as_of.replace(second=0, microsecond=0)
            or spot_time is None or now - spot_time > _MAX_QUOTE_AGE
        ):
            return self._stale_view(latest, now)
        candidates = [item for item in latest.candidates if now - item.quote_time <= _MAX_QUOTE_AGE]
        option_status = latest.option_quote_status
        if option_time is not None and now - option_time > _MAX_QUOTE_AGE:
            option_status = "stale"
        if candidates == latest.candidates and option_status == latest.option_quote_status:
            return latest
        active_contract = latest.signal.contract if latest.signal is not None else None
        offer_valid = active_contract is not None and any(item.symbol == active_contract.symbol for item in candidates)
        return latest.model_copy(update={
            "candidates": candidates, "option_quote_status": option_status,
            "signal": latest.signal if offer_valid else None,
            "direction": latest.direction if offer_valid else "WAIT",
        })

    @staticmethod
    def _stale_view(view: Snapshot, now: datetime) -> Snapshot:
        return view.model_copy(update={
            "as_of": now, "stale": True, "direction": "WAIT", "signal": None,
            "candidates": [], "evidence_score": None, "option_quote_status": "stale", "regime": "Uncertain",
        })

    def _publish(self, view: Snapshot, market: LiveSnapshot | None = None) -> None:
        with self._lock:
            self._latest = view
            self._spot_time = market.spot.quote_time if market and market.spot else None
            self._latest_option_time = max((item.quote_time for item in market.quotes), default=None) if market else None

    def run(self) -> None:
        try:
            self._run_session()
        except KiteAuthenticationError:
            _LOG.warning("Kite did not authorize the live market session.")
        except (KiteError, ValueError):
            _LOG.warning("The live market worker stopped. Quotes are unavailable.")
        except sqlite3.Error:
            _LOG.warning("Live market storage is unavailable. Alerts remain at WAIT.")
        finally:
            self._publish(self._stale_view(self.snapshot(), self._clock()))

    def _run_session(self) -> None:
        store = Store(self._database_path)
        research = LiveResearch(store)
        now = self._clock()
        today = now.astimezone(IST).date()
        instruments = store.instruments(today)
        if not instruments:
            instruments = self._client.instruments()
            store.save_instruments(today, instruments)
        spot = next((item for item in instruments if item.symbol == NIFTY_SPOT), None)
        if spot is None:
            raise KiteError("The instrument master is missing the NIFTY 50 index.")
        market = LiveMarket(spot, clock=self._clock)
        self._warmup(store, market, today)
        if self._stop.is_set():
            return

        opening, closing = session_bounds(today)
        subscriptions: tuple[Instrument, ...] = ()
        sampled_at: datetime | None = None

        def on_update(connected: bool) -> None:
            nonlocal subscriptions, sampled_at
            at = self._clock()
            if connected and sampled_at is not None and at - sampled_at < _SAMPLE_INTERVAL:
                return
            frame = market.snapshot()
            if frame.spot is not None and frame.spot.last_price is not None:
                desired = _contract_subscriptions(instruments, frame.spot.last_price, today)
                if desired != subscriptions:
                    market.set_candidates(desired)
                    subscriptions = desired
                    frame = market.snapshot()
            self._publish(research.snapshot(frame), frame)
            sampled_at = frame.as_of if connected else None
            if at >= closing:
                self._stop.set()

        on_update(False)
        if today.weekday() >= 5 or self._clock() >= closing or self._stop.is_set():
            return
        delay = max(0, (opening - self._clock()).total_seconds())
        if self._stop.wait(delay):
            return
        KiteLiveFeed(self._client, market, on_update=on_update).run(self._stop)

    def _warmup(self, store: Store, market: LiveMarket, today: date) -> None:
        for days_ago in range(WARMUP_DAYS, -1, -1):
            if self._stop.is_set():
                return
            day = today - timedelta(days=days_ago)
            if day.weekday() >= 5:
                continue
            start, stop = session_bounds(day)
            end = min(stop, self._clock().replace(second=0, microsecond=0))
            if end <= start:
                continue
            bars = store.minutes(start, end)
            market.seed_history(bars)
            if len(bars) == (end - start) // MINUTE:
                continue
            try:
                recovered = self._client.minute_candles(market.spot_instrument, start, end)
            except KiteAuthenticationError:
                raise
            except KiteError:
                _LOG.warning("Kite warmup candles were unavailable for a session.")
                continue
            store.save_minutes(recovered)
            market.seed_history(recovered)
