"""The day, run by code: a system timer starts `fp run`, and this goes through the steps, starts each agent with a time limit,
and buys and sells what the agents' saved answers say. No Claude session has to stay open.

    morning    9:00 ET   the finder, then the readers
    afternoon  13:00     stops, the review and every sale first; then new news, the decision, more research, and the buys
    record     16:10     raise the stops, log the account, follow every read; on Fridays the weekly review

(On a half day the last two are at 10:00 and 13:10.) `due` picks the run, so the timer can fire at all five times every day.

Each agent is a `claude -p` of its own (`claude`), signed in with the owner's Claude plan. It starts without CLAUDE.md, and it
can't ask anybody anything: what would need a yes is refused. It answers through `fp`, the way it always has, and this only
reads what got saved. An API key in the environment would be used and billed instead of the plan, so the run stops when it
finds one (`paid_key`).

A step that fails is said and skipped, never guessed, and what protects the account doesn't wait for any agent. Only two
machines writing private/ at once stops a run. Each run leaves a row in logs/runs.jsonl.
"""

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from . import guardrails, hook, init, lock, mine, outcomes, paper, paths, record, sessions, strategy

RUNS = {"morning": "09:00", "afternoon": "13:00", "record": "16:10"}  # ET, on a day that closes at 16:00
HALF_DAY = {"morning": "09:00", "afternoon": "10:00", "record": "13:10"}
RUNNING = paths.STATE / "run.lock"  # on this machine only
STUCK_HOURS = 5
AT_ONCE, STOCKS_EACH = 8, 6  # readers side by side, and the stocks each one gets
MINUTES = {"finder": 45, "reader": 35, "reviewer": 25, "decider": 35, "second-opinion": 35, "quotes": 4, "weekly": 30}
QUOTES_TOOL = "mcp__robinhood-trading__get_equity_quotes"


class Stop(Exception):
    """The run can't go on: the owner has to look."""


def paid_key() -> str | None:
    """Why `claude -p` would bill an API account instead of using the plan, or None."""
    found = [k for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
             if os.environ.get(k)]
    return f"{', '.join(found)} is set, and Claude Code would bill that instead of your plan: remove it" if found else None


def claude(agent: str | None, prompt: str, minutes: float, session: str, extra: tuple[str, ...] = ()) -> str | None:
    """Run one agent to its end, or stop it after `minutes`. Returns why it failed, or None."""
    return answer(agent, prompt, minutes, session, extra)[0]


def answer(agent: str | None, prompt: str, minutes: float, session: str, extra: tuple[str, ...] = ()) -> tuple[str | None, str]:
    """(why it failed or None, what it said last). agent None: plain Claude with CLAUDE.md, for the weekly review."""
    env = dict(os.environ)
    if agent or extra:  # an agent started this way would get CLAUDE.md, which its own file leaves out
        env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
    cmd = ["claude", "-p", prompt, *(["--agent", agent] if agent else []), "--session-id", session, "--output-format", "json",
           "--permission-mode", "auto", "--permission-prompts", "none", *extra]
    try:
        p = subprocess.Popen(cmd, cwd=paths.ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", start_new_session=True)
    except OSError as e:
        return f"claude didn't start: {e}", ""
    try:
        out, err = p.communicate(timeout=minutes * 60)
    except subprocess.TimeoutExpired:
        _end(p)
        return f"stopped after {minutes:.0f} minutes", ""
    try:
        got = json.loads(out)
        got = got[-1] if isinstance(got, list) else got
        failed = got.get("is_error") or p.returncode
        said = str(got.get("result") or "")
        return ((said or got.get("subtype") or "it ended on an error")[:300] if failed else None), said
    except (ValueError, AttributeError, IndexError):
        return f"no answer ({(err or out or 'nothing printed').strip()[-300:]})", ""


def _end(p: subprocess.Popen) -> None:
    """Stop an agent and every command it started."""
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        with contextlib.suppress(OSError):
            os.killpg(p.pid, sig) if hasattr(os, "killpg") else p.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.communicate(timeout=10)
            return


def transcript(session: str) -> Path | None:
    """Where Claude Code kept this session's messages."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return next(iter((home / "projects").glob(f"*/{session}.jsonl")), None)


def due(now: datetime, done: set[str]) -> str | None:
    """The latest of today's runs whose time has come, unless it's in `done`. A late start (a reboot) still counts, but
    a morning run gives way once the afternoon's time has come, which does the full search itself."""
    if not sessions.is_session(now.date()):
        return None
    times = RUNS if sessions.close_time(now.date()) == sessions.CLOSE else HALF_DAY
    started = [r for r, at in times.items() if at <= now.strftime("%H:%M")]
    return started[-1] if started and started[-1] not in done else None


class Day:
    """One run. Tests swap the clock, the agents, the prices and the files; `rehearse` prints the steps and does none."""

    def __init__(self, at: strategy.Places | None = None, look: strategy.Look | None = None, cfg: dict | None = None,
                 now=guardrails.now_et, ask=claude, sleep=time.sleep, rehearse: bool = False):
        self.at, self.look, self.cfg, self.now = at or strategy.Places(), look or strategy.Look(), cfg, now
        self._ask, self._sleep, self.rehearse = ask, sleep, rehearse
        self.said: list[str] = []
        self.failed: list[str] = []

    # ---- small parts

    def say(self, text: str) -> None:
        self.said.append(text)
        sys.stdout.write(f"{self.now():%H:%M} {text}\n")  # in one piece, since agents finish side by side
        sys.stdout.flush()

    def step(self, name: str, fn, default=None):
        """Do one step. When it fails, say so and go on with `default`."""
        if self.rehearse:
            self.say(f"would do: {name}")
            return default
        try:
            return fn()
        except Stop:
            raise
        except Exception as e:
            self.failed.append(f"{name}: {type(e).__name__}: {e}"[:300])
            self.say(f"FAILED {self.failed[-1]}")
            return default

    def clock(self, hhmm: str) -> datetime:
        """That time today; three hours earlier on a half day. Times here are written for a 16:00 close."""
        h, m = map(int, hhmm.split(":"))
        return self.now() + timedelta(minutes=sessions.minutes_to_close(self.now()) - (16 * 60 - h * 60 - m))

    def past(self, hhmm: str) -> bool:
        return self.now() >= self.clock(hhmm)

    def sync(self, message: str = "", pull_only: bool = False) -> None:
        def go():
            try:
                init.sync(message, pull_only=pull_only)
            except ValueError as e:
                if init.two_writers(str(e)):
                    raise Stop(str(e)) from e
                raise  # GitHub is down: the next sync carries this along
        self.step(f"sync ({message or 'pull'})", go)

    def agent(self, name: str, prompt: str, until: str | None = None, saved=lambda: True, again: bool = True,
              nothing_is_fine: bool = False) -> bool:
        """Start an agent and wait for it. `saved` says whether its answer got into the logs; when it didn't, the agent gets
        one more try with the reason. until: the time it's stopped at, whatever its own limit. nothing_is_fine: it may end
        well with nothing to save."""
        def go():
            why = None
            for _ in range(1 + again):
                left = min([MINUTES[name], *([(self.clock(until) - self.now()).total_seconds() / 60] if until else [])])
                if left < 2:
                    why = why or "no time left for it"
                    break
                session = str(uuid.uuid4())
                why = self._ask(name, prompt + (f"\n\nYour last try didn't work: {why}" if why else ""), left, session)
                if name in strategy.AGENTS and (f := transcript(session)):
                    hook.ran({"agent_type": name, "agent_transcript_path": str(f)})
                if saved() or nothing_is_fine and not why:  # what counts is the answer, also when it was stopped after saving it
                    return True
                why = why or "nothing was saved"
            raise ValueError(why)
        return bool(self.step(f"{name}: {prompt.splitlines()[0]}", go, self.rehearse))

    def quotes(self, symbols: list[str]) -> dict[str, tuple[float, float]]:
        """Fresh bids and asks from Robinhood: Claude makes the call, and the hook records what comes back."""
        def go():
            why = self._ask(None, f"Call {QUOTES_TOOL} once for exactly these symbols, then stop: {', '.join(symbols)}. "
                            "Don't do anything else.", MINUTES["quotes"], str(uuid.uuid4()), ("--allowedTools", QUOTES_TOOL))
            got = {s: q for s, q in paper.quotes(self.now()).items() if s in symbols}
            if not got:
                raise ValueError(why or "the hook recorded none")
            return got
        return self.step(f"quotes for {', '.join(symbols)}", go, {}) if symbols else {}

    def today(self, log: str) -> list[dict]:
        return [r for r in strategy.load(log, self.at) if r["date"] == self.now().date().isoformat()]

    # ---- finding and reading

    def find(self, prompt: str, until: str | None = None) -> list[dict]:
        """What the finder adds to today's list."""
        wider, before, asked = "wider search" in prompt, len(strategy.load("finds", self.at)), len(self.today("research"))
        self.agent("finder", prompt, until, nothing_is_fine="new since" in prompt, saved=lambda: (
            len(self.today("research")) > asked if wider else len(strategy.load("finds", self.at)) > before))
        if self.rehearse:
            return [{"symbol": "EACH-ONE"}]
        return [r for r in strategy.load("finds", self.at)[before:] if r["picked"]]

    def read(self, found: list[dict], until: str | None = None) -> None:
        """Have each found stock read, a few readers side by side, and save after each group. The reader isn't told why the
        finder chose a stock."""
        groups = [found[i:i + STOCKS_EACH] for i in range(0, len(found), STOCKS_EACH)]
        day = self.now().date().isoformat()

        def missing(rows):
            return rows if self.rehearse else [r for r in rows if not strategy.reads._existing(f"{day}/{r['symbol']}", self.at.reads)]

        def one(rows):
            line = lambda r: f"- {r['symbol']}" + (f": {r['link']}" if r.get("link") else "")
            for _ in range(1 if self.rehearse else 2):  # the second time only for the stocks that got no form
                if rows := missing(rows):
                    self.agent("reader", "Read these stocks\n" + "\n".join(map(line, rows)), until, lambda: not missing(rows), again=False)

        with ThreadPoolExecutor(AT_ONCE) as pool:
            for done in [pool.submit(one, g) for g in groups]:
                done.result()
                self.sync(f"reads {day}")
        if groups and not self.rehearse:
            self.say(f"read {len(found) - len(missing(found))} of {len(found)} stocks")

    def few(self) -> bool:
        return len(self.step("the reads that wait", lambda: strategy.decidable(self.now(), self.at), [])) < strategy.READS_WANTED

    # ---- the runs

    def morning(self) -> None:
        self.read(self.find("The morning run"))
        if self.few():
            self.read(self.find("The wider search"))
        self.say(f"{len(self.step('the reads that wait', lambda: strategy.decidable(self.now(), self.at), []))} stocks have real news")

    def afternoon(self) -> None:
        self.protect()
        if not self.past("15:15"):
            full = "" if any(f["at"][11:16] < "12:30" for f in self.today("finds")) else (
                "\nThe morning run didn't happen, so this is the full search.")
            self.read(self.find("The afternoon run: what's new since this morning" + full, "15:10"), "15:10")
            if self.few() and not self.past("14:30"):
                self.read(self.find("The wider search", "15:10"), "15:10")
        first = self.decide("15:20")
        more = self.step("enough picks?", lambda: strategy.more_research(self.now(), self.at), {"read_deeper": []} if self.rehearse else None)
        if more:
            if self.past("14:40"):
                self.buy()
            self.research(more)
            self.decide("15:45", only_second=not first)
        self.buy(last=True)

    def protect(self) -> None:
        """Everything that protects or sells, before anything that could go wrong with a new pick."""
        exits = lambda q=None: strategy.run_exits(q or {}, self.now(), self.at, self.look, self.cfg)
        got = self.step("exits", exits, {"did": [], "held": [{"symbol": "EACH-ONE"}] if self.rehearse else [], "sell_now": {}})
        self._tell(got["did"])
        if got["held"]:
            self.agent("reviewer", "Today's review", saved=lambda: bool(self.today("reviews")))
        said = {r["symbol"]: r for r in self.today("reviews") if r["verdict"] == "sell"}
        gone = {h["symbol"] for h in got["held"] if h.get("no_prices")}
        over = (self.step("what's still due", exits, got) or got)["sell_now"] if got["sell_now"] else {}  # less what was extended
        prices = self.quotes(sorted(({*over, *said} & {p["symbol"] for p in strategy._plans(self.at)}) - gone))
        for sym, r in said.items():
            self._tell([self.step(f"sell {sym}", lambda: strategy.sell(sym, prices.get(sym), self.now(), self.at, self.look, self.cfg,
                                                                      price=r.get("price") if sym in gone else None))], sym)
        if over:
            self._tell(self.step("sell what's due", lambda: exits(prices), {"did": []})["did"])
        self.sync(f"orders {self.now():%Y-%m-%d}")

    def decide(self, until: str, only_second: bool = False) -> bool:
        """Both agents judge every waiting read, and code makes the decisions. Returns whether the decider answered."""
        waiting = self.step("the reads that wait", lambda: strategy.decidable(self.now(), self.at), ["EACH-ONE"] if self.rehearse else [])
        ok = True
        if waiting:
            for rid in waiting:  # looked up once, so both judge the same numbers
                self.step(f"facts for {rid}", lambda: strategy.same_facts(rid, self.now(), self.at, self.look))
            names = strategy.AGENTS[1:] if only_second else strategy.AGENTS
            count = lambda name: sum(a["agent"] == name for a in self.today("answers"))
            had = {n: count(n) for n in names}
            with ThreadPoolExecutor(2) as pool:
                # never twice: when the decider can't, the second opinion is there for that
                got = list(pool.map(lambda n: self.agent(n, "Decide every read that's waiting", until, lambda: count(n) > had[n],
                                                         again=False), names))
            ok = not only_second and got[0]
        for d in self.step("settle", lambda: strategy.settle(self.now(), self.at), []):
            if d["date"] == self.now().date().isoformat():
                self.say(f"{d['verdict']} {d['symbol']} ({d['p_beats_spy']:.0%}): {d['why']}" + (f" [{d['instead']}]" if d.get("instead") else ""))
        self.sync(f"decisions {self.now():%Y-%m-%d}")
        return ok

    def research(self, more: dict) -> None:
        """One extra round when there's too little to buy. Nobody is told what was decided."""
        late = "\nThere's little time: bring 5 stocks at most." if self.past("14:40") else ""
        with ThreadPoolExecutor(2) as pool:
            deeper = pool.submit(lambda: more["read_deeper"] and self.agent(
                "reader", "Read these deeper\n" + "\n".join(f"- {r['symbol']}" + (f": {r['question']}" if r.get("question") else "")
                                                            for r in more["read_deeper"]), "15:25", again=False))
            self.read(self.find("The wider search" + late, "15:20"), "15:30")
            deeper.result()

    def buy(self, last: bool = False) -> None:
        """The swap, then the picks, best first; and when nothing was bought by the `last` round, the weak pick."""
        if self.rehearse:
            return self.say("would do: wait for the last hour, then the swap, the picks and at most one weak pick")
        while self.now() < self.clock("15:00"):
            self._sleep(min(60, (self.clock("15:00") - self.now()).total_seconds() + 1))
        self.sync(pull_only=True)  # the owner's own trades may have come in since
        swap = next((r for r in self.today("reviews") if r["verdict"] == "swap"), None)
        if swap and swap["symbol"] in (held := {h["symbol"] for h in strategy.holdings(self.at)}) and swap["for"] not in held:
            self._tell([self.step("swap", lambda: strategy.swap(self.quotes([swap["symbol"], swap["for"]]), self.now(), self.at,
                                                                self.look, self.cfg))], f"{swap['symbol']} for {swap['for']}")
        tried: set[str] = set()
        searched = judged = False
        while guardrails.window({"side": "buy"}, self.now())[0]:
            picks = [s for s in strategy.ready(self.now(), self.at) if s not in tried]
            if not picks and last:
                left = self.step("weak pick", lambda: strategy.best_left(self.now(), self.at), {})
                if left.get("more_research") and not searched:  # the extra round is still owed
                    searched = True
                    self.research(left["more_research"])
                    self.decide("15:50")
                    continue
                if "judge these first" in left.get("why", ""):  # `best_left` stops waiting for them shortly before the close
                    if not judged:
                        judged = True
                        self.decide("15:50")
                    self._sleep(30)
                    continue
                self.say(f"weak pick: {left.get('weak_pick') or 'none'}, {left.get('why')}")
                picks = [left["weak_pick"]] if left.get("weak_pick") else []
            if not picks or any(r.get("account") for r in strategy._refused_today(self.now(), self.at)):
                break
            sym = picks[0]
            tried.add(sym)
            for _ in range(2):  # a missing or odd quote gets one more try
                q = self.quotes([sym]).get(sym)
                got = self.step(f"buy {sym}", lambda: strategy.buy(sym, q, self.now(), self.at, self.look, self.cfg)) or {}
                if "quote" not in " ".join(got.get("refused", [])):
                    break
            self._tell([got], sym)
        self.sync(f"orders {self.now():%Y-%m-%d}")

    def record(self) -> None:
        day = f"{self.now():%Y-%m-%d}"
        got = self.step("log the day", lambda: strategy.log_day(self.now(), self.at, self.look), {"did": [], "value": None})
        self._tell(got["did"])
        self.step("follow every read", lambda: outcomes.run(self.now(), self.at, self.look))
        self.step("follow every trade", lambda: outcomes.trades(self.now(), self.at, self.look))
        for line in self.step("your own stocks", lambda: mine.state(self.now().date(), self.at.logs)["warnings"], []):
            self.say(line)
        self.step("the track record", lambda: record.write_readme(record.render(
            record.summarize([e for e in record.load() if e.get("paper")]), paper.summary(paper.load(self.at.paper)), got["value"])))
        self.step("release the lock", lock.release)
        self.sync(f"day {day}")  # the missed-run check looks for this name
        if sessions.after(self.now().date(), 1).weekday() <= self.now().weekday():  # the week's last session
            review = paths.PRIVATE / "notes" / "reviews" / f"{day}.md"

            def write():
                if why := self._ask(None, f"Write this week's review, as CLAUDE.md's \"Weekly review\" says, to {review.relative_to(paths.ROOT)}. "
                                    "Change nothing else.", MINUTES["weekly"], str(uuid.uuid4())):
                    raise ValueError(why)
            self.step("the weekly review", write)
            self.sync(f"weekly review {day}")

    def _tell(self, rows: list, name: str = "") -> None:
        for r in rows:
            if isinstance(r, str):
                self.say(r)
            elif r and "refused" in r:
                self.say(f"refused {name or r.get('symbol', '')}: {'; '.join(r['refused']) if isinstance(r['refused'], list) else r['refused']}")
            elif r:
                self.say(", ".join(x for x in (
                    f"sold {r['sold']} ({r.get('pnl_pct', 0):+.1f}%): {r.get('why')}" if "sold" in r else "",
                    f"bought {r['bought']} at {r['price']:g}{' as a weak pick' if r.get('weak') else ''}, ${r['cost']:,.0f}" if "bought" in r else "") if x))


@contextlib.contextmanager
def only_one(path: Path | None = None):
    """No second run on this machine while one is going."""
    path = path or RUNNING
    paths.ensure(path.parent)
    with contextlib.suppress(FileNotFoundError):
        if time.time() - path.stat().st_mtime > STUCK_HOURS * 3600:
            path.unlink()  # left behind by a run that was killed
    try:
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        raise Stop("another run is still going on this machine") from None
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def update() -> None:
    """Get the newest code, then start over on it. Without a connection the run goes on with what's here."""
    try:
        init.git("pull", "-q", "--ff-only")
        subprocess.run(["uv", "sync", "-q"], cwd=paths.ROOT, check=True)
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"couldn't update ({(getattr(e, 'stderr', None) or str(e)).strip()[:200]}); going on with this version", file=sys.stderr)
    os.execv(sys.executable, [sys.executable, "-m", "fineprint", *sys.argv[1:], "--updated"])


def rehearsal(name: str) -> Day:
    """A run on the next trading day, at its usual time, that only says what it would do."""
    day = sessions.after(guardrails.now_et().date(), 1)
    times = RUNS if sessions.close_time(day) == sessions.CLOSE else HALF_DAY
    at = datetime.fromisoformat(f"{day}T{times[name]}").replace(tzinfo=guardrails.ET)
    return Day(now=lambda: at, rehearse=True)


def go(name: str | None, day: Day) -> dict:
    """Do the named run, or the one that's due, and log it."""
    done = {r["run"] for r in day.today("runs") if r.get("ended")}
    name = name or due(day.now(), done)
    if not name:
        return {"run": None, "note": "nothing is due"}
    if why := paid_key():
        raise Stop(why)
    if not paper.active(day.at.paper):
        raise Stop("paper trading isn't on, and the bot never places live orders")
    if day.rehearse:
        getattr(day, name)()
        return {"run": name, "rehearsed": True}
    started = day.now().isoformat(timespec="seconds")
    stopped = None
    with only_one():
        try:
            day.sync(pull_only=True)
            day.step("take the session lock", _lock)
            day.sync(f"start {name} {day.now():%Y-%m-%d}")
            getattr(day, name)()
        except Stop as e:
            stopped = str(e)
            day.say(f"STOPPED: {e}")
        row = {"date": started[:10], "run": name, "started": started, "ended": day.now().isoformat(timespec="seconds"),
               "said": day.said, "failed": day.failed, **({"stopped": stopped} if stopped else {})}
        strategy._append("runs", [row], day.at)
        if not stopped:
            day.sync(f"{name} run {started[:10]}")
    return row


def _lock() -> None:
    try:
        lock.acquire()
    except ValueError as e:
        raise Stop(str(e)) from e


def check(day: Day) -> dict:
    """Whether this machine can do a run by itself: the one thing it changes is the quote it asks for."""
    version = subprocess.run(["claude", "--version"], capture_output=True, text=True, check=False).stdout.strip()
    got = {"claude": version, "bills_an_api_key": paid_key() or "no", "paper_account": paper.active(day.at.paper),
           "next_run_now": due(day.now(), set()), "new_york_time": f"{day.now():%a %H:%M}"}
    return {**got, "robinhood_quote": day.quotes(["AAPL"]) or f"failed: {'; '.join(day.failed)}"}
