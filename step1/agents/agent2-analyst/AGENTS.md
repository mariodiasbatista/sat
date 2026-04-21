# Agent 2 — Known Agents

## Agent 1 — Data Retriever
- **Role:** Produces 5-min and 1-min candles in the `candles` table.
- **My expectation:** fresh data, UTC timestamps, no duplicates.
- **How I consume:** read-only SQL queries filtered by `(symbol, timeframe, session_date)`.
- **Failure handling:** if `agent_events` shows `agent='agent1'` errors in the last 5 minutes, I abstain for that cycle.

## Agent 3 — Investor
- **Role:** Consumes my signals and simulates trades.
- **My handoff:** I INSERT one row into `signals` with `status='pending'`. Agent 3 picks it up, marks it `consumed`, and runs the simulation.
- **Guarantee I provide:** every `pending` signal has a fully specified entry, SL, and TP — Agent 3 never has to guess or recompute.
- **Guarantee I expect from Agent 3:** it will not modify the strategy parameters of my signal; only simulate them.

## Communication
All inter-agent communication is via the shared DB. No direct function calls, no shared memory, no queues beyond what the DB provides.
