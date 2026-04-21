"""
strategy2_checker.py
--------------------
Agent 2 (Analyst) tool.

Implements FVG + ORB detection on data produced by Agent 1 and emits at most
one trade signal per session to the `signals` table.

Usage:
    python strategy2_checker.py             # single check
    python strategy2_checker.py --loop      # check every 30s
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from config import settings  # noqa: E402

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
    direction        TEXT NOT NULL,      -- 'LONG' | 'SHORT'
    entry            REAL NOT NULL,
    sl               REAL NOT NULL,
    tp               REAL NOT NULL,
    fvg_zone_low     REAL NOT NULL,
    fvg_zone_high    REAL NOT NULL,
    or_high          REAL NOT NULL,
    or_low           REAL NOT NULL,
    ts_emitted_utc   TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'pending',
    UNIQUE(session_date, symbol)
);
"""


@dataclass
class Candle:
    ts: datetime
    open: float
    high: float
    low: float
    close: float


# ------------------------------ Data access ------------------------------

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.DB_PATH)
    conn.executescript(SIGNALS_SCHEMA)
    conn.row_factory = sqlite3.Row
    return conn


def _load_candles(conn: sqlite3.Connection, timeframe: str, session_start: datetime) -> List[Candle]:
    rows = conn.execute(
        """
        SELECT timestamp_utc, open, high, low, close FROM candles
        WHERE symbol = ? AND timeframe = ? AND timestamp_utc >= ?
        ORDER BY timestamp_utc ASC
        """,
        (settings.SYMBOL, timeframe, session_start.isoformat()),
    ).fetchall()
    return [
        Candle(
            ts=datetime.fromisoformat(r["timestamp_utc"]),
            open=r["open"],
            high=r["high"],
            low=r["low"],
            close=r["close"],
        )
        for r in rows
    ]


def _session_has_signal(conn: sqlite3.Connection, session_date: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM signals WHERE session_date = ? AND symbol = ?",
        (session_date, settings.SYMBOL),
    ).fetchone()
    return row is not None


# ------------------------------ Strategy logic ------------------------------

def detect_opening_range(c5: List[Candle]) -> Optional[tuple[float, float]]:
    """Return (or_high, or_low) from the first 3 five-minute candles, or None."""
    if len(c5) < 3:
        return None
    first3 = c5[:3]
    return max(c.high for c in first3), min(c.low for c in first3)


def detect_breakout(c5: List[Candle], or_high: float, or_low: float) -> Optional[str]:
    """Return 'LONG', 'SHORT', or None for the first breakout after the OR window."""
    broke_up = False
    broke_down = False
    for candle in c5[3:]:
        if candle.close > or_high and not broke_down:
            broke_up = True
            return "LONG"
        if candle.close < or_low and not broke_up:
            broke_down = True
            return "SHORT"
    return None


def find_fvg(
    c1: List[Candle],
    direction: str,
    after_ts: datetime,
    window_minutes: int,
) -> Optional[tuple[float, float, datetime]]:
    """
    Scan 1-min candles after `after_ts` for the first valid FVG matching direction.
    Returns (zone_low, zone_high, fvg_formed_ts) or None.
    """
    deadline = after_ts + timedelta(minutes=window_minutes)
    relevant = [c for c in c1 if after_ts <= c.ts <= deadline]
    if len(relevant) < 3:
        return None

    for i in range(len(relevant) - 2):
        c_a, c_b, c_c = relevant[i], relevant[i + 1], relevant[i + 2]
        if direction == "LONG" and c_a.high < c_c.low:
            return (c_a.high, c_c.low, c_c.ts)
        if direction == "SHORT" and c_a.low > c_c.high:
            return (c_c.high, c_a.low, c_c.ts)
    return None


def check_retracement(c1: List[Candle], zone_low: float, zone_high: float, after_ts: datetime) -> bool:
    """Return True if any 1-min candle after `after_ts` touches the FVG zone."""
    for c in c1:
        if c.ts <= after_ts:
            continue
        if c.low <= zone_high and c.high >= zone_low:
            return True
    return False


# ------------------------------ Entry point ------------------------------

def run_once() -> None:
    conn = _db()
    try:
        now = datetime.now(timezone.utc)
        session_date = now.date().isoformat()

        if _session_has_signal(conn, session_date):
            log.info("Signal already emitted for %s — skipping.", session_date)
            return

        session_start = settings.session_start_utc(now)
        c5 = _load_candles(conn, "5m", session_start)
        c1 = _load_candles(conn, "1m", session_start)

        or_levels = detect_opening_range(c5)
        if not or_levels:
            log.info("Opening range not yet formed (have %d of 3 5m candles).", len(c5))
            return
        or_high, or_low = or_levels

        direction = detect_breakout(c5, or_high, or_low)
        if not direction:
            log.info("No breakout yet. OR=[%.4f, %.4f]", or_low, or_high)
            return

        # Timestamp of the breakout candle (first 5-min candle after OR that confirms)
        breakout_ts = next(
            c.ts for c in c5[3:]
            if (direction == "LONG" and c.close > or_high) or (direction == "SHORT" and c.close < or_low)
        )

        fvg = find_fvg(c1, direction, breakout_ts, settings.FVG_WINDOW_MINUTES)
        if not fvg:
            log.info("Breakout %s confirmed but no valid FVG found yet.", direction)
            return
        zone_low, zone_high, fvg_ts = fvg

        if not check_retracement(c1, zone_low, zone_high, fvg_ts):
            log.info("FVG %s formed at %s, waiting for retracement.", direction, fvg_ts)
            return

        # Compute entry / SL / TP
        if direction == "LONG":
            entry = zone_high
            sl = zone_low
        else:
            entry = zone_low
            sl = zone_high

        risk = abs(entry - sl)
        if risk < settings.MIN_STOP_DISTANCE:
            log.warning("Rejecting signal: SL distance %.6f below floor.", risk)
            return

        tp = entry + 2 * risk if direction == "LONG" else entry - 2 * risk

        conn.execute(
            """
            INSERT INTO signals
              (session_date, symbol, direction, entry, sl, tp,
               fvg_zone_low, fvg_zone_high, or_high, or_low, ts_emitted_utc, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')
            """,
            (
                session_date, settings.SYMBOL, direction, entry, sl, tp,
                zone_low, zone_high, or_high, or_low,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
        log.info("Signal emitted: %s entry=%.4f SL=%.4f TP=%.4f", direction, entry, sl, tp)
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
