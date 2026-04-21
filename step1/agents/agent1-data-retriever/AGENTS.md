# Agent 1 — Known Agents

## Agent 2 — Analyst
- **Role:** Reads the candles I produce and detects FVG + ORB setups.
- **Handoff contract:**
  - Agent 2 reads from the `candles` table.
  - Agent 2 expects fresh 5-min candles within 30 seconds of each 5-min mark.
  - Agent 2 expects fresh 1-min candles within 15 seconds of each 1-min mark.
- **Communication:** Indirect, via the shared database. No direct calls.
- **On failure:** If I cannot fetch data, I write a row to the `agent_events` table with `agent='agent1'`, `level='error'`. Agent 2 watches this table and will skip its cycle accordingly.

## Agent 3
I do not know Agent 3. I do not interact with Agent 3. Any coordination between us goes through Agent 2.
