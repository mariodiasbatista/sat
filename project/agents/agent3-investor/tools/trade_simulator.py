"""
trade_simulator.py
------------------
Agent 3 (Investor) tool.

Two-phase resolution:
  1. Claim a pending signal → mark consumed + insert an OPEN trade row
     (outcome=NULL). This is atomic and idempotent.
  2. For every open trade, walk forward through 1-min candles and resolve
     it if SL / TP / session-end is reached.

A trade is never lost between restarts — any open trade row is retried on
every cycle.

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

CREATE TABLE IF NOT EXISTS stats (
    id              INTEGER PRIMARY KEY CHECK (id = 1),
    total_trades    INTEGER NOT NULL,
    wins            INTEGER NOT NULL,
    losses          INTEGER NOT NULL,
    win_rate        REAL    NOT NULL,
    total_r         REAL    NOT NULL,
    avg_r           REAL    NOT NULL,
    equity          REAL    NOT NULL,
    peak_equity     REAL    NOT NULL,
    max_drawdown    REAL    NOT NULL,
    updated_utc     TEXT    NOT NULL
);
"""


# ------------------------------ DB ------------------------------

def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.DB_PATH)
    conn.executescript(TRADES_SCHEMA)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """INSERT OR IGNORE INTO stats
           (id, total_trades, wins, losses, win_rate, total_r, avg_r,
            equity, peak_equity, max_drawdown, updated_utc)
           VALUES (1, 0, 0, 0, 0, 0, 0, ?, ?, 0, ?)""",
        (settings.INITIAL_EQUITY, settings.INITIAL_EQUITY,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    return conn


def _current_equity(conn: sqlite3.Connection) -> float:
    return conn.execute("SELECT equity FROM stats WHERE id = 1").fetchone()["equity"]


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

    equity = _current_equity(conn)
    risk_cash = equity * settings.RISK_PER_TRADE
    risk_px = abs(sig["entry"] - sig["sl"])
    units = risk_cash / risk_px if risk_px > 0 else 0.0

    conn.execute(
        """
        INSERT INTO trades
          (signal_id, session_date, symbol, direction, entry, sl, tp,
           units, entry_ts_utc)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (sig["id"], sig["session_date"], sig["symbol"], sig["direction"],
         sig["entry"], sig["sl"], sig["tp"], units, sig["ts_emitted_utc"]),
    )
    conn.execute("UPDATE signals SET status = 'consumed' WHERE id = ?", (sig["id"],))
    conn.execute("COMMIT")
    log.info("Opened trade for signal %d (%s units=%.4f).", sig["id"], sig["direction"], units)
    return sig


# ------------------------------ Phase 2: resolve ------------------------------

def _try_resolve_trade(conn: sqlite3.Connection, trade: sqlite3.Row) -> bool:
    """Try to resolve an open trade. Returns True if closed."""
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
    entry, sl, tp = trade["entry"], trade["sl"], trade["tp"]
    session_end = settings.session_end_utc(datetime.fromisoformat(trade["entry_ts_utc"]))

    resolution: Optional[tuple[float, str, str]] = None  # (exit_px, outcome, exit_ts)

    for r in rows:
        ts = datetime.fromisoformat(r["timestamp_utc"])
        high, low, close = r["high"], r["low"], r["close"]

        if direction == "LONG":
            sl_hit, tp_hit = low <= sl, high >= tp
        else:
            sl_hit, tp_hit = high >= sl, low <= tp

        # Conservative SL-first tiebreaker
        if sl_hit:
            resolution = (sl, "sl", r["timestamp_utc"])
            break
        if tp_hit:
            resolution = (tp, "tp", r["timestamp_utc"])
            break
        if ts >= session_end:
            resolution = (close, "time_stop", r["timestamp_utc"])
            break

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
    equity = _current_equity(conn)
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
        """
        UPDATE trades
           SET exit_price = ?, exit_ts_utc = ?, pnl_cash = ?, pnl_r = ?,
               outcome = ?, duration_min = ?, equity_after = ?
         WHERE id = ?
        """,
        (exit_px, exit_ts, pnl_cash, pnl_r, outcome, duration_min, new_equity, trade["id"]),
    )

    agg = conn.execute(
        """
        SELECT
          COUNT(*)                                     AS n,
          SUM(CASE WHEN pnl_r > 0 THEN 1 ELSE 0 END)   AS wins,
          SUM(CASE WHEN pnl_r <= 0 THEN 1 ELSE 0 END)  AS losses,
          COALESCE(SUM(pnl_r), 0)                      AS total_r,
          COALESCE(AVG(pnl_r), 0)                      AS avg_r
        FROM trades WHERE outcome IS NOT NULL
        """
    ).fetchone()

    prev = conn.execute("SELECT peak_equity, max_drawdown FROM stats WHERE id = 1").fetchone()
    peak = max(prev["peak_equity"], new_equity)
    dd = max(prev["max_drawdown"], (peak - new_equity) / peak if peak > 0 else 0.0)

    conn.execute(
        """
        UPDATE stats SET
          total_trades = ?, wins = ?, losses = ?,
          win_rate = ?, total_r = ?, avg_r = ?,
          equity = ?, peak_equity = ?, max_drawdown = ?, updated_utc = ?
        WHERE id = 1
        """,
        (agg["n"], agg["wins"], agg["losses"],
         (agg["wins"] / agg["n"]) if agg["n"] else 0.0,
         agg["total_r"], agg["avg_r"],
         new_equity, peak, dd,
         datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    log.info(
        "Closed %s %s: exit=%.4f pnl=%.2f (%.2fR) → equity=%.2f",
        trade["direction"], outcome, exit_px, pnl_cash, pnl_r, new_equity,
    )


def _resolve_open_trades(conn: sqlite3.Connection) -> int:
    """Try to close every currently-open trade. Returns count closed."""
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
        # Phase 1: claim any new signal (at most one per pass)
        _claim_pending_signal(conn)
        # Phase 2: try to resolve every open trade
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
