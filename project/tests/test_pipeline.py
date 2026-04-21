"""
Synthetic end-to-end test of the FVG + ORB pipeline.

We don't touch yfinance. We:
  1. Construct a session of 5-min and 1-min candles where a LONG setup should
     fire (OR breakout up, bullish FVG forms, retracement into it, then price
     rallies to TP).
  2. Insert them directly into a fresh DB.
  3. Run the analyst.  Assert a signal is emitted with the expected direction.
  4. Run the simulator.  Assert the trade closes at TP with +2R pnl.

Run with:
    pytest -q tests/
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _setup_env_and_imports():
    """Point settings at a temp DB BEFORE importing the agent tools."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    os.environ["TRADING_DB_PATH"] = tmp.name
    os.environ["TRADING_SYMBOL"] = "TEST"
    os.environ["TRADING_INITIAL_EQUITY"] = "10000"
    os.environ["TRADING_EXCHANGE_UTC_OFFSET"] = "0"  # session is UTC-aligned in the test
    os.environ["TRADING_MIN_STOP_DISTANCE"] = "0.01"

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "agents/agent2-analyst/tools"))
    sys.path.insert(0, str(root / "agents/agent3-investor/tools"))
    return tmp.name


DB_PATH = _setup_env_and_imports()

from config import settings  # noqa: E402
import strategy2_checker as analyst  # noqa: E402
import trade_simulator as investor  # noqa: E402


# ------------------------------ Fixture helpers ------------------------------

def _insert_candle(conn, tf: str, ts: datetime, o: float, h: float, l: float, c: float):
    conn.execute(
        """INSERT INTO candles (symbol, timeframe, timestamp_utc, open, high, low, close, volume)
           VALUES (?, ?, ?, ?, ?, ?, ?, 0)""",
        (settings.SYMBOL, tf, ts.isoformat(), o, h, l, c),
    )


def _bootstrap_candles_tables(conn):
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS candles (
            symbol TEXT, timeframe TEXT, timestamp_utc TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            PRIMARY KEY (symbol, timeframe, timestamp_utc)
        );
        CREATE TABLE IF NOT EXISTS agent_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, level TEXT,
            message TEXT, ts_utc TEXT
        );
        """
    )


def _build_long_setup_scenario(conn, session_start: datetime):
    """
    Build a session where:
      - Opening range (first 3× 5-min): 100.0 – 101.0
      - Breakout 5-min candle (4th) closes at 101.5
      - Then 1-min candles create a bullish FVG:
          C1 high=101.3, C2 inside, C3 low=101.7  → gap [101.3, 101.7]
      - Price retraces to 101.35 (touches the zone) → entry = 101.7
      - SL = 101.3, TP = 101.7 + 2*(101.7-101.3) = 102.5
      - Later 1-min candle prints high >= 102.5 → TP hit, +2R
    """
    # --- 5-minute OR candles (3 of them), all inside [100.0, 101.0] ---
    t = session_start
    _insert_candle(conn, "5m", t + timedelta(minutes=0),  100.5, 100.9, 100.1, 100.7)
    _insert_candle(conn, "5m", t + timedelta(minutes=5),  100.7, 101.0, 100.3, 100.5)
    _insert_candle(conn, "5m", t + timedelta(minutes=10), 100.5, 100.8, 100.0, 100.8)
    # --- 5-minute breakout candle (closes above OR_high=101.0) ---
    _insert_candle(conn, "5m", t + timedelta(minutes=15), 100.9, 101.6, 100.9, 101.5)

    # --- 1-minute candles before breakout (just filler, inside OR) ---
    for i in range(15):
        ts = t + timedelta(minutes=i)
        _insert_candle(conn, "1m", ts, 100.4, 100.6, 100.2, 100.5)

    # --- 1-minute candles during breakout candle (t+15..t+19) create FVG ---
    # C1 at t+15: high = 101.3
    _insert_candle(conn, "1m", t + timedelta(minutes=15), 100.9, 101.3, 100.9, 101.2)
    # C2 at t+16: strong up move, spans the would-be gap
    _insert_candle(conn, "1m", t + timedelta(minutes=16), 101.3, 101.8, 101.3, 101.75)
    # C3 at t+17: low = 101.7  → C1.high (101.3) < C3.low (101.7) ⇒ bullish FVG [101.3, 101.7]
    _insert_candle(conn, "1m", t + timedelta(minutes=17), 101.75, 101.9, 101.7, 101.85)
    # filler
    _insert_candle(conn, "1m", t + timedelta(minutes=18), 101.85, 101.95, 101.8, 101.9)
    _insert_candle(conn, "1m", t + timedelta(minutes=19), 101.9, 101.95, 101.85, 101.9)

    # --- Retracement: price dips into FVG zone (touches 101.35, well inside [101.3, 101.7]) ---
    _insert_candle(conn, "1m", t + timedelta(minutes=20), 101.8, 101.8, 101.35, 101.5)

    # --- Rally to TP (need high >= 102.5) ---
    _insert_candle(conn, "1m", t + timedelta(minutes=21), 101.5, 101.9, 101.5, 101.85)
    _insert_candle(conn, "1m", t + timedelta(minutes=22), 101.85, 102.3, 101.8, 102.2)
    _insert_candle(conn, "1m", t + timedelta(minutes=23), 102.2, 102.6, 102.1, 102.55)  # <-- TP hit

    conn.commit()


# ------------------------------ Tests ------------------------------

def test_long_fvg_orb_end_to_end(monkeypatch):
    # Use "today" at 12:00 UTC as reference. session_start_utc() aligns to 09:30 local;
    # with TRADING_EXCHANGE_UTC_OFFSET=0 that means 09:30 UTC.
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    session_start = settings.session_start_utc(now)

    # Freeze "now" just after the retracement candle (minute 20). This way:
    #   - Analyst can see candles through minute 20 → emits signal
    #   - Simulator sees minute 21, 22, 23 candles as "future" → can close the trade
    frozen_now = session_start + timedelta(minutes=21)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(analyst, "datetime", _FrozenDatetime)
    monkeypatch.setattr(investor, "datetime", _FrozenDatetime)

    # Fresh DB
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    _bootstrap_candles_tables(conn)
    _build_long_setup_scenario(conn, session_start)
    conn.close()

    # --- Analyst should emit a LONG signal ---
    analyst.run_once()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    sig = conn.execute("SELECT * FROM signals").fetchone()
    assert sig is not None, "Analyst did not emit a signal"
    assert sig["direction"] == "LONG"
    assert abs(sig["entry"] - 101.7) < 1e-9
    assert abs(sig["sl"] - 101.3) < 1e-9
    assert abs(sig["tp"] - 102.5) < 1e-9
    assert sig["status"] == "pending"
    conn.close()

    # --- Simulator should open and close the trade at TP ---
    investor.run_once()  # claims + opens
    investor.run_once()  # resolves (TP should hit)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    trade = conn.execute("SELECT * FROM trades").fetchone()
    assert trade is not None, "No trade was recorded"
    assert trade["outcome"] == "tp", f"Expected TP exit, got {trade['outcome']}"
    assert abs(trade["pnl_r"] - 2.0) < 1e-6, f"Expected +2R, got {trade['pnl_r']}"

    stats = conn.execute("SELECT * FROM stats").fetchone()
    assert stats["total_trades"] == 1
    assert stats["wins"] == 1
    assert stats["equity"] > settings.INITIAL_EQUITY
    conn.close()


def test_no_breakout_no_signal(monkeypatch):
    """Sanity: if price stays inside OR, no signal."""
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    session_start = settings.session_start_utc(now)
    frozen_now = session_start + timedelta(minutes=30)

    class _FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(analyst, "datetime", _FrozenDatetime)

    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    _bootstrap_candles_tables(conn)
    # All candles stay inside [100.0, 101.0]
    t = session_start
    for i in range(0, 30, 5):
        _insert_candle(conn, "5m", t + timedelta(minutes=i), 100.5, 100.9, 100.1, 100.6)
    for i in range(30):
        _insert_candle(conn, "1m", t + timedelta(minutes=i), 100.4, 100.6, 100.2, 100.5)
    conn.commit()
    conn.close()

    analyst.run_once()

    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    conn.close()
    assert rows == 0, "No breakout occurred; no signal should have been emitted."
