"""The day run by code, with stand-ins for the agents: each saves its answer through the real functions, as `fp` would."""

import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from fineprint import guardrails, init, lock, paper, record, run, sessions, strategy
from tests.test_strategy import DAY, Case, at

QUOTE = (99.9, 100.0)


class Desk(Case):
    """A day at the desk: the clock moves only when an agent works or the run waits."""

    def setUp(self):
        super().setUp()
        tmp = Path(tempfile.mkdtemp())
        self.synced, self.asked, self.titles, self.minutes, self.transcripts = [], [], [], 10, tmp
        self.news = {"The morning run": ["ORCL", "MU"], "The wider search": [], "The afternoon run": []}
        self.chance = {"ORCL": 0.6, "MU": 0.55}
        self.models = {"decider": "claude-fable-5-2", "second-opinion": "claude-opus-5-6"}
        self.broken: dict[str, str] = {}  # agent -> how it fails
        self.quoted = lambda s: QUOTE
        for target, name, value in (
                (paper, "QUOTES", tmp / "quotes.json"), (run, "RUNNING", tmp / "run.lock"), (guardrails, "load", lambda: self.cfg),
                (init, "sync", lambda m="", pull_only=False: self.synced.append(m)), (lock, "acquire", dict), (lock, "release", dict),
                (record, "write_readme", lambda b: None), (record, "load", list),
                (run, "transcript", lambda session: f if (f := tmp / f"{session}.jsonl").exists() else None),
                (strategy, "ran_on", lambda agent, models, now, real=strategy.ran_on: real(agent, models, self.now, self.at))):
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

    def ask(self, agent, prompt, minutes, session, extra=(), title=""):
        self.titles.append(title)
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
            row = {"type": "assistant", "message": {"model": self.models[agent]}}  # what `claude -p` leaves behind, for hook.ran
            (self.transcripts / f"{session}.jsonl").write_text(json.dumps(row) + "\n")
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
    def test_deciding_twice_with_the_model_rows_of_the_first_time_in_the_log(self):
        self.chance = {"ORCL": 0.44, "MU": 0.4, "AMD": 0.6}
        self.go_run("morning", "09:00")
        searches = iter([[], ["AMD"]])  # the second one is the extra round after the first decision
        self.news["The wider search"] = lambda: next(searches)
        self.go_run("afternoon", "13:00")
        self.assertEqual(self.got["failed"], [])
        self.assertEqual([self.agents().count(a) for a in strategy.AGENTS], [2, 2])
        rows = strategy.load("answers", self.at)
        self.assertEqual([r["models"] for r in rows if "models" in r and r["agent"] == "decider"], [["claude-fable-5-2"]] * 2)
        self.assertTrue(all("date" not in r for r in rows if "read" not in r))  # as the server's log has them
        self.assertEqual(list(self.held()), ["AMD"])
        self.assertNotIn("instead", strategy.load("decisions", self.at)[-1])

    def test_an_agent_that_only_leaves_a_model_row_has_not_answered(self):
        self.go_run("morning", "09:00")
        with mock.patch.object(strategy, "decide_all", lambda *a: None):
            self.go_run("afternoon", "13:00")
        for agent in strategy.AGENTS:
            self.assertTrue(any(f.startswith(agent) and "nothing was saved" in f for f in self.got["failed"]), agent)

    def test_the_log_says_what_an_agent_that_saved_nothing_ended_with(self):
        self.go_run("morning", "09:00")
        real = self.ask

        def gives_up(agent, prompt, minutes, session, *a, **kw):
            if agent != "second-opinion":
                return real(agent, prompt, minutes, session, *a, **kw)
            rows = [{"type": "assistant", "message": {"model": "claude-opus-5-6", "content": [{"type": "text", "text": t}]}}
                    for t in ("I'll look.", "That was refused,\nso I stopped.")]
            rows.append({"type": "assistant", "message": {"model": "claude-opus-5-6", "content": [{"type": "tool_use", "name": "Bash"}]}})
            (self.transcripts / f"{session}.jsonl").write_text("\n".join(map(json.dumps, rows)) + "\n")
        self.ask = gives_up
        self.go_run("afternoon", "13:00")
        self.assertEqual(self.got["failed"], ["second-opinion: Decide every read that's waiting: ValueError: nothing was saved. "
                                              "It ended with: That was refused, so I stopped."])
        self.assertEqual(list(self.held()), ["ORCL", "MU"])  # the decider's answer still counts

    def test_a_mistake_in_the_run_itself_ends_only_that_part(self):
        self.go_run("morning", "09:00")
        real = run.Day.decide

        def broken(day, *a, **kw):
            real(day, *a, **kw)
            raise KeyError("date")
        with mock.patch.object(run.Day, "decide", broken), mock.patch.object(run.Day, "second_look", side_effect=TypeError("x")):
            self.go_run("afternoon", "13:00")
        self.assertEqual(list(self.held()), ["ORCL", "MU"])
        self.assertTrue(any(f.startswith("the decision: KeyError") for f in self.got["failed"]))
        with mock.patch.object(run.Day, "record", side_effect=KeyError("x")):
            self.assertEqual(self.go_run("record", "16:10")["failed"], ["the record run: KeyError: 'x'"])
        self.assertEqual([r["run"] for r in strategy.load("runs", self.at)], ["morning", "afternoon", "record"])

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

    def test_a_slow_morning_is_over_before_the_afternoon_run_starts(self):
        self.broken = {"finder": "hangs"}
        self.go_run("morning", "12:20")  # a server that was down
        self.assertEqual(f"{self.now:%H:%M}", "12:45")
        self.assertTrue(any("no time left" in f or "stopped after" in f for f in self.got["failed"]))
        self.assertEqual(self.got["run"], "morning")

    def test_every_session_gets_a_name_of_its_own(self):
        with mock.patch.object(run, "STOCKS_EACH", 1):  # two readers side by side
            self.go_run("morning", "09:00")
        self.assertEqual(sorted(self.titles), ["fine-print morning finder", "fine-print morning finder 2",  # the second is the wider search
                                               "fine-print morning reader", "fine-print morning reader 2"])
        self.titles.clear()
        self.go_run("afternoon", "13:00")
        self.assertLessEqual({"fine-print afternoon decider", "fine-print afternoon second-opinion", "fine-print afternoon quotes"}, set(self.titles))
        self.assertEqual(len(self.titles), len(set(self.titles)))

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

    def test_a_pick_code_leaves_out_is_named_and_the_next_one_is_bought(self):
        self.go_run("morning", "09:00")
        never = lambda d, held, at, real=strategy._never: ["too thin"] if d["symbol"] == "ORCL" else real(d, held, at)
        with mock.patch.object(strategy, "_never", never):
            self.go_run("afternoon", "13:00")
        self.assertEqual(list(self.held()), ["MU"])
        self.assertEqual(self.got["said"].count("dropped ORCL: too thin"), 1)
        self.assertEqual([(r["symbol"], r["why"]) for r in strategy.load("refused", self.at)], [("ORCL", ["too thin"])])
        self.assertEqual(self.got["failed"], [])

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


if __name__ == "__main__":
    unittest.main()
