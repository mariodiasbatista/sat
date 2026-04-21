"""
DEMO HELPER — reads a pre-seeded DB (built by _demo_seed.py) and runs the
rank_universe pipeline on it WITHOUT calling yfinance. This exists so we can
show you what the real rank_universe.py output will look like, using fake
candles, in an offline environment.

For real data: use rank_universe.py directly.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path
from typing import List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents/agent2-analyst/tools"))

from config import settings  # noqa: E402
import strategies  # noqa: E402
from backtest.run import _load_candles, _run_strategy, _summarize  # noqa: E402
from backtest.rank_universe import SymbolResult, print_leaderboard, print_failures  # noqa: E402


def evaluate_from_db(
    db_path: str, symbol: str, initial_equity: float, risk_pct: float,
) -> List[SymbolResult]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    sessions = _load_candles(conn, symbol, None, None)
    conn.close()

    if not sessions:
        return [SymbolResult(
            symbol=symbol, variant=v, sessions=0, trades=0, wins=0, losses=0,
            winrate=0.0, total_r=0.0, avg_r=0.0,
            final_equity=initial_equity, max_drawdown_pct=0.0,
            error="no_data",
        ) for v in strategies.names()]

    session_dates = {d for (d, _) in sessions.keys()}
    results: List[SymbolResult] = []
    for variant in strategies.names():
        trades = _run_strategy(variant, sessions)
        summary = _summarize(trades, initial_equity, risk_pct)
        results.append(SymbolResult(
            symbol=symbol, variant=variant,
            sessions=len(session_dates),
            trades=summary["n"],
            wins=summary["wins"], losses=summary["losses"],
            winrate=summary["winrate"],
            total_r=summary["total_r"], avg_r=summary["avg_r"],
            final_equity=summary["final_equity"],
            max_drawdown_pct=summary["max_drawdown_pct"],
        ))
    return results


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--db", required=True)
    p.add_argument("--symbols", nargs="+", required=True)
    p.add_argument("--min-trades", type=int, default=3)
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--initial-equity", type=float, default=settings.INITIAL_EQUITY)
    p.add_argument("--risk-per-trade", type=float, default=settings.RISK_PER_TRADE)
    args = p.parse_args()

    print("=" * 86)
    print("  ⚠️  DEMO WITH SYNTHETIC DATA — NOT FOR TRADING DECISIONS  ⚠️")
    print("=" * 86)
    print(f"  Reading pre-seeded DB: {args.db}")
    print(f"  Symbols: {', '.join(args.symbols)}")
    print()

    all_results: List[SymbolResult] = []
    for sym in args.symbols:
        results = evaluate_from_db(sym, args.db, sym, args.initial_equity, args.risk_per_trade) if False else \
                  evaluate_from_db(args.db, sym, args.initial_equity, args.risk_per_trade)
        all_results.extend(results)
        for r in results:
            tag = f" [{r.error}]" if r.error else ""
            print(f"  {r.symbol:6} {r.variant:12}  trades={r.trades:>3}  "
                  f"W/L={r.wins}/{r.losses}  totalR={r.total_r:+.2f}{tag}")

    for variant in strategies.names():
        print_leaderboard(all_results, variant, args.top, args.min_trades)

    print_failures(all_results)
    print()
    print("=" * 86)
    print("  END OF DEMO — remember these numbers came from synthetic candles.")
    print("  Run `python backtest/rank_universe.py` for real yfinance data.")
    print("=" * 86)
    return 0


if __name__ == "__main__":
    sys.exit(main())
