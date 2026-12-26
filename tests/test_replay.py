"""Tests for the replay of steady and bounce on past prices (replay.py) and its download (replaydata.py)."""

import gzip
import io
import json
import random
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import date, datetime
from pathlib import Path
from unittest import mock

from fineprint import books, replay, replaydata

from tests.test_books import weekdays

DAYS = weekdays(date(2016, 1, 4), 2000)  # to September 2023
DAYS_AT = {d: i for i, d in enumerate(DAYS)}
KEYS = {"ALPACA_API_KEY_ID": "k", "ALPACA_API_SECRET_KEY": "s", "FP_SEC_USER_AGENT": "test someone@example.com"}


def walk(days, seed, drift=0.0003, vol=0.01, start=100.0):
    rng, px, out = random.Random(seed), start, {}
    for d in days:
        out[d] = px
        px *= 1 + rng.gauss(drift, vol)
    return out


def drop(sym, day, after, news_=(), listed=True, known=True, filed=False, n=40, move=-12.0):
    """A checked drop whose stock moves `after` % a day from then on, for n sessions."""
    i = DAYS_AT[day]
    return {"id": f"{day}/{sym}", "symbol": sym, "date": day, "prev": DAYS[i - 1], "move_pct": move, "close": 20.0,
            "volume": 1e6, "closes": {d: 20.0 * (1 + after / 100) ** k for k, d in enumerate(DAYS[i:i + n])},
            "listed": listed, "name": sym, "headlines": list(news_), "known": known, "filed": filed}


class Steady(unittest.TestCase):
    def test_it_is_the_live_book(self):
        """Day by day, the replay gives what books.steady_day gives on the whole price history."""
        spy = walk(DAYS[:200], 1)
        rows = replay.steady_rows(spy, DAYS[0], DAYS[199])
        prev = None
        for a, b in zip(DAYS[books.VOL_DAYS:], DAYS[books.VOL_DAYS + 1:200]):
            prev = books.steady_day(prev, b, spy[b] / spy[a] - 1, {d: c for d, c in spy.items() if d <= b})
        self.assertEqual(rows[-1]["equity"], prev["equity"])
        self.assertEqual(rows[0]["date"], DAYS[books.VOL_DAYS + 1])

    def test_tomorrow_changes_nothing_today(self):
        spy = walk(DAYS[:200], 1)
        crash = {d: (c * 0.5 if d > DAYS[150] else c) for d, c in spy.items()}
        a, b = (replay.steady_rows(p, DAYS[0], DAYS[150]) for p in (spy, crash))
        self.assertEqual(a, b)

    def test_verdicts(self):
        s = {"alpha_t": 3.0, "alpha_year_pct": 2.0, "max_drawdown_pct": -20.0, "spy_at_that_weight": {"max_drawdown_pct": -30.0}}
        self.assertEqual(replay.steady_verdict(s, 2.23), "pass")
        self.assertEqual(replay.steady_verdict({**s, "alpha_t": 1.0}, 2.23), "not shown")
        self.assertEqual(replay.steady_verdict({**s, "max_drawdown_pct": -40.0}, 2.23), "not shown")
        self.assertEqual(replay.steady_verdict({**s, "alpha_year_pct": -0.0, "alpha_t": -0.1}, 2.23), "fail")


class NewsCheck(unittest.TestCase):
    def label(self, spy=0.0, filings=True, **kw):
        return replay.explained(drop("X", DAYS[50], 0, **kw), spy, filings)

    def test_what_explains_a_drop(self):
        self.assertEqual(self.label(), "none")
        self.assertEqual(self.label(news_=[["t", 1, "Acme cuts its outlook"]]), "found")
        self.assertEqual(self.label(news_=[["t", 40, "Stocks that fell on Tuesday"]]), "none")
        self.assertEqual(self.label(news_=[["t", 1, "Acme shares halted, circuit breaker"]]), "none")
        self.assertEqual(self.label(filed=True), "found")
        self.assertEqual(self.label(filed=True, filings=False), "none")
        self.assertEqual(self.label(spy=-3.0), "found")
        self.assertEqual(self.label(known=False), "unchecked")
        self.assertEqual(self.label(known=False, filed=True), "found")


class Bounce(unittest.TestCase):
    SPY = {d: 100.0 for d in DAYS}

    def test_a_trade_is_what_the_live_book_does_with_it(self):
        e = {**drop("X", DAYS[50], 1.0), "news": "none"}
        (t,) = replay.trades([e], {"SPY": self.SPY, "X": e["closes"]})
        self.assertEqual((t["entry"], t["days"]), (DAYS[51], books.HOLD))  # in at the close after, never the drop's own
        side = 1 - books.COST_PCT / 100
        self.assertAlmostEqual(t["pct"], (1.01 ** books.HOLD * side * side - 1) * 100, places=2)

    def test_the_book_matches_books_run(self):
        """Through the same drops, the replay's book and `fp books run` log the same equity."""
        events = [{**drop(f"S{i}", DAYS[60 + i], 0.4), "news": "none" if i % 2 else "found"} for i in range(6)]
        closes = replay.closes_of(events, self.SPY)
        got = replay.bounce_books(events, closes, DAYS[61], DAYS[95])
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "drops.jsonl").write_text("\n".join(
                json.dumps(r) for rs in replay._rows(replay.by_day(events)).values() for r in rs))
            for day in DAYS[61:96]:
                books.run(datetime.fromisoformat(f"{day}T17:00"), daily=lambda s, first: closes[s], minutes=lambda s, d: [],
                          log=tmp / "log.jsonl", drops=tmp / "drops.jsonl", gamma=tmp / "gamma.jsonl", root=tmp / "reads")
            live = [r for r in books.load(tmp / "log.jsonl") if r["book"] == "bounce"]
        self.assertEqual([r["equity"] for r in got["bounce"]], [r["equity"] for r in live])
        self.assertEqual(sum(len(r["opened"]) for r in got["bounce_control"]), 3)

    def test_a_stock_that_dies_counts_and_the_stress_takes_more(self):
        e = {**drop("X", DAYS[50], -5.0, n=6, listed=False), "news": "none"}  # five sessions, then nothing
        (t,) = replay.trades([e], {"SPY": self.SPY, "X": e["closes"]})
        self.assertEqual(t["stale_since"], DAYS[55])
        self.assertLess(t["pct"], -18)
        self.assertAlmostEqual(replay.stressed([t]), t["pct"] - (100 + t["pct"]) * 0.55, places=1)

    def test_no_price_at_the_next_close_is_no_trade(self):
        e = {**drop("X", DAYS[50], 0, n=1), "news": "none"}
        self.assertEqual(replay.trades([e], {"SPY": self.SPY, "X": e["closes"]}), [])

    def events(self, edge, gone=2):
        rng, out = random.Random(3), []
        for k, day in enumerate(DAYS[60:1780]):
            picked = k % 2
            out.append(drop(f"A{k}", day, rng.gauss(0.05 + edge * picked, 0.3), listed=k % 5 >= gone,
                            news_=() if picked else [["t", 1, "Acme cuts its outlook"]]))
        return out

    def test_an_edge_passes_no_edge_does_not_and_missing_failures_cannot_be_judged(self):
        spy = walk(DAYS, 5, drift=0.0)
        good = replay.bounce(self.events(0.3), spy, runs=200)
        self.assertEqual(good["verdict"], "pass")
        self.assertEqual(set(good["parts"]), {"2016-2018", "2019-2020", "2021-2022"})
        self.assertEqual(replay.bounce(self.events(-0.3), spy, runs=200)["verdict"], "fail")
        self.assertIn("failures are missing", replay.bounce(self.events(0.3, gone=0), spy, runs=200)["verdict"])
        self.assertIn("can't say", replay.bounce(self.events(0.3)[:100], spy, runs=200)["verdict"])

    def test_the_judged_result_never_reads_the_years_kept_aside(self):
        spy, events = walk(DAYS, 5, drift=0.0), self.events(0.3)
        base = replay.bounce(events, spy, runs=50)
        late = [e for d in DAYS[1830:1900] for e in [drop("ZZ" + d[5:7] + d[8:], d, -9.0)]]
        spy2 = {d: (c * 0.3 if d >= replay.BOUNCE["final"][0] else c) for d, c in spy.items()}
        self.assertEqual(replay.bounce(events + late, spy2, runs=50), base)


class TheFinalCheck(unittest.TestCase):
    def test_it_opens_once_and_not_after_a_fail(self):
        prices = walk(weekdays(date(1993, 1, 29), 8800), 2)
        with tempfile.TemporaryDirectory() as tmp:
            go = lambda final: replay.run("steady", final, Path(tmp), daily=lambda s, first: prices)
            with self.assertRaisesRegex(ValueError, "run `fp replay steady`"):
                go(True)
            with mock.patch.object(replay, "steady_verdict", return_value="fail"):
                go(False)
            with self.assertRaisesRegex(ValueError, "isn't a fail"):
                go(True)
            with mock.patch.object(replay, "steady_verdict", return_value="not shown"):
                go(False)
            first = go(True)
            self.assertIn(first["verdict"], ("held", "didn't hold"))
            self.assertIn("already opened", go(True)["note"])
            with mock.patch.object(books, "TARGET_VOL_PCT", 12.0), self.assertRaises(ValueError):
                go(True)  # other rules: a new test, not judged yet


class Drops(unittest.TestCase):
    def bars(self, closes, volume=1e6):
        return [{"t": f"{d}T05:00:00Z", "c": c, "h": c, "v": volume} for d, c in zip(DAYS, closes)]

    def test_a_split_is_not_a_drop_and_the_filters_hold(self):
        flat = [20.0] * 60
        fell = flat[:40] + [17.0] * 20
        (e,) = replaydata.drops("X", self.bars(fell), self.bars(fell))
        self.assertEqual((e["date"], e["prev"], e["move_pct"]), (DAYS[40], DAYS[39], -15.0))
        self.assertEqual(min(e["closes"]), DAYS[40])
        split = flat[:40] + [10.0] * 20
        self.assertEqual(replaydata.drops("X", self.bars(split), self.bars([10.0] * 60)), [])
        self.assertEqual(replaydata.drops("X", self.bars(fell, 4e5), self.bars(fell)), [])  # too few shares
        penny = [c / 3 for c in fell]  # above $5 before a later reverse split is counted, below it on the day
        self.assertEqual(replaydata.drops("X", [{**b, "c": p * 0.8} for b, p in zip(self.bars(penny), penny)],
                                          self.bars(fell)), [])

    def test_one_row_for_a_renamed_stock_and_eight_a_day(self):
        a = {"date": DAYS[1], "close": 9.0, "volume": 5, "move_pct": -11.0, "symbol": "NEW"}
        self.assertEqual([e["symbol"] for e in replaydata.dedupe([a, {**a, "symbol": "OLD"}])], ["NEW"])
        many = [{**a, "symbol": f"S{i}", "close": i, "move_pct": -11.0 - i} for i in range(12)]
        got = replaydata.biggest(replaydata.dedupe(many))
        self.assertEqual(len(got), replaydata.PER_DAY)
        self.assertEqual(got[0]["symbol"], "S11")

    def test_universe(self):
        a = lambda s, n, status="active", ex="NYSE": {"symbol": s, "name": n, "status": status, "exchange": ex}
        got = replaydata.universe([a("ACME", "Acme Inc. Common Stock"), a("FNDX", "Some ETF Trust"), a("DEADQ", "Dead Co", "inactive", "OTC"),
                                   a("ACMEW", "Acme Warrants"), a("PINK", "Pink Co", ex="OTC"), a("X123", "?"),
                                   a("ACME", "An older Acme", "inactive")], [{"symbol": "GONE", "assetType": "Stock"}])
        self.assertEqual({s: t["listed"] for s, t in got.items()}, {"ACME": True, "DEADQ": False, "DEAD": False, "GONE": False})
        self.assertEqual(got["ACME"]["name"], "Acme Inc. Common Stock")

    def test_company_names_meet(self):
        key = replaydata.company_key
        for ours, edgar in (("Acme Holdings, Inc. Class A Common Stock", "ACME HOLDINGS, INC."),
                            ("A.B. Widget Corporation Common Stock", "AB WIDGET CORP /DE/"),
                            ("The Foo & Bar Company", "FOO & BAR CO")):
            self.assertEqual(key(ours), key(edgar))
        self.assertEqual(key(""), "")

    def test_a_mondays_window_goes_back_to_fridays_close(self):
        lo, hi = replaydata.news_window({"date": "2020-06-08", "prev": "2020-06-05"})
        self.assertEqual((lo.isoformat()[:16], hi.isoformat()[:16]), ("2020-06-05T16:00", "2020-06-08T16:20"))
        lo, _ = replaydata.news_window({"date": "2020-06-10", "prev": "2020-06-09"})
        self.assertEqual(lo.isoformat()[:16], "2020-06-08T16:20")


class FakeWeb:
    """Alpaca and EDGAR, small: ACME falls on DAYS[100] with a headline, GONE on DAYS[110] with an 8-K and then dies."""

    def __init__(self):
        self.urls = []
        flat = lambda n, at: {d: (20.0 if i < at else 17.0) for i, d in enumerate(DAYS[:n])}
        self.px = {"ACME": flat(200, 100), "GONE": flat(118, 110), "QUIET": flat(200, 120)}

    def __call__(self, url, headers):
        self.urls.append(url)
        u = urllib.parse.urlparse(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        if u.path == "/v2/assets":
            names = {"active": ("ACME", "QUIET"), "inactive": ("GONE",)}[q["status"]]
            return json.dumps([{"symbol": s, "name": f"{s.title()} Inc. Common Stock", "status": q["status"],
                                "exchange": "NYSE"} for s in names]).encode()
        if u.path == "/v2/stocks/bars":
            return self.bars(q)
        if u.path.endswith("/news"):
            items = [{"created_at": f"{DAYS[100]}T14:00:00Z", "symbols": ["ACME"], "headline": "Acme cuts its outlook"},
                     {"created_at": f"{DAYS[90]}T14:00:00Z", "symbols": ["QUIET"], "headline": "Quiet opens a plant"}]
            got = [n for n in items if set(n["symbols"]) & set(q["symbols"].split(","))
                   and q["start"][:10] <= n["created_at"][:10] <= q["end"][:10]]
            return json.dumps({"news": got, "next_page_token": None}).encode()
        if u.path.endswith("company_tickers.json"):
            return json.dumps({"0": {"ticker": "ACME", "cik_str": 1}, "1": {"ticker": "QUIET", "cik_str": 3}}).encode()
        if u.path.endswith("master.gz"):
            return gzip.compress(f"Header\nCIK|Company Name|Form Type|Date Filed|Filename\n2|GONE INC|8-K|{DAYS[110]}|x\n"
                                 f"3|QUIET INC|4|{DAYS[120]}|x\n".encode())
        raise AssertionError(url)

    def bars(self, q):
        """Two pages, so paging is tested; monthly bars are one bar a month."""
        out = {}
        for s in q["symbols"].split(","):
            rows = [(d, c) for d, c in self.px.get(s, {}).items() if q["start"] <= d <= q["end"]]
            if q["timeframe"] == "1Month":
                rows = [r for i, r in enumerate(rows) if not i or r[0][:7] != rows[i - 1][0][:7]]
            v = 2e7 if q["timeframe"] == "1Month" else 1e6
            out[s] = [{"t": f"{d}T05:00:00Z", "h": c, "c": c, "v": v} for d, c in rows]
        half = {s: (b[len(b) // 2:] if q.get("page_token") else b[:len(b) // 2]) for s, b in out.items()}
        return json.dumps({"bars": half, "next_page_token": None if q.get("page_token") else "more"}).encode()


@mock.patch.dict("os.environ", KEYS)
class Download(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        quiet = mock.patch.object(replaydata, "_say")
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_from_the_ticker_list_to_labelled_drops_and_a_second_run_asks_for_nothing_dated(self):
        web, spy = FakeWeb(), {d: 100.0 for d in DAYS}
        got = replaydata.download(self.data, get=web, daily=lambda s, first: spy)
        self.assertEqual((got["drops_checked"], got["gone_tickers"]), (3, 1))
        rows = {e["symbol"]: e for e in json.loads((self.data / "checked.json").read_text())}
        self.assertEqual({s: replay.explained(e, 0.0) for s, e in rows.items()},
                         {"ACME": "found", "GONE": "found", "QUIET": "none"})  # an insider sale (4) explains nothing
        self.assertEqual((rows["GONE"]["listed"], rows["GONE"]["filed"]), (False, True))
        asof = {q["symbols"]: q.get("asof") for q in (dict(urllib.parse.parse_qsl(u.split("?")[1])) for u in web.urls
                                                      if "/bars" in u)}
        self.assertEqual(asof, {"ACME,QUIET": None, "GONE": "-"})
        web.urls.clear()
        replaydata.download(self.data, get=web, daily=None)
        self.assertEqual([u for u in web.urls if "company_tickers" not in u], [])

    def test_one_bad_ticker_does_not_sink_its_batch(self):
        web = FakeWeb()

        def get(url, headers):
            if "BAD" in url:
                raise urllib.error.HTTPError(url, 400, "", {}, io.BytesIO(b'{"message": "invalid symbol: BAD"}'))
            return web(url, headers)

        got = replaydata._bars(get, ["ACME", "BAD", "GONE", "QUIET"], "1Day", DAYS[0], DAYS[50], "raw", True)
        self.assertEqual({s: len(b) for s, b in got.items()}, {"ACME": 51, "GONE": 51, "QUIET": 51})

    def test_it_needs_the_keys_first(self):
        with mock.patch.dict("os.environ", {"FP_SEC_USER_AGENT": ""}), self.assertRaises(ValueError):
            replaydata.download(self.data, get=FakeWeb(), daily=lambda s, first: {})

    def test_it_stays_out_of_the_bots_hours(self):
        with mock.patch.object(replaydata, "datetime") as dt:
            dt.now.return_value = datetime(2026, 12, 28, 9, 0, tzinfo=replaydata.ET)
            with self.assertRaises(replaydata.Quiet):
                replaydata.fetch("https://example.com", {})


if __name__ == "__main__":
    unittest.main()
