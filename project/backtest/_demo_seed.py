"""
DEMO ONLY — NOT REAL MARKET DATA.

Generates synthetic OHLCV candles for a list of tickers so we can demonstrate
what the rank_universe.py output looks like without network access. The data
is deterministic per-symbol (seeded by symbol name) so you get reproducible
— but fake — results.

DO NOT use the output of this for any trading decision. It is illustrative
only. When you run on a machine with network, delete any file this touches
and let rank_universe.py fetch real yfinance data.
"""
from __future__ import annotations

import argparse
import random
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config import settings  # noqa: E402


SCHEMA = """
CREATE TABLE IF NOT EXISTS candles (
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
    close REAL NOT NULL, volume REAL NOT NULL,
    PRIMARY KEY (symbol, timeframe, timestamp_utc)
);
"""


def _generate_session(
    rng: random.Random,
    symbol: str,
    session_start_utc: datetime,
    base_price: float,
    daily_vol_pct: float,
) -> tuple[list[tuple], list[tuple]]:
    """
    Generate one session's worth of 5-min and 1-min candles.
    Uses a simple random walk with per-session regime selection:
      - 35% chance: clean trending session (ORB setup likely to hit TP)
      - 35% chance: fake-out session (breakout then reverses — ORB likely SL)
      - 30% chance: chop inside OR (no breakout at all)

    Returns (rows_5m, rows_1m) ready for executemany.
    """
    # Session regime
    regime_roll = rng.random()
    if regime_roll < 0.35:
        regime = "trend"
    elif regime_roll < 0.70:
        regime = "fakeout"
    else:
        regime = "chop"

    # Bias direction
    direction = 1 if rng.random() < 0.5 else -1

    # ATR-ish scale for this session
    tick = base_price * daily_vol_pct / 100.0

    # Build 1-min candles first (6.5 hours × 60 = 390)
    price = base_price
    rows_1m: list[tuple] = []
    for i in range(390):
        ts = session_start_utc + timedelta(minutes=i)

        if regime == "trend":
            # Slow build in opening 5 min, then sharper move in direction
            drift = (direction * tick * 0.015) if i >= 5 else (direction * tick * 0.003)
            noise = rng.gauss(0, tick * 0.10)
        elif regime == "fakeout":
            # Break out in `direction` for ~10 min, then reverse hard
            if i < 5:
                drift = direction * tick * 0.003
            elif 5 <= i < 12:
                drift = direction * tick * 0.02
            else:
                drift = -direction * tick * 0.018
            noise = rng.gauss(0, tick * 0.12)
        else:  # chop
            drift = 0.0
            noise = rng.gauss(0, tick * 0.08)

        move = drift + noise
        o = price
        c = price + move
        hi = max(o, c) + abs(rng.gauss(0, tick * 0.05))
        lo = min(o, c) - abs(rng.gauss(0, tick * 0.05))
        vol = rng.randint(10_000, 200_000)
        rows_1m.append((symbol, "1m", ts.isoformat(), o, hi, lo, c, vol))
        price = c

    # Aggregate 1m → 5m
    rows_5m: list[tuple] = []
    for i in range(0, len(rows_1m), 5):
        chunk = rows_1m[i : i + 5]
        if len(chunk) < 5:
            continue
        ts = chunk[0][2]
        opens = chunk[0][3]
        highs = max(r[4] for r in chunk)
        lows = min(r[5] for r in chunk)
        closes = chunk[-1][6]
        vol = sum(r[7] for r in chunk)
        rows_5m.append((symbol, "5m", ts, opens, highs, lows, closes, vol))

    return rows_5m, rows_1m


def seed_symbol(conn: sqlite3.Connection, symbol: str, days: int) -> int:
    # Per-symbol seed so each ticker has its own "personality"
    rng = random.Random(hash(symbol) & 0xFFFFFFFF)
    base_price = rng.uniform(50, 500)
    daily_vol_pct = rng.uniform(0.8, 2.5)

    # Generate `days` sessions working backwards from yesterday.
    # Session start = 09:30 local → in UTC depends on settings offset.
    today = datetime.now(timezone.utc).date()
    total_inserted = 0
    for d_offset in range(1, days + 1):
        session_date = today - timedelta(days=d_offset)
        # Skip weekends (rough)
        if session_date.weekday() >= 5:
            continue
        ref = datetime.combine(session_date, datetime.min.time(), tzinfo=timezone.utc)
        session_start = settings.session_start_utc(ref)
        rows_5m, rows_1m = _generate_session(rng, symbol, session_start, base_price, daily_vol_pct)
        conn.executemany(
            """INSERT OR IGNORE INTO candles
               (symbol, timeframe, timestamp_utc, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            rows_5m + rows_1m,
        )
        total_inserted += len(rows_5m) + len(rows_1m)
    conn.commit()
    return total_inserted


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--db", default=str(ROOT / "synthetic_demo.db"))
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--symbols", nargs="+",
                   default=["SPY", "QQQ", "IWM", "DIA", "XLF", "XLK",
                            "AAPL", "MSFT", "NVDA", "GOOGL", "META", "TSLA"])
    args = p.parse_args()

    conn = sqlite3.connect(args.db)
    conn.executescript(SCHEMA)
    print(f"[DEMO — FAKE DATA] Seeding {args.db} with {args.days} days of "
          f"synthetic candles for {len(args.symbols)} symbols...")
    for sym in args.symbols:
        n = seed_symbol(conn, sym, args.days)
        print(f"  {sym}: {n} candles")
    conn.close()
    print(f"\nDone. To rank the synthetic universe:")
    print(f"  TRADING_DB_PATH={args.db} python backtest/rank_universe.py "
          f"--universe {' '.join(args.symbols)} --days {args.days}")
    print("  (but rank_universe will also try to refetch via yfinance — for")
    print("   a pure synthetic demo, use rank_synthetic.py instead)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
