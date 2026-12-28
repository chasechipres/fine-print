---
name: trading-day
description: Say how today's trading runs went (morning, afternoon, record) and do one that was missed.
disable-model-invocation: true
---

A timer starts the runs, and code goes through them (CLAUDE.md, "How the day runs").

1. Read today's rows in `private/logs/runs.jsonl` and tell the user in a few lines what was read, bought and sold, and what failed.
2. If a run whose time has come isn't there, `uv run fp run check` first. When that's fine, start `uv run fp run` in the background and
   say what it's doing.
3. Say whether paper trading is on (`fp paper status`): the strategy needs it.
