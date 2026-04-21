"""
backtest/rank_universe.py
-------------------------
Rank a universe of symbols by FVG+ORB strategy fitness.

For each ticker:
  1. Fetch 5-min + 1-min candles via yfinance (default: last 30 days)
  2. Store them in an ISOLATED temp DB (does not touch your live trading.db)
  3. Run every registered strategy variant across every session
  4. Record per-variant stats (trade count, win rate, total R, etc.)

Then print a leaderboard per variant, ranked by total R, with a minimum trade
count filter so rarely-firing symbols don't top the table on small samples.

NOTE ON DATA: yfinance intraday data is capped at roughly the last 60 days
and is delayed/adjusted for many instruments. The verdict from this tool is
a starting point for live paper-trading, not a statistically-conclusive
edge claim. Re-run regularly as the market regime changes.

Usage:
    python backtest/rank_universe.py
    python backtest/rank_universe.py --universe SPY QQQ IWM AAPL MSFT
    python backtest/rank_universe.py --universe-file my_tickers.txt
    python backtest/rank_universe.py --days 30 --min-trades 3 --top 5
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents/agent2-analyst/tools"))

from config import settings  # noqa: E402
import strategies  # noqa: E402
# Reuse backtest/run.py primitives — do NOT re-implement
from backtest.run import _load_candles, _run_strategy, _summarize  # noqa: E402


# ---------- Default universe ----------
# Hand-picked to satisfy FVG+ORB preconditions: liquid US instruments with
# a clean cash open, enough intraday range to produce meaningful OR breakouts,
# and full yfinance 1-min coverage.
DEFAULT_UNIVERSE = [
    # Broad ETFs — consistent volume, predictable open behavior
    "SPY", "QQQ", "IWM", "DIA",
    # Sector ETFs — more directional intraday moves
    "XLF", "XLK", "XLE",
    # Mega-cap tech — high 1-min liquidity, known volatility
    "AAPL", "MSFT", "NVDA", "GOOGL", "META", "TSLA", "AMZN",
]


# ---------- Row in the leaderboard ----------

@dataclass
class SymbolResult:
    symbol: str
    variant: str
    sessions: int
    trades: int
    wins: int
    losses: int
    winrate: float
    total_r: float
    avg_r: float
    final_equity: float
    max_drawdown_pct: float
    error: Optional[str] = None


# ---------- Data seeding ----------

def _fetch_to_db(symbol: str, days: int, db_path: str) -> bool:
    """Pull 5m + 1m candles via yfinance into a fresh `candles` table.
    Returns True if data was successfully stored.
    """
    try:
        import yfinance as yf
    except ImportError:
        print("ERROR: yfinance not installed. `pip install yfinance`")
        return False

    period = f"{days}d"
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS candles (
            symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,
            timestamp_utc TEXT NOT NULL,
            open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
            close REAL NOT NULL, volume REAL NOT NULL,
            PRIMARY KEY (symbol, timeframe, timestamp_utc)
        );
    """)

    total = 0
    for interval in ("5m", "1m"):
        try:
            df = yf.download(
                tickers=symbol, interval=interval, period=period,
                progress=False, auto_adjust=False,
            )
        except Exception as exc:
            print(f"  [{symbol}] fetch failed for {interval}: {exc}")
            conn.close()
            return False

        if df is None or df.empty:
            print(f"  [{symbol}] no {interval} data returned")
            continue

        rows = []
        for ts, row in df.iterrows():
            ts_utc = ts.tz_convert("UTC") if ts.tzinfo else ts.tz_localize("UTC")
            vol = float(row["Volume"])
            if vol != vol:  # NaN guard
                vol = 0.0
            rows.append((
                symbol, interval, ts_utc.isoformat(),
                float(row["Open"]), float(row["High"]),
                float(row["Low"]), float(row["Close"]), vol,
            ))

        conn.executemany(
            """INSERT INTO candles
               (symbol, timeframe, timestamp_utc, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol, timeframe, timestamp_utc) DO NOTHING""",
            rows,
        )
        total += len(rows)
    conn.commit()
    conn.close()
    return total > 0


# ---------- Per-symbol evaluation ----------

def evaluate_symbol(
    symbol: str, days: int, initial_equity: float, risk_pct: float,
) -> List[SymbolResult]:
    """Seed a temp DB with one symbol's candles, run all variants, return results."""
    # Each symbol gets its own scratchpad DB so there's no cross-contamination.
    tmp = tempfile.NamedTemporaryFile(suffix=f"_{symbol}.db", delete=False)
    tmp.close()
    try:
        ok = _fetch_to_db(symbol, days, tmp.name)
        if not ok:
            return [SymbolResult(
                symbol=symbol, variant=v, sessions=0, trades=0, wins=0, losses=0,
                winrate=0.0, total_r=0.0, avg_r=0.0,
                final_equity=initial_equity, max_drawdown_pct=0.0,
                error="fetch_failed",
            ) for v in strategies.names()]

        conn = sqlite3.connect(tmp.name)
        conn.row_factory = sqlite3.Row
        sessions = _load_candles(conn, symbol, None, None)
        conn.close()

        session_dates = {d for (d, _) in sessions.keys()}
        results = []
        for variant in strategies.names():
            trades = _run_strategy(variant, sessions)
            summary = _summarize(trades, initial_equity, risk_pct)
            results.append(SymbolResult(
                symbol=symbol,
                variant=variant,
                sessions=len(session_dates),
                trades=summary["n"],
                wins=summary["wins"],
                losses=summary["losses"],
                winrate=summary["winrate"],
                total_r=summary["total_r"],
                avg_r=summary["avg_r"],
                final_equity=summary["final_equity"],
                max_drawdown_pct=summary["max_drawdown_pct"],
            ))
        return results
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


# ---------- Reporting ----------

def print_leaderboard(
    all_results: List[SymbolResult],
    variant: str,
    top_n: int,
    min_trades: int,
) -> None:
    rows = [r for r in all_results if r.variant == variant and r.error is None]
    qualified = [r for r in rows if r.trades >= min_trades]
    qualified.sort(key=lambda r: r.total_r, reverse=True)

    print()
    print("=" * 86)
    print(f"  LEADERBOARD — {variant}   (min trades: {min_trades}, showing top {top_n})")
    print("=" * 86)
    if not qualified:
        print(f"  No symbols had ≥{min_trades} trades under {variant}. "
              f"Consider lowering --min-trades or --days.")
        excluded = [r for r in rows if r.trades < min_trades and r.trades > 0]
        if excluded:
            print("  (These fired but below the trade-count floor:)")
            for r in sorted(excluded, key=lambda r: r.total_r, reverse=True):
                print(f"    {r.symbol:6}  trades={r.trades}  totalR={r.total_r:+.2f}")
        return

    header = f"  {'rank':<5} {'symbol':<8} {'sessions':>9} {'trades':>7} {'W/L':>7} {'win%':>6} {'totalR':>9} {'avgR':>8} {'maxDD%':>8}"
    print(header)
    print("-" * 86)
    for i, r in enumerate(qualified[:top_n], start=1):
        print(f"  {i:<5} {r.symbol:<8} {r.sessions:>9} {r.trades:>7} "
              f"{r.wins:>3}/{r.losses:<3} {r.winrate*100:>5.1f}% "
              f"{r.total_r:>+9.2f} {r.avg_r:>+8.3f} {r.max_drawdown_pct:>7.2f}%")
    print()


def print_failures(all_results: List[SymbolResult]) -> None:
    failed = {r.symbol for r in all_results if r.error == "fetch_failed"}
    if failed:
        print(f"Note: {len(failed)} symbol(s) failed to fetch and were skipped: "
              f"{', '.join(sorted(failed))}")


# ---------- Main ----------

def main() -> int:
    p = argparse.ArgumentParser(description="Rank a universe of tickers by FVG+ORB fitness.")
    p.add_argument("--universe", nargs="+", default=None,
                   help=f"Space-separated tickers. Default: built-in {len(DEFAULT_UNIVERSE)}-ticker list.")
    p.add_argument("--universe-file",
                   help="Path to a file with one ticker per line. Overrides --universe.")
    p.add_argument("--days", type=int, default=30,
                   help="Lookback window in days (yfinance caps intraday at ~60). Default: 30.")
    p.add_argument("--min-trades", type=int, default=3,
                   help="Minimum trades for a symbol to be ranked. Default: 3.")
    p.add_argument("--top", type=int, default=5,
                   help="How many top symbols per variant to print. Default: 5.")
    p.add_argument("--initial-equity", type=float, default=settings.INITIAL_EQUITY)
    p.add_argument("--risk-per-trade", type=float, default=settings.RISK_PER_TRADE)
    args = p.parse_args()

    # Resolve universe
    if args.universe_file:
        with open(args.universe_file) as f:
            universe = [line.strip().upper() for line in f if line.strip() and not line.startswith("#")]
    elif args.universe:
        universe = [t.upper() for t in args.universe]
    else:
        universe = list(DEFAULT_UNIVERSE)

    if not universe:
        print("Empty universe. Provide --universe or --universe-file.")
        return 2

    print(f"Ranking {len(universe)} symbols over ~{args.days} days: {', '.join(universe)}")
    print(f"Strategies under test: {', '.join(strategies.names())}")
    print()

    all_results: List[SymbolResult] = []
    for i, symbol in enumerate(universe, start=1):
        print(f"[{i}/{len(universe)}] {symbol} ...")
        results = evaluate_symbol(symbol, args.days, args.initial_equity, args.risk_per_trade)
        all_results.extend(results)
        for r in results:
            if r.error:
                continue
            print(f"  {r.variant}: {r.trades} trades, {r.wins}W/{r.losses}L, "
                  f"totalR={r.total_r:+.2f}")

    for variant in strategies.names():
        print_leaderboard(all_results, variant, args.top, args.min_trades)

    print_failures(all_results)

    # Final verdict: cross-variant winner per symbol
    print("=" * 86)
    print("  PER-SYMBOL WINNER (which variant produced more total R on each symbol)")
    print("=" * 86)
    by_symbol: Dict[str, List[SymbolResult]] = {}
    for r in all_results:
        if r.error or r.trades == 0:
            continue
        by_symbol.setdefault(r.symbol, []).append(r)

    for symbol in sorted(by_symbol):
        rs = by_symbol[symbol]
        if len(rs) < 2:
            continue
        winner = max(rs, key=lambda r: r.total_r)
        margin = winner.total_r - min(r.total_r for r in rs)
        print(f"  {symbol:6}  → {winner.variant:12} wins by {margin:+.2f}R "
              f"(totalR across variants: " +
              ", ".join(f"{r.variant}={r.total_r:+.2f}" for r in rs) + ")")
    print()
    print("Reminder: yfinance intraday is ~60-day capped. Small samples can mislead.")
    print("Re-run monthly and when market regime changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
