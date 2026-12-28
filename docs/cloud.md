# Run it 24/7 on a free cloud server

The trader needs a computer that's awake at 9:00, 13:00 and 16:10 New York time. If you'd rather not leave your own machine on, run it
on an Oracle Cloud **Always Free** server instead.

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
- **Clock:** any time zone. The timer names New York's.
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
  (`private/state/account.json`) stay on the machine that made them, so the first run here asks for the agentic
  account's number once; ask Claude to look it up with the Robinhood tools instead of typing it. Its drawdown peak
  starts fresh on this machine.
- **`/setup` adds the `fp-start` alias** to `~/.bashrc`, which a terminal opened before `/setup` hasn't
  loaded: run `source ~/.bashrc` once there (new terminals and tmux windows pick it up on their own).
- **Then the steps only you can do:** `/mcp` → robinhood-trading → Authenticate (it opens in the desktop's
  Chrome), and the news keys: put `FP_SEC_USER_AGENT`, `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY` in
  `~/fine-print/.env` (git-ignored) with your own editor, then check them with `uv run fp news NVDA --hours 72`.
- **Paper only:** `uv run fp paper start --cash <amount>` starts the account the bot trades in, and the hook refuses every real
  order; it syncs through your private repo like the rest of your data.
- **Try it:** `uv run fp run check` asks for one live quote the way a run does. `uv run fp run --rehearse` prints a day's steps and does
  none of them.
- **Start the timer.** It needs no open session, and starts again by itself after a reboot:

```sh
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/fine-print.service <<'EOF'
[Unit]
Description=fine-print: the run that's due

[Service]
Type=oneshot
WorkingDirectory=%h/fine-print
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/env uv run fp run
TimeoutStartSec=5h
EOF
cat > ~/.config/systemd/user/fine-print.timer <<'EOF'
[Unit]
Description=fine-print: morning, afternoon and record run, half days included

[Timer]
OnCalendar=Mon..Fri 09:00 America/New_York
OnCalendar=Mon..Fri 10:00 America/New_York
OnCalendar=Mon..Fri 13:00 America/New_York
OnCalendar=Mon..Fri 13:10 America/New_York
OnCalendar=Mon..Fri 16:10 America/New_York
Persistent=true

[Install]
WantedBy=timers.target
EOF
sudo loginctl enable-linger "$USER"      # keeps it going when you're logged out
systemctl --user daemon-reload && systemctl --user enable --now fine-print.timer
systemctl --user list-timers fine-print.timer
```

`fp run` works out which run is due, and does nothing on a holiday or at a time that isn't one of that day's.

**Coming from a session that scheduled its own runs?** Close it when you start the timer, so both don't do the day. To go back, stop
the timer (`systemctl --user disable --now fine-print.timer`).

Already trading on another computer? Hand off from it first ([Using more than one machine](running.md#using-more-than-one-machine)), and close
that session, or stop the timer there, so both don't do the runs.

## Day to day

The guide covers SSH, tmux and the remote desktop. For the trader:

| To | Do |
|---|---|
| Check on it from anywhere (even a phone SSH app) | SSH in, then `journalctl --user -u fine-print -n 50`, or ask Claude in the folder how today went |
| Re-log in to Robinhood or Claude | the server's desktop, then `/mcp` or `/login` |
| Update | it updates itself each run, the rules included. `claude update` now and then keeps Claude Code current |
| After a reboot (yours or Oracle maintenance) | nothing: the timer comes back, and does a run it missed that day. The next run catches up on stops and sales |
| Stop it | `systemctl --user disable --now fine-print.timer`. The safety stops are then filled at the next run, whenever that is |
| Track results | your private repo on GitHub, synced every run |

## Troubleshooting

| Symptom | Fix |
|---|---|
| `fp news` reports `filings_error` or `news_error` | the keys in `~/fine-print/.env` are missing or wrong; the error names which |
| No run started | `systemctl --user list-timers fine-print.timer` shows the next one. After a logout, check that lingering is on: `loginctl show-user "$USER" -p Linger` |
| A run stopped with "is set, and Claude Code would bill that" | an Anthropic API key is in the environment or in `.env`: remove it, so the agents use your plan |

For the server itself, see the [guide's troubleshooting](https://github.com/chasechipres/dev-setup/blob/main/docs/oracle-cloud.md#troubleshooting).
