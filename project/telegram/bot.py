"""
telegram/bot.py
---------------
Lightweight Telegram reporter for all three agents.

Polls the shared DB and sends notifications when:
- Agent 1 logs an error in `agent_events`
- Agent 2 emits a new signal in `signals`
- Agent 3 closes a trade in `trades`
- End-of-session: posts the daily stats summary

Usage:
    python bot.py        # run forever, polling every 15s
"""
from __future__ import annotations

import logging
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import settings  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [telegram] %(levelname)s %(message)s",
)
log = logging.getLogger("telegram.bot")

API = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}"


def send(text: str) -> None:
    if not settings.TELEGRAM_BOT_TOKEN or not settings.TELEGRAM_CHAT_ID:
        log.warning("Telegram not configured; skipping message.")
        return
    try:
        resp = requests.post(
            f"{API}/sendMessage",
            json={"chat_id": settings.TELEGRAM_CHAT_ID, "text": text, "parse_mode": "Markdown"},
            timeout=10,
        )
        resp.raise_for_status()
    except Exception as exc:
        log.error("Telegram send failed: %s", exc)


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS telegram_cursor (
            name  TEXT PRIMARY KEY,
            value INTEGER NOT NULL
        );
        """
    )
    for name in ("events", "signals", "trades"):
        conn.execute(
            "INSERT OR IGNORE INTO telegram_cursor (name, value) VALUES (?, 0)",
            (name,),
        )
    conn.commit()
    return conn


def _cursor(conn: sqlite3.Connection, name: str) -> int:
    return conn.execute(
        "SELECT value FROM telegram_cursor WHERE name = ?", (name,)
    ).fetchone()["value"]


def _set_cursor(conn: sqlite3.Connection, name: str, value: int) -> None:
    conn.execute("UPDATE telegram_cursor SET value = ? WHERE name = ?", (value, name))
    conn.commit()


# ------------------------------ Formatters ------------------------------

def fmt_event(row: sqlite3.Row) -> str:
    return f"⚠️ *Agent {row['agent'][-1]} {row['level']}*\n{row['message']}\n_{row['ts_utc']}_"


def fmt_signal(row: sqlite3.Row) -> str:
    arrow = "🟢" if row["direction"] == "LONG" else "🔴"
    return (
        f"{arrow} *{row['direction']} signal — {row['symbol']}*\n"
        f"Entry: `{row['entry']:.4f}`\n"
        f"SL:    `{row['sl']:.4f}`\n"
        f"TP:    `{row['tp']:.4f}`\n"
        f"OR: [{row['or_low']:.4f}, {row['or_high']:.4f}]\n"
        f"_{row['ts_emitted_utc']}_"
    )


def fmt_trade(row: sqlite3.Row) -> str:
    icon = {"tp": "✅", "sl": "❌", "time_stop": "⏱️"}.get(row["outcome"], "❔")
    return (
        f"{icon} *Trade closed — {row['direction']} {row['symbol']}*\n"
        f"Outcome: `{row['outcome']}`\n"
        f"Exit:    `{row['exit_price']:.4f}`\n"
        f"P&L:     `{row['pnl_cash']:+.2f}` ({row['pnl_r']:+.2f}R)\n"
        f"Equity:  `{row['equity_after']:.2f}`\n"
        f"Duration: {row['duration_min']} min"
    )


# ------------------------------ Poll loop ------------------------------

def poll_once(conn: sqlite3.Connection) -> None:
    # Events (Agent 1 errors)
    last = _cursor(conn, "events")
    rows = conn.execute(
        "SELECT * FROM agent_events WHERE id > ? AND level = 'error' ORDER BY id ASC",
        (last,),
    ).fetchall()
    for r in rows:
        send(fmt_event(r))
        _set_cursor(conn, "events", r["id"])

    # Signals (Agent 2)
    last = _cursor(conn, "signals")
    rows = conn.execute(
        "SELECT * FROM signals WHERE id > ? ORDER BY id ASC", (last,),
    ).fetchall()
    for r in rows:
        send(fmt_signal(r))
        _set_cursor(conn, "signals", r["id"])

    # Trades (Agent 3)
    last = _cursor(conn, "trades")
    rows = conn.execute(
        "SELECT * FROM trades WHERE id > ? AND outcome IS NOT NULL ORDER BY id ASC",
        (last,),
    ).fetchall()
    for r in rows:
        send(fmt_trade(r))
        _set_cursor(conn, "trades", r["id"])


def main() -> None:
    send("🚀 Trading agents online.")
    conn = _db()
    try:
        while True:
            try:
                poll_once(conn)
            except sqlite3.OperationalError:
                pass  # tables may not exist until agents run
            except Exception:
                log.exception("poll failed")
            time.sleep(15)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
