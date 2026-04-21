# FVG + ORB Trading Agents

A three-agent paper-trading system that detects Fair Value Gap + Opening Range Breakout setups and simulates the trades, with Telegram reporting.

## Architecture

Three independent agents share a single SQLite database. No direct calls, no queues, no shared memory — just tables.

```
   ┌─────────────┐      candles       ┌─────────────┐      signals       ┌─────────────┐
   │   Agent 1   │ ─────────────────► │   Agent 2   │ ─────────────────► │   Agent 3   │
   │ Data        │                    │ Analyst     │                    │ Investor    │
   │ Retriever   │                    │ (FVG + ORB) │                    │ (Simulator) │
   └─────────────┘                    └─────────────┘                    └─────────────┘
         │                                   │                                   │
         └───────────────────────────────────┴───────────────────────────────────┘
                                             ▼
                                   ┌──────────────────┐
                                   │  telegram/bot.py │
                                   └──────────────────┘
```

| Agent | Reads | Writes |
| --- | --- | --- |
| 1 Data Retriever | — | `candles`, `agent_events` |
| 2 Analyst | `candles` | `signals` |
| 3 Investor | `signals`, `candles` | `trades`, `stats` |
| Telegram bot | all | `telegram_cursor` |

## Strategy: FVG + ORB

1. **Opening Range** = first 15 minutes of the session (three 5-min candles). Gives `OR_High` and `OR_Low`.
2. **Breakout** = the first 5-min candle that *closes* beyond `OR_High` (long bias) or below `OR_Low` (short bias).
3. **FVG** on 1-min candles after breakout, matching direction:
   - Bullish: `C1.high < C3.low` → gap zone `[C1.high, C3.low]`
   - Bearish: `C1.low > C3.high` → gap zone `[C3.high, C1.low]`
4. **Entry** = when price retraces to touch the FVG zone (at zone edge).
5. **Stop Loss** = opposite side of the FVG zone.
6. **Take Profit** = 2× SL distance (2R).
7. **Risk** = 1% of simulated equity.
8. **One signal per session, max.**

## Quickstart

```bash
# 1. Python deps
pip install -r requirements.txt

# 2. Verify the strategy logic works on synthetic data (no network needed)
python tests/run_tests.py
# or: pytest -q tests/

# 3. Environment
export TELEGRAM_BOT_TOKEN="123456:ABC..."
export TELEGRAM_CHAT_ID="-100..."
export TRADING_SYMBOL="SPY"                # yfinance ticker
export TRADING_EXCHANGE_UTC_OFFSET="-4"    # EDT; use -5 in winter

# 4. Run each agent in its own process (or via OpenClaw)
python agents/agent1-data-retriever/tools/fetch_candle_data.py --loop &
python agents/agent2-analyst/tools/strategy2_checker.py --loop &
python agents/agent3-investor/tools/trade_simulator.py --loop &
python telegram/bot.py &
```

## File map

```
agents/
  agent1-data-retriever/
    SOUL.md                          identity & rules
    AGENTS.md                        knows Agent 2
    tools/fetch_candle_data.py       yfinance → candles table
  agent2-analyst/
    SOUL.md                          identity & FVG+ORB rules
    AGENTS.md                        knows Agents 1 & 3
    tools/strategy2_checker.py       candles → signal
  agent3-investor/
    SOUL.md                          identity & simulation rules
    AGENTS.md                        knows Agent 2
    tools/trade_simulator.py         signal → trade + stats
telegram/
  bot.py                             notifications for all agents
config/
  settings.py                        symbol, tokens, strategy params
tests/
  test_pipeline.py                   synthetic end-to-end tests
  run_tests.py                       zero-dep runner (no pytest required)
config.json                          OpenClaw bindings, Telegram, GitHub MCP
requirements.txt                     pinned Python deps
README.md                            this file
```

## Key design decisions

- **DB as message bus.** Crash-safe, inspectable, no extra infra.
- **Each agent idempotent.** Safe to restart at any time.
- **One signal per session.** Enforced by a `UNIQUE(session_date, symbol)` constraint on `signals`.
- **Conservative SL-first fill.** When a 1-min candle's range covers both SL and TP, we assume SL hit first. This is a pessimistic backtest, which is the correct bias for paper trading.
- **UTC throughout.** Session windows are translated from exchange-local to UTC at fetch and compare time. Every timestamp in the DB is UTC ISO-8601.

## Extending

- **Live trading.** Replace `trade_simulator.py` with a broker adapter. Everything upstream stays identical.
- **Multi-symbol.** Swap `settings.SYMBOL` for a list and loop; the DB primary keys already include `symbol`.
- **New strategies.** Add `strategy3_checker.py` next to `strategy2_checker.py`. Signals table is strategy-agnostic.

## Caveats

- `yfinance` intraday data is limited to the last ~60 days and is delayed 15 min for many instruments. For real-time trading you need a proper market data feed.
- DST transitions: `EXCHANGE_UTC_OFFSET_HOURS` is a hardcoded int. Flip it seasonally or wire in `pytz` / `zoneinfo` if you need automation.
- SQLite is fine for single-host paper trading. Swap to Postgres if you run multiple nodes.
