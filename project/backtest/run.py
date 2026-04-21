"""
backtest/run.py
---------------
Head-to-head backtester.

Loads all 5-min and 1-min candles from the `candles` table, groups them by
session (calendar date in UTC), runs EVERY registered strategy against each
session, and prints a side-by-side comparison.

What it does NOT do:
  - Fetch data. Run agent1 (or seed the DB manually) first.
  - Paper-trade live. It's pure historical replay.
  - Resolve ambiguous SL/TP fills any differently than the live simulator
    (conservative SL-first tiebreaker, 2R target, 1% risk).

Usage:
    python backtest/run.py
    python backtest/run.py --symbol SPY
    python backtest/run.py --from 2026-03-01 --to 2026-04-15
    python backtest/run.py --initial-equity 25000
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents/agent2-analyst/tools"))

from config import settings  # noqa: E402
import strategies  # noqa: E402
from strategies import Candle, Signal  # noqa: E402


# ------------------------------ Data loading ------------------------------

def _load_candles(
    conn: sqlite3.Connection,
    symbol: str,
    date_from: Optional[date],
    date_to: Optional[date],
) -> Dict[Tuple[date, str], List[Candle]]:
    """Return {(session_date, timeframe): [Candle,...]}."""
    params = [symbol]
    where = "symbol = ?"
    if date_from:
        where += " AND timestamp_utc >= ?"
        params.append(datetime.combine(date_from, datetime.min.time()).isoformat())
    if date_to:
        where += " AND timestamp_utc < ?"
        params.append(datetime.combine(date_to + timedelta(days=1), datetime.min.time()).isoformat())

    rows = conn.execute(
        f"""SELECT timeframe, timestamp_utc, open, high, low, close
              FROM candles WHERE {where}
              ORDER BY timestamp_utc ASC""",
        params,
    ).fetchall()

    out: Dict[Tuple[date, str], List[Candle]] = defaultdict(list)
    for r in rows:
        ts = datetime.fromisoformat(r["timestamp_utc"])
        out[(ts.date(), r["timeframe"])].append(
            Candle(ts=ts, open=r["open"], high=r["high"], low=r["low"], close=r["close"])
        )
    return out


# ------------------------------ Trade simulation ------------------------------

def _simulate_trade(signal: Signal, c1_after: List[Candle], session_end: datetime) -> str:
    """
    Walk forward through 1-min candles starting AFTER the retracement bar.
    Returns one of: 'tp', 'sl', 'time_stop'.

    Matches live simulator's rules: conservative SL-first tiebreaker.
    """
    for c in c1_after:
        if signal.direction == "LONG":
            sl_hit, tp_hit = c.low <= signal.sl, c.high >= signal.tp
        else:
            sl_hit, tp_hit = c.high >= signal.sl, c.low <= signal.tp
        if sl_hit:
            return "sl"
        if tp_hit:
            return "tp"
        if c.ts >= session_end:
            return "time_stop"
    return "time_stop"  # ran out of data


def _pnl_r(signal: Signal, outcome: str) -> float:
    """R multiple for a given outcome. Time stops assumed break-even here."""
    if outcome == "tp":
        return abs(signal.tp - signal.entry) / abs(signal.entry - signal.sl)
    if outcome == "sl":
        return -1.0
    return 0.0  # time_stop — conservative assumption


# ------------------------------ Per-strategy run ------------------------------

def _run_strategy(
    strat_name: str,
    sessions: Dict[Tuple[date, str], List[Candle]],
) -> List[dict]:
    """Run one strategy across all sessions. Returns list of trade dicts."""
    strat = strategies.get(strat_name)
    session_dates = sorted({d for (d, _) in sessions.keys()})
    trades: List[dict] = []

    for session_date in session_dates:
        c5 = sessions.get((session_date, "5m"), [])
        c1 = sessions.get((session_date, "1m"), [])
        if not c5 or not c1:
            continue

        session_start = c5[0].ts
        signal = strat.detect(c5, c1, session_start)
        if signal is None:
            continue

        # Resolve after the retracement candle (that's the entry bar).
        c1_after = [c for c in c1 if c.ts > signal.retracement_ts]
        session_end = max(c1[-1].ts, signal.retracement_ts)
        outcome = _simulate_trade(signal, c1_after, session_end)
        trades.append({
            "date": session_date,
            "direction": signal.direction,
            "entry": signal.entry, "sl": signal.sl, "tp": signal.tp,
            "outcome": outcome,
            "r": _pnl_r(signal, outcome),
        })
    return trades


# ------------------------------ Reporting ------------------------------

def _summarize(trades: List[dict], initial_equity: float, risk_pct: float) -> dict:
    if not trades:
        return {"n": 0, "wins": 0, "losses": 0, "winrate": 0.0,
                "total_r": 0.0, "avg_r": 0.0, "expectancy_pct": 0.0,
                "final_equity": initial_equity, "max_drawdown_pct": 0.0}
    wins = sum(1 for t in trades if t["r"] > 0)
    losses = sum(1 for t in trades if t["r"] < 0)
    total_r = sum(t["r"] for t in trades)
    avg_r = total_r / len(trades)

    # Compound equity at fixed-fractional 1% risk per trade
    equity = initial_equity
    peak = equity
    max_dd_pct = 0.0
    for t in trades:
        equity *= (1 + risk_pct * t["r"])
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        max_dd_pct = max(max_dd_pct, dd)

    return {
        "n": len(trades),
        "wins": wins,
        "losses": losses,
        "winrate": wins / len(trades),
        "total_r": total_r,
        "avg_r": avg_r,
        "expectancy_pct": risk_pct * avg_r * 100,
        "final_equity": equity,
        "max_drawdown_pct": max_dd_pct * 100,
    }


def _print_report(results: Dict[str, dict], initial_equity: float) -> None:
    strat_names = list(results.keys())
    widths = {"metric": 22, "col": 18}
    print()
    print("=" * (widths["metric"] + widths["col"] * len(strat_names) + 2))
    print("BACKTEST COMPARISON")
    print("=" * (widths["metric"] + widths["col"] * len(strat_names) + 2))

    # Header
    row = "metric".ljust(widths["metric"])
    for n in strat_names:
        row += n.ljust(widths["col"])
    print(row)
    print("-" * (widths["metric"] + widths["col"] * len(strat_names) + 2))

    def pr(label, fmt, key):
        row = label.ljust(widths["metric"])
        for n in strat_names:
            v = results[n][key]
            row += fmt.format(v).ljust(widths["col"])
        print(row)

    pr("Trades",              "{}",       "n")
    pr("Wins / Losses",       "",         "n")  # overwritten below
    # Override for wins/losses combined
    row = "Wins / Losses".ljust(widths["metric"])
    for n in strat_names:
        row += f"{results[n]['wins']} / {results[n]['losses']}".ljust(widths["col"])
    print(row)
    pr("Win rate",             "{:.1%}",    "winrate")
    pr("Total R",              "{:+.2f}R",  "total_r")
    pr("Avg R",                "{:+.3f}R",  "avg_r")
    pr("Expectancy / trade",   "{:+.3f}%",  "expectancy_pct")
    pr("Final equity ($)",     "${:,.2f}",  "final_equity")
    pr("Max drawdown",         "{:.2%}",    "max_drawdown_pct")

    print("-" * (widths["metric"] + widths["col"] * len(strat_names) + 2))
    # Winner callout
    if len(strat_names) > 1:
        winner = max(strat_names, key=lambda n: results[n]["final_equity"])
        margin = results[winner]["final_equity"] - min(results[n]["final_equity"] for n in strat_names)
        delta_pct = (margin / initial_equity) * 100
        print(f"On this data set: '{winner}' ends with the highest equity "
              f"(+${margin:,.2f}, +{delta_pct:.2f}% of initial vs the worst).")
    print()


# ------------------------------ Main ------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Compare all registered strategies on historical candles.")
    parser.add_argument("--symbol", default=settings.SYMBOL)
    parser.add_argument("--from", dest="date_from", type=lambda s: datetime.fromisoformat(s).date())
    parser.add_argument("--to",   dest="date_to",   type=lambda s: datetime.fromisoformat(s).date())
    parser.add_argument("--initial-equity", type=float, default=settings.INITIAL_EQUITY)
    parser.add_argument("--risk-per-trade", type=float, default=settings.RISK_PER_TRADE)
    parser.add_argument("--only", help="Run only one strategy by name")
    args = parser.parse_args()

    conn = sqlite3.connect(settings.DB_PATH)
    conn.row_factory = sqlite3.Row
    sessions = _load_candles(conn, args.symbol, args.date_from, args.date_to)
    conn.close()

    if not sessions:
        print(f"No candles found in {settings.DB_PATH} for symbol={args.symbol}.")
        print("Run agent1-data-retriever first (or seed the DB manually).")
        return 2

    session_dates = sorted({d for (d, _) in sessions.keys()})
    print(f"Loaded {len(sessions)} (session, timeframe) groups across {len(session_dates)} sessions "
          f"[{session_dates[0]} .. {session_dates[-1]}]")

    names = [args.only] if args.only else strategies.names()
    results: Dict[str, dict] = {}
    for name in names:
        trades = _run_strategy(name, sessions)
        results[name] = _summarize(trades, args.initial_equity, args.risk_per_trade)
        print(f"  {name}: {results[name]['n']} signals, "
              f"{results[name]['wins']}W/{results[name]['losses']}L, "
              f"total={results[name]['total_r']:+.2f}R")

    _print_report(results, args.initial_equity)
    return 0


if __name__ == "__main__":
    sys.exit(main())
