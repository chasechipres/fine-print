# Private instructions: this account and its owner

The public CLAUDE.md is the playbook; this file is what's specific to you. Claude reads both every session
(the public file imports this one). The values below are placeholders: change each line marked **EDIT** to
fit you, and delete what doesn't apply. Commit it with `fp sync`.

## Autonomy grant

**EDIT** (keep, change or delete this paragraph; without it Claude asks before every order):

From the account owner: you may place, modify and cancel orders in the agentic account through the
`robinhood-trading` MCP tools without asking me first, when the trade follows CLAUDE.md's rules and passes the
guardrails hook. That covers opening entries, protective stops and exits. This grant never extends to other
accounts, to blocked symbols, or to editing `private/guardrails.toml` or the hook.

## The account

- **EDIT** Size and goal: a small ($X,XXX) account funded with money I can afford to lose, aiming for
  growth. Describe your risk appetite here; the limits themselves live in `private/guardrails.toml`.
- Paper trading only (`fp paper start --cash 5000`): the strategy buys shares on paper.
- **EDIT** Deposits or withdrawals: I'll say when I make one, so the daily loss baseline and the drawdown
  peak can be read correctly.

## Time zone and schedule

- **EDIT** I'm on **Eastern time**. Give me times in it.
- A timer starts the runs at 9:00, 13:00 and 16:10 New York time.

## Blocked symbols and why

`private/guardrails.toml` blocks them; this is the reasoning, so ideas get dropped for the right reason.

- **EDIT** (example) **SPY, VOO, IVV, SPLG, SPYM:** I buy an S&P 500 fund in another account (a 401k, an
  IRA, automatic investing), and a loss on any S&P 500 fund here inside 30 days of a buy there can be a wash
  sale. Delete this line if it doesn't apply, and uncomment the block in `guardrails.toml` if it does.
- **EDIT** (example) **ABC, XYZ:** I hold them in another account; don't trade them here in either
  direction. List yours, or delete this line.

## Anything else

- **EDIT** Add standing preferences here: sectors to avoid, how you like a day summed up, and so on. Delete this line
  if there's nothing.
