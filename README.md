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

## Two strategies, one toggle

Two FVG + ORB variants are implemented. They live as **separate hermetic modules** in `agents/agent2-analyst/tools/strategies/` — no strategy imports another, and at runtime exactly one is active. Never mixed.

| Variant | OR window | Source |
|---|---|---|
| `fvg_orb_5m` | first 5-min candle alone (09:30–09:35) | The instructional video |
| `fvg_orb_15m` | first three 5-min candles (09:30–09:45) | Conventional ORB |

Pick with an env var (or leave the default):

```bash
export TRADING_ACTIVE_STRATEGY=fvg_orb_5m    # default — the video's logic
# or
export TRADING_ACTIVE_STRATEGY=fvg_orb_15m   # conventional
```

Both share everything downstream of the OR window:
1. **Breakout** = first 5-min candle that *closes* beyond the OR (long or short).
2. **FVG** on 1-min, classical 3-candle definition, matching direction.
3. **Entry** at the near FVG-zone edge on retracement.
4. **Stop Loss** at the far zone edge.
5. **Take Profit** at `RR_MULTIPLE` × risk (default 2R).
6. **Risk** = 1% of simulated equity per trade.
7. **One signal per session per variant**, enforced by `UNIQUE(session_date, symbol, strategy)`.

## Which variant is more profitable? Don't guess — backtest

`backtest/run.py` replays every registered strategy against whatever candle history you have in the DB and prints a head-to-head comparison. It doesn't touch the live `signals`/`trades` tables, so it's safe to run alongside live agents.

```bash
# Compare all variants on all available history for the configured symbol
python backtest/run.py

# Narrow by date range
python backtest/run.py --from 2026-03-01 --to 2026-04-15

# Just one strategy
python backtest/run.py --only fvg_orb_5m
```

Sample output:
```
BACKTEST COMPARISON
metric                fvg_orb_15m       fvg_orb_5m
Trades                8                 14
Wins / Losses         5 / 3             9 / 5
Win rate              62.5%             64.3%
Total R               +7.00R            +13.00R
Final equity ($)      $10,725.43        $11,389.12
Max drawdown          2.11%             3.47%

On this data set: 'fvg_orb_5m' ends with the highest equity (+$663.69, +6.64% of initial vs the worst).
```

**Honesty caveat**: a handful of historical sessions is not enough to declare a winner with statistical confidence. Run it on as much data as you can gather, including losing weeks, before trusting the verdict. The tool measures, it doesn't guarantee.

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
