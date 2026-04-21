# Checkpoint: step1

**Saved:** 2026-04-21
**Scope:** Three-agent FVG + ORB paper-trading system with two hermetic
strategy variants (`fvg_orb_5m`, `fvg_orb_15m`), on/off toggle via
`TRADING_ACTIVE_STRATEGY`, and a head-to-head backtest comparator at
`backtest/run.py`. Six passing synthetic tests. No live data yet.

## What exists at this checkpoint
- Agent 1 (data retriever) fetches 5m + 1m candles via yfinance
- Agent 2 (analyst) loads one strategy variant and emits ≤1 signal per
  (session, symbol, strategy)
- Agent 3 (investor) two-phase resolves signals into simulated trades
- Telegram bot posts signals/trades/errors
- `backtest/run.py` ranks all registered strategies on whatever is
  already in the `candles` table
- 6/6 synthetic tests pass (`python tests/run_tests.py`)

## What does NOT exist at this checkpoint
- No live historical backtest — sandbox has no network
- No multi-symbol universe ranker
- No broker adapter (still paper-only)
