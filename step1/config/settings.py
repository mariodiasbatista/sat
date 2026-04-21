"""
config/settings.py
------------------
Global configuration for the trading agents system.

Environment variables override defaults. The only secrets that MUST come from
env are the Telegram token & chat ID.
"""
from __future__ import annotations

import os
from datetime import datetime, time, timezone, timedelta
from pathlib import Path


# ------------------------------ Paths ------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = os.getenv("TRADING_DB_PATH", str(PROJECT_ROOT / "trading.db"))


# ------------------------------ Market ------------------------------

# yfinance symbol. Examples: "SPY", "AAPL", "ES=F", "BTC-USD", "^GSPC".
SYMBOL = os.getenv("TRADING_SYMBOL", "SPY")

# Session window in EXCHANGE LOCAL time. Default = US cash equities RTH.
SESSION_LOCAL_START = time(9, 30)    # 09:30
SESSION_LOCAL_END   = time(16, 0)    # 16:00

# UTC offset of the exchange. US equities: -5 (EST) / -4 (EDT).
# Keep simple and fixed; adjust seasonally if needed.
EXCHANGE_UTC_OFFSET_HOURS = int(os.getenv("TRADING_EXCHANGE_UTC_OFFSET", "-4"))


def session_start_utc(reference: datetime) -> datetime:
    """Return session START in UTC for the same calendar date as `reference`."""
    local_dt = datetime.combine(
        reference.astimezone(timezone.utc).date(),
        SESSION_LOCAL_START,
    )
    return (local_dt - timedelta(hours=EXCHANGE_UTC_OFFSET_HOURS)).replace(tzinfo=timezone.utc)


def session_end_utc(reference: datetime) -> datetime:
    """Return session END in UTC for the same calendar date as `reference`."""
    local_dt = datetime.combine(
        reference.astimezone(timezone.utc).date(),
        SESSION_LOCAL_END,
    )
    return (local_dt - timedelta(hours=EXCHANGE_UTC_OFFSET_HOURS)).replace(tzinfo=timezone.utc)


# ------------------------------ Strategy selection ------------------------------

# Which strategy the live analyst emits signals under. The backtester runs ALL
# registered strategies regardless of this setting.
# Valid values: "fvg_orb_15m" (original), "fvg_orb_5m" (video variant).
ACTIVE_STRATEGY = os.getenv("TRADING_ACTIVE_STRATEGY", "fvg_orb_5m")


# ------------------------------ Strategy params ------------------------------

# Opening range = first N minutes of the session (must be a multiple of 5).
# NOTE: kept for backwards compatibility / display only. The strategy classes
# own their own OR window now (1 candle for fvg_orb_5m, 3 candles for fvg_orb_15m).
OPENING_RANGE_MINUTES = 5 if ACTIVE_STRATEGY == "fvg_orb_5m" else 15

# How long after ORB confirmation we keep looking for an FVG, in minutes.
FVG_WINDOW_MINUTES = 60

# Reject signals whose SL distance (|entry − SL|) is below this floor.
# Units are the same as the instrument's price (e.g. dollars for SPY).
MIN_STOP_DISTANCE = float(os.getenv("TRADING_MIN_STOP_DISTANCE", "0.05"))

# Risk-reward multiple for TP.
RR_MULTIPLE = 2.0

# Risk fraction per trade (of current simulated equity).
RISK_PER_TRADE = 0.01


# ------------------------------ Simulation ------------------------------

INITIAL_EQUITY = float(os.getenv("TRADING_INITIAL_EQUITY", "10000"))


# ------------------------------ Telegram ------------------------------

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID   = os.getenv("TELEGRAM_CHAT_ID", "")


# ------------------------------ Package marker ------------------------------
# Make `from config import settings` work when running tools as scripts.
