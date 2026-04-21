"""
strategy2_checker.py
--------------------
Agent 2 (Analyst) entry point.

Loads the strategy variant configured in settings.ACTIVE_STRATEGY and runs
detection against Agent 1's candles. Emits at most one signal per session
per strategy.

The actual detection logic lives in the strategies/ package (one module per
variant). This file handles I/O: loading candles, deduping against existing
signals, writing new signals.
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import List

sys.path.insert(0, str(Path(__file__).resolve().parent))           # for strategies/ package
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))       # for config/

from config import settings  # noqa: E402
import strategies  # noqa: E402
from strategies import Candle  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [agent2] %(levelname)s %(message)s",
)
log = logging.getLogger("agent2.strategy")


SIGNALS_SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date     TEXT NOT NULL,
    symbol           TEXT NOT NULL,
    direction        TEXT NOT NULL,
    entry            REAL NOT NULL,
    sl               REAL NOT NULL,
    tp               REAL NOT NULL,
    fvg_zone_low     REAL NOT NULL,
    fvg_zone_high    REAL NOT NULL,
    or_high          REAL NOT NULL,
    or_low           REAL NOT NULL,
    strategy         TEXT NOT NULL DEFAULT 'unknown',
    ts_emitted_utc   TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    UNIQUE(session_date, symbol, strategy)
);
"""


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.DB_PATH)
    conn.executescript(SIGNALS_SCHEMA)
    conn.row_factory = sqlite3.Row
    return conn


def _load_candles(conn: sqlite3.Connection, tf: str, session_start: datetime) -> List[Candle]:
    rows = conn.execute(
        """
        SELECT timestamp_utc, open, high, low, close FROM candles
        WHERE symbol = ? AND timeframe = ? AND timestamp_utc >= ?
        ORDER BY timestamp_utc ASC
        """,
        (settings.SYMBOL, tf, session_start.isoformat()),
    ).fetchall()
    return [
        Candle(
            ts=datetime.fromisoformat(r["timestamp_utc"]),
            open=r["open"], high=r["high"], low=r["low"], close=r["close"],
        )
        for r in rows
    ]


def _already_emitted(conn: sqlite3.Connection, session_date: str, strategy_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM signals WHERE session_date = ? AND symbol = ? AND strategy = ?",
        (session_date, settings.SYMBOL, strategy_name),
    ).fetchone()
    return row is not None


def run_once() -> None:
    # Instantiate the configured variant directly so we can pass settings-driven
    # params to its constructor. strategies.get(name) is fine for defaults, but
    # we want min_stop_distance etc. to honor env overrides.
    try:
        strat_cls = strategies.REGISTRY[settings.ACTIVE_STRATEGY]
    except KeyError:
        raise ValueError(
            f"Unknown ACTIVE_STRATEGY={settings.ACTIVE_STRATEGY!r}. "
            f"Choose one of: {strategies.names()}"
        )
    strategy = strat_cls(
        fvg_window_minutes=settings.FVG_WINDOW_MINUTES,
        rr_multiple=settings.RR_MULTIPLE,
        min_stop_distance=settings.MIN_STOP_DISTANCE,
    )

    conn = _db()
    try:
        now = datetime.now(timezone.utc)
        session_date = now.date().isoformat()

        if _already_emitted(conn, session_date, strategy.name):
            log.info("Signal already emitted for %s (%s) — skipping.",
                     session_date, strategy.name)
            return

        session_start = settings.session_start_utc(now)
        c5 = _load_candles(conn, "5m", session_start)
        c1 = _load_candles(conn, "1m", session_start)

        signal = strategy.detect(c5, c1, session_start)
        if signal is None:
            log.info("[%s] no setup yet (5m=%d 1m=%d).", strategy.name, len(c5), len(c1))
            return

        conn.execute(
            """
            INSERT INTO signals
              (session_date, symbol, direction, entry, sl, tp,
               fvg_zone_low, fvg_zone_high, or_high, or_low,
               strategy, ts_emitted_utc, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
            """,
            (
                session_date, settings.SYMBOL, signal.direction,
                signal.entry, signal.sl, signal.tp,
                signal.fvg_zone_low, signal.fvg_zone_high,
                signal.or_high, signal.or_low,
                strategy.name,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
        log.info(
            "[%s] Signal emitted: %s entry=%.4f SL=%.4f TP=%.4f",
            strategy.name, signal.direction, signal.entry, signal.sl, signal.tp,
        )
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true")
    args = parser.parse_args()

    if not args.loop:
        run_once()
        return

    while True:
        try:
            run_once()
        except Exception:
            log.exception("strategy check failed")
        time.sleep(30)


if __name__ == "__main__":
    main()
