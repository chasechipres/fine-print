# Run it 24/7 on a free cloud server

The trader needs a session that stays open and a computer that stays awake. If you'd rather not leave your own
machine on, run it on an Oracle Cloud **Always Free** server instead.

**First, set up the server** with my [free cloud server guide](https://github.com/chasechipres/dev-setup/blob/main/docs/oracle-cloud.md):
the Oracle account with a $0 guarantee, the server, a desktop for browser logins, and Claude Code. Stop after its
step 3, then come back here. That guide moved out of this repo because more than one project uses it.

**You also need** everything in the README's [Run it](../README.md#run-it): a Robinhood agentic account, a Claude Pro or
Max plan, a GitHub account and free Alpaca news keys.

> The server holds live logins: Claude, GitHub, your news keys, and the Robinhood MCP connection to your agentic account.
> Keep SSH key-only and never open the remote-desktop port to the internet.

- [Before you start](#before-you-start) · [Start the trader](#start-the-trader) · [Day to day](#day-to-day) · [Troubleshooting](#troubleshooting)

## Before you start

- **Size:** 2 OCPU / 12 GB for the trader alone, or 1 OCPU / 6 GB to leave half of the free allowance for something else.
- **Clock:** `timedatectl` should show the time zone your `private/CLAUDE.md` names, since cron uses the server's clock.
  Eastern is the template's default: `sudo timedatectl set-timezone America/New_York`.
- **Tools:** the secret scan before each commit needs `gitleaks`, and the code needs `uv`. The guide installs both.

## Start the trader

In a terminal **inside the remote desktop** (so browser logins land in that Chrome), start a tmux session and
follow [Setup](setup.md#install):

```sh
tmux new -s trader
gh auth login --web --git-protocol https && gh auth setup-git
git config --global user.name "Your Name" && git config --global user.email "you@example.com"   # fp sync commits
gh repo clone chasechipres/fine-print && cd fine-print
claude                                     # then: /login, /setup
```

- **Log in with `/login`** using your Claude plan.
- **`/setup`** detects Linux, checks the tools, and makes or clones your private folder (`--github` is the right
  choice here, so a lost server loses nothing). Already trading elsewhere? Have it clone your existing private
  repo rather than make a new one, so your limits, journal and exit plans come with you. Your account values
  (`private/state/account.json`) stay on the machine that made them, so the first cycle here asks for the agentic
  account's number once; ask Claude to look it up with the Robinhood tools instead of typing it. Its drawdown peak
  starts fresh on this machine.
- **`/setup` adds the `fp-start` alias** to `~/.bashrc`, which a terminal opened before `/setup` hasn't
  loaded: run `source ~/.bashrc` once there (new terminals and tmux windows pick it up on their own).
- **Then the steps only you can do:** `/mcp` → robinhood-trading → Authenticate (it opens in the desktop's
  Chrome), and the news keys: put `FP_SEC_USER_AGENT`, `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY` in
  `~/fine-print/.env` (git-ignored) with your own editor, then check them with `uv run fp news NVDA --hours 72`.
- **Paper first:** `uv run fp paper start --cash <amount>` makes the hook refuse every real order until you end
  paper trading; the paper account syncs through your private repo like the rest of your data.
- **Start the day:** `/trading-day`. From then on the session schedules its own cycles each day, as on any
  machine. Use the [session-start command](running.md#using-more-than-one-machine) whenever you restart it.

Already trading on another computer? Hand off from it first ([Using more than one machine](running.md#using-more-than-one-machine)), and close
that session so both don't run exit checks.

## Day to day

The guide covers SSH, tmux and the remote desktop. For the trader:

| To | Do |
|---|---|
| Check on it from anywhere (even a phone SSH app) | SSH in, then `tmux attach -t trader`; detach with **Ctrl+B, D** (never type `exit` there) |
| Re-log in to Robinhood or Claude | the server's desktop, then `/mcp` or `/login` |
| Update | it updates itself each cycle; when it asks for a restart, exit `claude` and run the session-start command in the same tmux window |
| After a reboot (yours or Oracle maintenance) | SSH in → `tmux new -s trader` → `cd fine-print` → session-start command → `/trading-day`. Resting stops protect positions meanwhile; the remote desktop is only needed if a login expired. |
| Track results | your private repo on GitHub, synced every cycle |

## Troubleshooting

| Symptom | Fix |
|---|---|
| `fp news` reports `filings_error` or `news_error` | the keys in `~/fine-print/.env` are missing or wrong; the error names which |
| Cycles run at the wrong times | `timedatectl` should show the zone `private/CLAUDE.md` names; change one to match the other |

For the server itself, see the [guide's troubleshooting](https://github.com/chasechipres/dev-setup/blob/main/docs/oracle-cloud.md#troubleshooting).
