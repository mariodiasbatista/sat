"""
fetch_candle_data.py
--------------------
Agent 1 (Data Retriever) tool.

Fetches 5-minute and 1-minute OHLCV candles from yfinance for the configured
symbol and persists them to the shared SQLite database.

Usage:
    python fetch_candle_data.py             # one-shot run
    python fetch_candle_data.py --loop      # run every 60s during session
"""
from __future__ import annotations

import argparse
import logging
import math
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import yfinance as yf

# Project-root import so this script can be run directly
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from config import settings  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [agent1] %(levelname)s %(message)s",
)
log = logging.getLogger("agent1.fetch")


SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    symbol        TEXT    NOT NULL,
    timeframe     TEXT    NOT NULL,
    timestamp_utc TEXT    NOT NULL,
    open          REAL    NOT NULL,
    high          REAL    NOT NULL,
    low           REAL    NOT NULL,
    close         REAL    NOT NULL,
    volume        REAL    NOT NULL,
    PRIMARY KEY (symbol, timeframe, timestamp_utc)
);

CREATE TABLE IF NOT EXISTS agent_events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    agent     TEXT NOT NULL,
    level     TEXT NOT NULL,
    message   TEXT NOT NULL,
    ts_utc    TEXT NOT NULL
);
"""


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.DB_PATH)
    conn.executescript(SCHEMA)
    return conn


def _log_event(conn: sqlite3.Connection, level: str, message: str) -> None:
    conn.execute(
        "INSERT INTO agent_events (agent, level, message, ts_utc) VALUES (?, ?, ?, ?)",
        ("agent1", level, message, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()


def _fetch(symbol: str, interval: str, period: str) -> Iterable[tuple]:
    """Fetch candles from yfinance and yield DB-ready rows."""
    log.info("Fetching %s %s (period=%s)", symbol, interval, period)
    df = yf.download(
        tickers=symbol,
        interval=interval,
        period=period,
        progress=False,
        auto_adjust=False,
    )
    if df is None or df.empty:
        raise RuntimeError(f"yfinance returned empty data for {symbol} {interval}")

    # yfinance returns tz-aware UTC index for intraday intervals
    for ts, row in df.iterrows():
        ts_utc = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
        vol = float(row["Volume"])
        if math.isnan(vol):
            vol = 0.0
        yield (
            symbol,
            interval,
            ts_utc.isoformat(),
            float(row["Open"]),
            float(row["High"]),
            float(row["Low"]),
            float(row["Close"]),
            vol,
        )


def _upsert(conn: sqlite3.Connection, rows: Iterable[tuple]) -> int:
    rows = list(rows)
    conn.executemany(
        """
        INSERT INTO candles (symbol, timeframe, timestamp_utc, open, high, low, close, volume)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol, timeframe, timestamp_utc)
        DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low,
                      close=excluded.close, volume=excluded.volume
        """,
        rows,
    )
    conn.commit()
    return len(rows)


def run_once() -> None:
    symbol = settings.SYMBOL
    conn = _db()
    try:
        n5 = _upsert(conn, _fetch(symbol, "5m", "1d"))
        n1 = _upsert(conn, _fetch(symbol, "1m", "1d"))
        log.info("Persisted %d 5m candles, %d 1m candles", n5, n1)
    except Exception as exc:
        log.exception("Fetch failed")
        _log_event(conn, "error", f"fetch failed: {exc}")
        raise
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--loop", action="store_true", help="run every 60 seconds")
    args = parser.parse_args()

    if not args.loop:
        run_once()
        return

    while True:
        try:
            run_once()
        except Exception:
            pass  # error already logged
        time.sleep(60)


if __name__ == "__main__":
    main()
