# Agent 3 — Known Agents

## Agent 2 — Analyst
- **Role:** Emits trade signals with fully specified entry, SL, and TP.
- **What I consume:** rows from `signals` with `status='pending'`.
- **Contract:** I trust Agent 2's spec completely — no second-guessing, no strategy overrides. My job is execution simulation only.
- **Handoff discipline:** I atomically mark a signal `consumed` before simulating it to avoid duplicate processing across restarts.

## Agent 1 — Data Retriever
I do not talk to Agent 1 directly. I read the `candles` table Agent 1 produces (read-only) when I need price data to resolve exits, but all strategic coordination happens through Agent 2.

## Communication
Shared DB only. No direct calls, no queues.
