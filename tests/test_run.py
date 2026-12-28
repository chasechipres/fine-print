"""The day run by code, with stand-ins for the agents: each saves its answer through the real functions, as `fp` would."""

import contextlib
import io
import os
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from fineprint import guardrails, hook, init, lock, paper, record, run, sessions, strategy
from tests.test_strategy import DAY, Case, at

QUOTE = (99.9, 100.0)


class Desk(Case):
    """A day at the desk: the clock moves only when an agent works or the run waits."""

    def setUp(self):
        super().setUp()
        tmp = Path(tempfile.mkdtemp())
        self.synced, self.asked, self.minutes = [], [], 10
        self.news = {"The morning run": ["ORCL", "MU"], "The wider search": [], "The afternoon run": []}
        self.chance = {"ORCL": 0.6, "MU": 0.55}
        self.broken: dict[str, str] = {}  # agent -> how it fails
        self.quoted = lambda s: QUOTE
        for target, name, value in (
                (paper, "QUOTES", tmp / "quotes.json"), (run, "RUNNING", tmp / "run.lock"), (guardrails, "load", lambda: self.cfg),
                (init, "sync", lambda m="", pull_only=False: self.synced.append(m)), (lock, "acquire", dict), (lock, "release", dict),
                (record, "write_readme", lambda b: None), (record, "load", list),
                (hook, "ran", lambda e: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.cfg["limits"].update(max_order_pct=100, max_daily_deployed_pct=200)
        out = contextlib.redirect_stdout(io.StringIO())
        out.__enter__()
        self.addCleanup(out.__exit__, None, None, None)
        env = mock.patch.dict(os.environ, {k: "" for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")})
        env.start()
        self.addCleanup(env.stop)

    def pass_time(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)
        self.look.now = self.now

    def ask(self, agent, prompt, minutes, session, extra=()):
        self.asked.append((agent, prompt, f"{self.now:%H:%M}"))
        if how := self.broken.get(agent or "quotes"):
            self.pass_time(minutes if how == "hangs" else 1)
            return {"hangs": f"stopped after {minutes:.0f} minutes", "crashes": "it ended on an error"}.get(how)
        if extra:
            symbols = prompt.split("then stop: ")[1].split(". Don't")[0].split(", ")
            paper.record_quotes({s: self.quoted(s) for s in symbols if self.quoted(s)}, self.now)
            return None
        self.pass_time(self.minutes if agent == "finder" else 1)
        if agent == "finder":
            got = next((v for k, v in self.news.items() if prompt.startswith(k)), [])
            got = got() if callable(got) else got
            strategy.find({"candidates": [{"symbol": s, "source": "sec", "why": "good news"} for s in got]}, self.now, self.at,
                          wider="wider" in prompt)
        elif agent == "reader" and prompt.startswith("Read these stocks"):
            for line in prompt.splitlines()[1:]:
                self.read(line[2:].split(":")[0])
        elif agent in strategy.AGENTS:
            ids = [r for r in strategy.decidable(self.now, self.at)]
            strategy.decide_all([self.decision(r, p_beats_spy=self.chance[r[11:]], verdict="buy" if self.chance[r[11:]] > 0.5 else "pass")
                                 for r in ids], self.now, self.at, agent)
        elif agent == "reviewer":
            strategy.review(self.reviewed, self.now, self.at)
        return None

    def go_run(self, name, start, day=None):
        self.go(day or DAY, start)
        d = run.Day(self.at, self.look, self.cfg, lambda: self.now, self.ask, lambda s: self.pass_time(s / 60))
        self.got = run.go(name, d)
        return self.got

    def agents(self):
        return [a for a, _, _ in self.asked if a]


class FullDay(Desk):
    def test_a_day_from_the_first_look_to_the_buys_and_the_record(self):
        self.go_run("morning", "09:00")
        self.assertEqual(self.agents(), ["finder", "reader", "finder"])  # two reads are too few, so it looks wider
        self.assertNotIn("good news", self.asked[1][1])  # the reader isn't told why
        self.asked.clear()
        self.go_run("afternoon", "13:00")
        self.assertEqual(sorted(self.agents()), ["decider", "finder", "finder", "second-opinion"])
        self.assertEqual(self.got["failed"], [])
        self.assertEqual(list(self.held()), ["ORCL", "MU"])  # the higher chance first
        self.assertGreaterEqual(strategy.load("runs", self.at)[-1]["ended"][11:16], "15:00")
        self.assertTrue(any("bought ORCL at 100" in s for s in self.got["said"]))
        self.go_run("record", "16:10")
        self.assertEqual(self.got["failed"], [])
        self.assertEqual(strategy.load("account", self.at)[0]["open"], 2)
        self.assertIn(f"day {DAY}", self.synced)
        self.assertFalse(any("Weekly review" in p for _, p, _ in self.asked))  # it's a Tuesday

    def test_too_little_to_buy_gets_one_more_round_and_then_the_weak_pick(self):
        self.chance = {"ORCL": 0.3, "MU": 0.47}
        self.go_run("morning", "09:00")
        self.asked.clear()
        self.news["The wider search"] = lambda: ["NKE"] if "decider" in self.agents() else []
        self.chance["NKE"] = 0.44
        self.go_run("afternoon", "13:00")
        self.assertEqual(self.agents().count("decider"), 2)
        self.assertEqual([p.splitlines()[1] for a, p, _ in self.asked if p.startswith("Read these deeper")], ["- MU"])
        self.assertEqual(list(self.held()), ["MU"])
        self.assertTrue(any("as a weak pick" in s for s in self.got["said"]))

    def test_nothing_close_means_a_day_without_a_buy(self):
        self.chance = {"ORCL": 0.3, "MU": 0.4}
        self.go_run("morning", "09:00")
        self.go_run("afternoon", "13:00")
        self.assertEqual(self.held(), {})
        self.assertTrue(any(s.startswith("weak pick: none") for s in self.got["said"]))

    def test_a_missed_morning_makes_the_afternoon_do_the_full_search(self):
        self.go_run("afternoon", "13:00")
        self.assertIn("didn't happen", self.asked[0][1])

    def test_the_last_session_of_a_week_ends_with_the_review(self):
        self.go_run("record", "16:10", date(2026, 12, 11))
        self.assertIn("Weekly review", self.asked[-1][1])
        self.assertEqual(self.synced[-2:], ["weekly review 2026-12-11", "record run 2026-12-11"])

    def test_a_half_day_runs_three_hours_earlier(self):
        day = date(2026, 12, 24)
        self.go_run("morning", "09:00", day)
        self.go_run("afternoon", "10:00", day)
        self.assertEqual(self.got["failed"], [])
        self.assertEqual(list(self.held()), ["ORCL", "MU"])
        self.assertLess(self.got["ended"][11:16], "13:00")


class Trouble(Desk):
    def test_a_decider_that_hangs_leaves_it_to_the_second_opinion_and_still_buys(self):
        self.go_run("morning", "09:00")
        self.broken = {"decider": "hangs"}
        self.go_run("afternoon", "13:00")
        self.assertEqual(self.agents().count("decider"), 1)  # never twice
        self.assertEqual(list(self.held()), ["ORCL", "MU"])
        self.assertEqual(strategy.load("decisions", self.at)[-1]["instead"], "the decider gave no answer")
        self.assertTrue(any(f.startswith("decider") for f in self.got["failed"]))

    def test_agents_that_fail_or_save_nothing_never_stop_the_protection(self):
        self.decide("ORCL")
        self.buy("ORCL")
        day = sessions.after(DAY, 20)
        self.go(day)
        for how in ("hangs", "crashes", "saves nothing"):
            self.broken = {a: how for a in ("finder", "reader", "reviewer", *strategy.AGENTS)}
            if how == "hangs":
                self.go_run("afternoon", "13:00", day)
                self.assertEqual(self.held(), {})  # its 20 days were up
                self.assertTrue(any("sold ORCL" in s and "held 20 sessions" in s for s in self.got["said"]))
            else:
                self.go_run("morning", "09:00", day)
            self.assertTrue(any(f.startswith("finder") for f in self.got["failed"]), how)
        self.assertIn("nothing was saved", self.got["failed"][0])

    def test_a_stock_that_got_no_form_is_asked_for_once_more(self):
        real, self.lazy = self.read, True

        def read(sym, **kw):
            if sym == "MU" and self.lazy:
                self.lazy = False
                return None
            return real(sym, **kw)
        self.read = read
        self.go_run("morning", "09:00")
        self.assertEqual([p.splitlines()[1:] for a, p, _ in self.asked if a == "reader"], [["- ORCL", "- MU"], ["- MU"]])

    def test_without_quotes_nothing_is_bought_and_the_next_pick_gets_its_turn(self):
        self.go_run("morning", "09:00")
        self.quoted = lambda s: QUOTE if s == "MU" else None
        self.go_run("afternoon", "13:00")
        self.assertEqual(list(self.held()), ["MU"])
        self.assertEqual(sum(a is None and "ORCL" in p for a, p, _ in self.asked), 2)

    def test_the_review_sells_swaps_and_gives_a_price_when_trading_ended(self):
        self.decide("ORCL")
        self.buy("ORCL")
        self.go(DAY, "15:21")
        self.decide("MU")
        day = sessions.after(DAY, 1)
        self.reviewed = {"holdings": [{"symbol": "ORCL", "verdict": "keep", "why": "x"}], "swap": {"out": "ORCL", "in": "MU", "why": "far more news"}}
        with mock.patch.object(strategy, "SLOTS", 1):
            self.go_run("afternoon", "13:00", day)
        self.assertEqual((list(self.held()), self.got["failed"]), (["MU"], []))
        bars = self.look.daily
        self.look.daily = lambda s, first: {d: b for d, b in bars(s, first).items() if s != "MU" or d <= day.isoformat()}
        self.reviewed = {"holdings": [{"symbol": "MU", "verdict": "sell", "why": "the buyout closed", "source": "https://x", "price": 131.0}]}
        self.look.price = None
        self.go_run("afternoon", "13:00", sessions.after(day, 4))
        self.assertEqual(self.held(), {})
        self.assertTrue(any("sold MU (+31.0%)" in s for s in self.got["said"]))

    def test_two_machines_writing_at_once_stop_the_run(self):
        def sync(m="", pull_only=False):
            raise ValueError("divergent state/plans.json")
        with mock.patch.object(init, "sync", sync), mock.patch.object(init, "two_writers", lambda e: True):
            self.assertIn("divergent", self.go_run("morning", "09:00")["stopped"])
        self.assertEqual(self.asked, [])
        with mock.patch.object(init, "sync", sync), mock.patch.object(init, "two_writers", lambda e: False):
            self.assertNotIn("stopped", self.go_run("morning", "09:00"))  # GitHub being down stops nothing

    def test_a_run_never_starts_twice(self):
        with run.only_one():
            with self.assertRaisesRegex(run.Stop, "still going"):
                self.go_run("morning", "09:00")
            os.utime(run.RUNNING, (time.time() - 6 * 3600,) * 2)  # left by a run that was killed
            self.go_run("morning", "09:00")

    def test_an_api_key_that_would_be_billed_stops_it(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}), self.assertRaisesRegex(run.Stop, "instead of your plan"):
            self.go_run("morning", "09:00")
        self.assertEqual(self.asked, [])

    def test_a_rehearsal_changes_nothing(self):
        for name in run.RUNS:
            self.go(DAY, "13:00")
            before = sorted((f, f.read_bytes()) for f in self.at.logs.parent.rglob("*") if f.is_file())
            run.go(name, run.Day(self.at, self.look, self.cfg, lambda: self.now, self.ask, rehearse=True))
            self.assertEqual(before, sorted((f, f.read_bytes()) for f in self.at.logs.parent.rglob("*") if f.is_file()))
        self.assertEqual((self.asked, self.synced), ([], []))
        self.assertIn(f"{run.rehearsal('afternoon').now():%H:%M}", ("13:00", "10:00"))


class Due(unittest.TestCase):
    def test_picks_the_run_whose_time_has_come(self):
        half = date(2026, 12, 24)
        for day, hhmm, done, want in (
                (DAY, "08:59", (), None), (DAY, "09:00", (), "morning"), (DAY, "10:00", ("morning",), None),
                (DAY, "13:00", ("morning",), "afternoon"), (DAY, "13:10", ("afternoon",), None), (DAY, "14:30", (), "afternoon"),
                (DAY, "16:10", ("afternoon",), "record"), (DAY, "16:10", ("record",), None),
                (half, "10:00", ("morning",), "afternoon"), (half, "13:10", ("afternoon",), "record"), (half, "16:10", ("record",), None),
                (date(2026, 12, 25), "09:00", (), None), (date(2026, 12, 12), "09:00", (), None)):
            self.assertEqual(run.due(at(day, hhmm), set(done)), want, (day, hhmm, done))


class Agent(unittest.TestCase):
    """The real call, with a stand-in for the `claude` program."""

    def call(self, body: str, minutes=1.0, agent="decider", extra=()):
        real, self.cmd, self.env = run.subprocess.Popen, None, None

        def popen(cmd, **kw):
            self.cmd, self.env = cmd, kw["env"]
            return real([sys.executable, "-c", body], **kw)
        with mock.patch.object(run.subprocess, "Popen", popen):
            return run.claude(agent, "go", minutes, "an-id", extra)

    def test_reads_the_answer_and_the_error(self):
        self.assertIsNone(self.call("print('{\"is_error\": false, \"result\": \"ok\"}')"))
        self.assertEqual(self.cmd[1:7], ["-p", "go", "--agent", "decider", "--session-id", "an-id"])
        self.assertEqual(self.env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")
        self.assertEqual(self.call("print('{\"is_error\": true, \"result\": \"Please run /login\"}')"), "Please run /login")
        self.assertIn("boom", self.call("import sys; sys.exit('boom')"))

    def test_the_weekly_review_gets_the_playbook(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CODE_DISABLE_CLAUDE_MDS", None)
            self.call("print('{}')", agent=None)
        self.assertNotIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS", self.env)
        self.assertNotIn("--agent", self.cmd)

    def test_stops_one_that_hangs(self):
        t = time.time()
        self.assertIn("stopped after", self.call("import time; time.sleep(60)", minutes=0.002))
        self.assertLess(time.time() - t, 15)

    def test_says_when_claude_isnt_there(self):
        with mock.patch.object(run.subprocess, "Popen", side_effect=FileNotFoundError("claude")):
            self.assertIn("didn't start", run.claude("decider", "go", 1, "an-id"))


if __name__ == "__main__":
    unittest.main()
