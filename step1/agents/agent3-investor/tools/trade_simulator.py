"""
trade_simulator.py
------------------
Agent 3 (Investor) tool.

Two-phase resolution:
  1. Claim a pending signal → mark consumed + insert an OPEN trade row
     (outcome=NULL). Atomic and idempotent.
  2. For every open trade, walk forward through 1-min candles and resolve
     it if SL / TP / session-end is reached.

Per-strategy bookkeeping: every trade and stats row is keyed by the signal's
`strategy` field. Multiple strategies maintain independent equity curves so
they can be compared head-to-head without interfering with each other.

Usage:
    python trade_simulator.py             # single pass
    python trade_simulator.py --loop      # check every 30s
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from config import settings  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [agent3] %(levelname)s %(message)s",
)
log = logging.getLogger("agent3.sim")


TRADES_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id       INTEGER NOT NULL UNIQUE,
    session_date    TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    strategy        TEXT NOT NULL DEFAULT '',
    direction       TEXT NOT NULL,
    entry           REAL NOT NULL,
    sl              REAL NOT NULL,
    tp              REAL NOT NULL,
    units           REAL NOT NULL,
    entry_ts_utc    TEXT NOT NULL,
    exit_price      REAL,
    exit_ts_utc     TEXT,
    pnl_cash        REAL,
    pnl_r           REAL,
    outcome         TEXT,                -- 'tp' | 'sl' | 'time_stop' | NULL while open
    duration_min    INTEGER,
    equity_after    REAL
);

-- One row per strategy. Each strategy has its own equity curve.
CREATE TABLE IF NOT EXISTS stats (
    strategy        TEXT PRIMARY KEY,
    total_trades    INTEGER NOT NULL DEFAULT 0,
    wins            INTEGER NOT NULL DEFAULT 0,
    losses          INTEGER NOT NULL DEFAULT 0,
    win_rate        REAL    NOT NULL DEFAULT 0,
    total_r         REAL    NOT NULL DEFAULT 0,
    avg_r           REAL    NOT NULL DEFAULT 0,
    equity          REAL    NOT NULL,
    peak_equity     REAL    NOT NULL,
    max_drawdown    REAL    NOT NULL DEFAULT 0,
    updated_utc     TEXT    NOT NULL
);
"""


# ------------------------------ DB ------------------------------

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.DB_PATH)
    conn.executescript(TRADES_SCHEMA)
    conn.row_factory = sqlite3.Row
    # Live migration for older DBs missing the strategy column on trades
    cols = [r[1] for r in conn.execute("PRAGMA table_info(trades)").fetchall()]
    if "strategy" not in cols:
        conn.execute("ALTER TABLE trades ADD COLUMN strategy TEXT NOT NULL DEFAULT ''")
        conn.commit()
    return conn


def _ensure_stats_row(conn: sqlite3.Connection, strategy: str) -> None:
    conn.execute(
        """INSERT OR IGNORE INTO stats (strategy, equity, peak_equity, updated_utc)
           VALUES (?, ?, ?, ?)""",
        (strategy, settings.INITIAL_EQUITY, settings.INITIAL_EQUITY,
         datetime.now(timezone.utc).isoformat()),
    )


def _current_equity(conn: sqlite3.Connection, strategy: str) -> float:
    row = conn.execute("SELECT equity FROM stats WHERE strategy = ?", (strategy,)).fetchone()
    return row["equity"] if row else settings.INITIAL_EQUITY


# ------------------------------ Phase 1: open ------------------------------

def _claim_pending_signal(conn: sqlite3.Connection) -> Optional[sqlite3.Row]:
    """Atomically claim one pending signal: mark consumed and open a trade row."""
    conn.execute("BEGIN IMMEDIATE")
    sig = conn.execute(
        "SELECT * FROM signals WHERE status = 'pending' ORDER BY id ASC LIMIT 1"
    ).fetchone()
    if sig is None:
        conn.execute("COMMIT")
        return None

    strategy = sig["strategy"] or "unknown"
    _ensure_stats_row(conn, strategy)
    equity = _current_equity(conn, strategy)
    risk_cash = equity * settings.RISK_PER_TRADE
    risk_px = abs(sig["entry"] - sig["sl"])
    units = risk_cash / risk_px if risk_px > 0 else 0.0

    conn.execute(
        """
        INSERT INTO trades
          (signal_id, session_date, symbol, strategy, direction, entry, sl, tp,
           units, entry_ts_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (sig["id"], sig["session_date"], sig["symbol"], strategy, sig["direction"],
         sig["entry"], sig["sl"], sig["tp"], units, sig["ts_emitted_utc"]),
    )
    conn.execute("UPDATE signals SET status = 'consumed' WHERE id = ?", (sig["id"],))
    conn.execute("COMMIT")
    log.info("Opened trade for signal %d [%s] (%s units=%.4f).",
             sig["id"], strategy, sig["direction"], units)
    return sig


# ------------------------------ Phase 2: resolve ------------------------------

def _try_resolve_trade(conn: sqlite3.Connection, trade: sqlite3.Row) -> bool:
    rows = conn.execute(
        """
        SELECT timestamp_utc, high, low, close FROM candles
        WHERE symbol = ? AND timeframe = '1m' AND timestamp_utc > ?
        ORDER BY timestamp_utc ASC
        """,
        (trade["symbol"], trade["entry_ts_utc"]),
    ).fetchall()
    if not rows:
        return False

    direction = trade["direction"]
    sl, tp = trade["sl"], trade["tp"]
    session_end = settings.session_end_utc(datetime.fromisoformat(trade["entry_ts_utc"]))

    resolution: Optional[tuple[float, str, str]] = None

    for r in rows:
        ts = datetime.fromisoformat(r["timestamp_utc"])
        high, low, close = r["high"], r["low"], r["close"]

        if direction == "LONG":
            sl_hit, tp_hit = low <= sl, high >= tp
        else:
            sl_hit, tp_hit = high >= sl, low <= tp

        if sl_hit:   # conservative SL-first tiebreaker
            resolution = (sl, "sl", r["timestamp_utc"]); break
        if tp_hit:
            resolution = (tp, "tp", r["timestamp_utc"]); break
        if ts >= session_end:
            resolution = (close, "time_stop", r["timestamp_utc"]); break

    if resolution is None:
        return False

    exit_px, outcome, exit_ts = resolution
    _close_trade(conn, trade, exit_px, exit_ts, outcome)
    return True


def _close_trade(
    conn: sqlite3.Connection,
    trade: sqlite3.Row,
    exit_px: float,
    exit_ts: str,
    outcome: str,
) -> None:
    strategy = trade["strategy"] or "unknown"
    _ensure_stats_row(conn, strategy)
    equity = _current_equity(conn, strategy)
    risk_cash = equity * settings.RISK_PER_TRADE

    if trade["direction"] == "LONG":
        pnl_cash = trade["units"] * (exit_px - trade["entry"])
    else:
        pnl_cash = trade["units"] * (trade["entry"] - exit_px)
    pnl_r = pnl_cash / risk_cash if risk_cash > 0 else 0.0

    entry_dt = datetime.fromisoformat(trade["entry_ts_utc"])
    exit_dt = datetime.fromisoformat(exit_ts)
    duration_min = int((exit_dt - entry_dt).total_seconds() // 60)
    new_equity = equity + pnl_cash

    conn.execute(
        """UPDATE trades
              SET exit_price=?, exit_ts_utc=?, pnl_cash=?, pnl_r=?,
                  outcome=?, duration_min=?, equity_after=?
            WHERE id=?""",
        (exit_px, exit_ts, pnl_cash, pnl_r, outcome, duration_min, new_equity, trade["id"]),
    )

    # Per-strategy aggregate
    agg = conn.execute(
        """
        SELECT
          COUNT(*)                                     AS n,
          SUM(CASE WHEN pnl_r > 0 THEN 1 ELSE 0 END)   AS wins,
          SUM(CASE WHEN pnl_r <= 0 THEN 1 ELSE 0 END)  AS losses,
          COALESCE(SUM(pnl_r), 0)                      AS total_r,
          COALESCE(AVG(pnl_r), 0)                      AS avg_r
        FROM trades WHERE outcome IS NOT NULL AND strategy = ?
        """,
        (strategy,),
    ).fetchone()

    prev = conn.execute(
        "SELECT peak_equity, max_drawdown FROM stats WHERE strategy = ?",
        (strategy,),
    ).fetchone()
    peak = max(prev["peak_equity"], new_equity)
    dd = max(prev["max_drawdown"], (peak - new_equity) / peak if peak > 0 else 0.0)

    conn.execute(
        """UPDATE stats SET
             total_trades=?, wins=?, losses=?, win_rate=?,
             total_r=?, avg_r=?, equity=?, peak_equity=?, max_drawdown=?, updated_utc=?
           WHERE strategy=?""",
        (agg["n"], agg["wins"], agg["losses"],
         (agg["wins"] / agg["n"]) if agg["n"] else 0.0,
         agg["total_r"], agg["avg_r"],
         new_equity, peak, dd,
         datetime.now(timezone.utc).isoformat(),
         strategy),
    )
    conn.commit()
    log.info("Closed [%s] %s %s: exit=%.4f pnl=%.2f (%.2fR) → equity=%.2f",
             strategy, trade["direction"], outcome, exit_px, pnl_cash, pnl_r, new_equity)


def _resolve_open_trades(conn: sqlite3.Connection) -> int:
    open_trades = conn.execute(
        "SELECT * FROM trades WHERE outcome IS NULL ORDER BY id ASC"
    ).fetchall()
    closed = 0
    for t in open_trades:
        if _try_resolve_trade(conn, t):
            closed += 1
    return closed


# ------------------------------ Entry point ------------------------------

def run_once() -> None:
    conn = _db()
    try:
        _claim_pending_signal(conn)
        _resolve_open_trades(conn)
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
            log.exception("simulator failed")
        time.sleep(30)


if __name__ == "__main__":
    main()
