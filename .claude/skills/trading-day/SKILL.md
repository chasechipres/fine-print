---
name: trading-day
description: Start the trading day - run whichever of today's runs is due per CLAUDE.md (morning, afternoon, record) and schedule the rest.
disable-model-invocation: true
---

Start the trading day per CLAUDE.md.

Do the run that's due now: before 14:30 ET, the morning run if today's reads aren't saved; from 14:30 ET until the close, the
afternoon run; after the close, the record run if today's isn't logged. Say whether paper trading is on
(`fp paper status`): the strategy needs it.

Finish by following CLAUDE.md's Schedule section, so the rest of today's runs and the next session's are in place.
