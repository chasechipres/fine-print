---
name: trading-day
description: Start the trading day - run whichever of today's cycles is due per CLAUDE.md (pre-market, open, after-close) and schedule the rest, plus the exit loop.
disable-model-invocation: true
---

Start the trading day per CLAUDE.md.

Run the cycle that's due now: before 9:36 ET, the pre-market cycle (and the open cycle after it, if it's
already 9:36 by then); between 9:36 and 10:30 ET, the open cycle if today's reads are saved, else the pre-market
cycle and then the open cycle; later in the session, an exit check; after the close, the after-close cycle. Say
whether the account is in paper or live mode (`fp paper status`).

Finish by following CLAUDE.md's Schedule section, so the rest of today's cycles (or the next trading day's) and
the self-paced exit loop are in place.
