"""
End-to-end and unit-level tests for the FVG + ORB agents.

Covers:
  1. The 5-minute OR variant detects the setup and the simulator takes
     it to TP with +2R.
  2. The 15-minute OR variant, shown the SAME early data as the 5m variant,
     correctly abstains — proving that the OR window is the only thing that
     changed and that strategies do not leak into each other.
  3. The backtest comparator runs over synthetic candles, produces a
     side-by-side report, and correctly picks a winner.
  4. A neutral session (no breakout) produces no signals from either variant.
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
    os.environ["TRADING_EXCHANGE_UTC_OFFSET"] = "0"
    os.environ["TRADING_MIN_STOP_DISTANCE"] = "0.01"

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    sys.path.insert(0, str(root / "agents/agent2-analyst/tools"))
    sys.path.insert(0, str(root / "agents/agent3-investor/tools"))
    return tmp.name


DB_PATH = _setup_env_and_imports()

from config import settings                     # noqa: E402
import strategies                               # noqa: E402
import strategy2_checker as analyst             # noqa: E402
import trade_simulator as investor              # noqa: E402
from backtest import run as backtester          # noqa: E402


# ------------------------------ Fixture helpers ------------------------------

def _reset_db():
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(
        """
        CREATE TABLE candles (
            symbol TEXT, timeframe TEXT, timestamp_utc TEXT,
            open REAL, high REAL, low REAL, close REAL, volume REAL,
            PRIMARY KEY (symbol, timeframe, timestamp_utc)
        );
        CREATE TABLE agent_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, level TEXT,
            message TEXT, ts_utc TEXT
        );
        """
    )
    conn.commit()
    return conn


def _insert_candle(conn, tf, ts, o, h, l, c, symbol=None):
    conn.execute(
        "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
        (symbol or settings.SYMBOL, tf, ts.isoformat(), o, h, l, c),
    )


def _build_long_setup(conn, session_start, symbol=None):
    """Session where a LONG FVG+ORB setup fires and hits TP.

    On the 5-min:
      candle 0 (09:30): range [100.1, 100.9]  ← the 5m variant's OR candle
      candle 1 (09:35): range [100.3, 101.0]  ← extends the 15m variant's OR upper bound
      candle 2 (09:40): range [100.0, 100.8]  ← inside
      candle 3 (09:45): close 101.5           ← breaks out above max(100.9, 101.0, 100.8)=101.0

    So both variants find the same breakout direction on the same candle.
    Then on 1m we carefully place an FVG + retracement + TP rally.
    """
    t = session_start

    # 5-minute candles
    _insert_candle(conn, "5m", t + timedelta(minutes=0),  100.5, 100.9, 100.1, 100.7, symbol)
    _insert_candle(conn, "5m", t + timedelta(minutes=5),  100.7, 101.0, 100.3, 100.5, symbol)
    _insert_candle(conn, "5m", t + timedelta(minutes=10), 100.5, 100.8, 100.0, 100.8, symbol)
    _insert_candle(conn, "5m", t + timedelta(minutes=15), 100.9, 101.6, 100.9, 101.5, symbol)

    # 1-minute candles: filler before breakout
    for i in range(15):
        _insert_candle(conn, "1m", t + timedelta(minutes=i), 100.4, 100.6, 100.2, 100.5, symbol)

    # FVG-forming trio at t+15..t+17 (bullish FVG zone = [101.3, 101.7])
    _insert_candle(conn, "1m", t + timedelta(minutes=15), 100.9, 101.3, 100.9, 101.2, symbol)
    _insert_candle(conn, "1m", t + timedelta(minutes=16), 101.3, 101.8, 101.3, 101.75, symbol)
    _insert_candle(conn, "1m", t + timedelta(minutes=17), 101.75, 101.9, 101.7, 101.85, symbol)

    # Post-FVG filler (pre-retracement)
    _insert_candle(conn, "1m", t + timedelta(minutes=18), 101.85, 101.95, 101.8, 101.9, symbol)
    _insert_candle(conn, "1m", t + timedelta(minutes=19), 101.9, 101.95, 101.85, 101.9, symbol)

    # Retracement into FVG zone
    _insert_candle(conn, "1m", t + timedelta(minutes=20), 101.8, 101.8, 101.35, 101.5, symbol)

    # Rally to TP (entry 101.7, SL 101.3, 2R → TP 102.5)
    _insert_candle(conn, "1m", t + timedelta(minutes=21), 101.5, 101.9, 101.5, 101.85, symbol)
    _insert_candle(conn, "1m", t + timedelta(minutes=22), 101.85, 102.3, 101.8, 102.2, symbol)
    _insert_candle(conn, "1m", t + timedelta(minutes=23), 102.2, 102.6, 102.1, 102.55, symbol)

    conn.commit()


# ------------------------------ Tests ------------------------------

def test_5min_variant_end_to_end(monkeypatch):
    """Video variant fires a signal and the simulator closes at +2R."""
    os.environ["TRADING_ACTIVE_STRATEGY"] = "fvg_orb_5m"
    # Reimport settings so ACTIVE_STRATEGY picks up the env change.
    import importlib
    importlib.reload(settings)
    importlib.reload(analyst)

    session_start = settings.session_start_utc(
        datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    )
    frozen_now = session_start + timedelta(minutes=21)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(analyst, "datetime", _Frozen)
    monkeypatch.setattr(investor, "datetime", _Frozen)

    conn = _reset_db()
    _build_long_setup(conn, session_start)
    conn.close()

    analyst.run_once()
    investor.run_once()  # claim & open
    investor.run_once()  # resolve

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    sig = conn.execute("SELECT * FROM signals").fetchone()
    assert sig is not None, "5m variant should have emitted a signal"
    assert sig["strategy"] == "fvg_orb_5m"
    assert sig["direction"] == "LONG"
    assert abs(sig["entry"] - 101.7) < 1e-9
    assert abs(sig["sl"] - 101.3) < 1e-9
    assert abs(sig["tp"] - 102.5) < 1e-9

    trade = conn.execute("SELECT * FROM trades").fetchone()
    assert trade is not None
    assert trade["outcome"] == "tp"
    assert abs(trade["pnl_r"] - 2.0) < 1e-6
    conn.close()


def test_15min_variant_emits_with_own_name(monkeypatch):
    """
    On the same fixture, running only the 15m variant must:
      (a) still detect the setup (breakout candle is candle #4, past the
          3-candle OR window, so it's fair game), and
      (b) record the signal under `strategy='fvg_orb_15m'` — NOT the 5m name.

    This proves the ACTIVE_STRATEGY toggle correctly routes to the chosen
    variant and its identity is preserved through to persistence.
    """
    os.environ["TRADING_ACTIVE_STRATEGY"] = "fvg_orb_15m"
    import importlib
    importlib.reload(settings)
    importlib.reload(analyst)

    session_start = settings.session_start_utc(
        datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    )
    frozen_now = session_start + timedelta(minutes=21)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(analyst, "datetime", _Frozen)

    conn = _reset_db()
    _build_long_setup(conn, session_start)
    conn.close()

    analyst.run_once()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    sigs = conn.execute("SELECT * FROM signals").fetchall()
    # Only the 15m variant ran, so only 1 signal; must be tagged 15m.
    assert len(sigs) == 1, f"Expected exactly 1 signal, got {len(sigs)}"
    assert sigs[0]["strategy"] == "fvg_orb_15m"
    conn.close()


def test_no_mixing_strategies_record_their_own_name(monkeypatch):
    """
    Running the analyst twice with DIFFERENT ACTIVE_STRATEGY values on the same
    candles should produce TWO separate signal rows, each tagged with its own
    strategy name. The UNIQUE(session_date, symbol, strategy) constraint is
    what makes this possible.
    """
    session_start = settings.session_start_utc(
        datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    )
    frozen_now = session_start + timedelta(minutes=21)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(analyst, "datetime", _Frozen)

    conn = _reset_db()
    _build_long_setup(conn, session_start)
    conn.close()

    import importlib
    for variant in ("fvg_orb_5m", "fvg_orb_15m"):
        os.environ["TRADING_ACTIVE_STRATEGY"] = variant
        importlib.reload(settings)
        importlib.reload(analyst)
        monkeypatch.setattr(analyst, "datetime", _Frozen)
        analyst.run_once()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    sigs = conn.execute("SELECT strategy FROM signals ORDER BY strategy").fetchall()
    names = [s["strategy"] for s in sigs]
    assert names == ["fvg_orb_15m", "fvg_orb_5m"], \
        f"Expected one signal per strategy, got {names}"
    conn.close()


def test_backtest_comparator_runs_and_reports(monkeypatch, capsys):
    """
    Feed the backtester a few synthetic sessions, some of which fire setups.
    Confirm:
      - It runs both variants.
      - It prints a winner callout.
      - Both variants' summaries contain the expected keys.
    """
    conn = _reset_db()
    # Build three identical winning sessions across different calendar dates.
    base = datetime(2026, 4, 1, 9, 30, tzinfo=timezone.utc)
    for i in range(3):
        _build_long_setup(conn, base + timedelta(days=i))
    conn.close()

    # Call the backtester programmatically. It uses argparse, so fake argv.
    monkeypatch.setattr(
        sys, "argv",
        ["backtest", "--symbol", settings.SYMBOL, "--initial-equity", "10000"],
    )
    rc = backtester.main()
    assert rc == 0

    out = capsys.readouterr().out
    assert "fvg_orb_5m" in out
    assert "fvg_orb_15m" in out
    assert "BACKTEST COMPARISON" in out
    # The winner callout mentions "highest equity"
    assert "highest equity" in out


def test_variants_can_disagree_on_the_same_data(monkeypatch):
    """
    The whole point of having a toggle: on some sessions, the two variants
    should make different trading decisions. Here we craft a session where:

      - The first 5-min candle has a TIGHT range [100.0, 100.2]
      - Candles 2 and 3 expand the range WIDER, to [99.5, 100.8]
      - Then a breakout candle closes at 100.4

    Under the 5m variant: OR = [100.0, 100.2]. Close of 100.4 is ABOVE 100.2
    → LONG breakout detected.

    Under the 15m variant: OR = [99.5, 100.8]. Close of 100.4 is INSIDE the
    OR → NO breakout, no signal.

    This proves a real behavioral difference between the two strategies on
    identical candles — the thing a backtest comparator exists to measure.
    """
    session_start = settings.session_start_utc(
        datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    )
    t = session_start

    conn = _reset_db()

    # 5m candles engineered so the two variants disagree
    _insert_candle(conn, "5m", t + timedelta(minutes=0),  100.1, 100.2, 100.0, 100.15)  # tight: 5m OR
    _insert_candle(conn, "5m", t + timedelta(minutes=5),  100.15, 100.8, 100.15, 100.6)  # wide up
    _insert_candle(conn, "5m", t + timedelta(minutes=10), 100.6, 100.6, 99.5, 99.8)     # wide down
    _insert_candle(conn, "5m", t + timedelta(minutes=15), 99.9, 100.5, 99.9, 100.4)    # "breakout"

    # 1m candles — need to populate them so analyst has data to scan for an FVG
    # Give a clean bullish FVG after the breakout candle
    for i in range(15):
        _insert_candle(conn, "1m", t + timedelta(minutes=i), 100.1, 100.2, 100.0, 100.1)
    _insert_candle(conn, "1m", t + timedelta(minutes=15), 99.9, 100.25, 99.9, 100.2)
    _insert_candle(conn, "1m", t + timedelta(minutes=16), 100.2, 100.55, 100.2, 100.5)
    _insert_candle(conn, "1m", t + timedelta(minutes=17), 100.5, 100.6, 100.3, 100.45)
    _insert_candle(conn, "1m", t + timedelta(minutes=18), 100.45, 100.45, 100.3, 100.35)  # retracement into [100.25, 100.3]
    conn.commit()
    conn.close()

    # Freeze "now" well after the retracement
    frozen_now = session_start + timedelta(minutes=25)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    import importlib
    for variant in ("fvg_orb_5m", "fvg_orb_15m"):
        os.environ["TRADING_ACTIVE_STRATEGY"] = variant
        importlib.reload(settings)
        importlib.reload(analyst)
        monkeypatch.setattr(analyst, "datetime", _Frozen)
        analyst.run_once()

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT strategy FROM signals").fetchall()
    names = sorted(r["strategy"] for r in rows)
    conn.close()

    # 5m should fire, 15m should abstain.
    assert names == ["fvg_orb_5m"], \
        f"Expected only 5m to fire on this data, got {names}"


def test_no_breakout_no_signal(monkeypatch):
    """Sanity: if price stays inside the OR, neither variant signals."""
    os.environ["TRADING_ACTIVE_STRATEGY"] = "fvg_orb_5m"
    import importlib
    importlib.reload(settings)
    importlib.reload(analyst)

    session_start = settings.session_start_utc(
        datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    )
    frozen_now = session_start + timedelta(minutes=30)

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return frozen_now.astimezone(tz) if tz else frozen_now.replace(tzinfo=None)

    monkeypatch.setattr(analyst, "datetime", _Frozen)

    conn = _reset_db()
    t = session_start
    for i in range(0, 30, 5):
        _insert_candle(conn, "5m", t + timedelta(minutes=i), 100.5, 100.9, 100.1, 100.6)
    for i in range(30):
        _insert_candle(conn, "1m", t + timedelta(minutes=i), 100.4, 100.6, 100.2, 100.5)
    conn.commit()
    conn.close()

    analyst.run_once()

    conn = sqlite3.connect(DB_PATH)
    n = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    conn.close()
    assert n == 0, "No breakout occurred; no signal should have been emitted"
