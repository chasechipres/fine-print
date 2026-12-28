import gzip
import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from fineprint import news

NOW = datetime(2026, 12, 2, 14, 0, tzinfo=timezone.utc)
TICKERS = {"0": {"cik_str": 320193, "ticker": "ORCL", "title": "Oracle"}}
SUBMISSIONS = {"filings": {"recent": {
    "form": ["8-K", "4", "10-Q", "8-K"],
    "acceptanceDateTime": ["2026-12-02T12:05:00.000Z", "2026-12-01T22:00:00.000Z", "2026-11-20T21:00:00.000Z",
                           "2026-11-01T21:00:00.000Z"],
    "accessionNumber": ["0000320193-26-000101", "0000320193-26-000100", "0000320193-26-000090", "0000320193-26-000080"],
    "primaryDocument": ["orcl-8k.htm", "form4.xml", "orcl-10q.htm", "old.htm"],
    "items": ["2.02,9.01", "", "", "8.01"],
    "primaryDocDescription": ["8-K", "FORM 4", "10-Q", "8-K"],
}}}


def fake_get(seen):
    def get(url, headers, timeout=20):
        seen.append((url, headers))
        if url == news.TICKERS_URL:
            return json.dumps(TICKERS).encode()
        if url.startswith("https://data.sec.gov/submissions/"):
            return json.dumps(SUBMISSIONS).encode()
        if url.startswith(news.ALPACA_NEWS_URL):
            return json.dumps({"news": [{"created_at": "2026-12-02T12:01:00Z", "headline": "Oracle raises outlook",
                                         "summary": "", "source": "benzinga", "symbols": ["ORCL"],
                                         "url": "https://example.com/a"}]}).encode()
        return b"<html><style>x{}</style><p>Raises FY guidance&nbsp;to $1.2B</p></html>"
    return get


class Edgar(unittest.TestCase):
    def setUp(self):
        mock.patch.dict(os.environ, {"FP_SEC_USER_AGENT": "fine-print test@example.com"}).start()
        self.addCleanup(mock.patch.stopall)

    def test_recent_event_filings_newest_first(self):
        seen = []
        fs = news.filings("orcl", hours=36, now=NOW, get=fake_get(seen))
        self.assertEqual([f["form"] for f in fs], ["8-K", "4"])
        self.assertEqual(fs[0]["url"], "https://www.sec.gov/Archives/edgar/data/320193/000032019326000101/orcl-8k.htm")
        self.assertEqual(fs[0]["items"], "2.02,9.01")
        self.assertTrue(all(h["User-Agent"] == "fine-print test@example.com" for _, h in seen))
        self.assertIn("CIK0000320193.json", seen[1][0])

    def test_refuses_without_a_contact(self):
        with mock.patch.dict(os.environ, {"FP_SEC_USER_AGENT": "fine-print"}), self.assertRaisesRegex(ValueError, "contact"):
            news.filings("ORCL", get=fake_get([]))

    def test_ticker_list_fetched_once_and_share_classes_match(self):
        seen = []
        get = fake_get(seen)
        TICKERS["1"] = {"cik_str": 1067983, "ticker": "BRK-B", "title": "Berkshire"}
        self.addCleanup(TICKERS.pop, "1")
        self.assertEqual((news.cik("orcl", get), news.cik("BRK.B", get)), (320193, 1067983))
        self.assertEqual(sum(1 for url, _ in seen if url == news.TICKERS_URL), 1)

    def test_unknown_ticker(self):
        with self.assertRaisesRegex(ValueError, "no CIK"):
            news.cik("ZZZZ", get=fake_get([]))

    def test_document_as_text(self):
        text = news.document("https://www.sec.gov/x.htm", get=fake_get([]))
        self.assertEqual(text, "Raises FY guidance to $1.2B")

    def test_a_long_document_comes_in_pages_and_nothing_is_lost(self):
        text = "".join(chr(97 + i % 26) for i in range(50))
        self.assertTrue(news.page(text, 0, 20).endswith("\n[30 more characters: add --from 20]"))
        self.assertEqual("".join(news.page(text, i, 20).split("\n[")[0] for i in (0, 20, 40)), text)
        self.assertEqual(news.page(text, 40, 20), text[40:])

    INDEX = b"""<table class="tableFile" summary="Document Format Files"><tr><th>Seq</th><th>Description</th><th>Document</th>
        <th>Type</th><th>Size</th></tr><tr><td scope="row">1</td><td scope="row">8-K</td><td scope="row"><a
        href="/ix?doc=/Archives/edgar/data/1/2/a8k.htm">a8k.htm</a> &nbsp;<span>iXBRL</span></td><td scope="row">8-K</td><td>9</td></tr>
        <tr class="evenRow"><td>2</td><td>PRESS RELEASE</td><td><a href="/Archives/edgar/data/1/2/ex991.htm">ex991.htm</a></td>
        <td>EX-99.1</td><td>9</td></tr><tr><td>6</td><td>LOGO</td><td><a href="/Archives/edgar/data/1/2/g.jpg">g.jpg</a></td>
        <td>GRAPHIC</td><td>9</td></tr><tr><td>&nbsp;</td><td>Complete submission text file</td><td><a
        href="/Archives/edgar/data/1/2/2.txt">2.txt</a></td><td>&nbsp;</td><td>9</td></tr></table>"""

    def test_an_8k_comes_with_the_press_release_inside_it(self):
        seen, plain = [], fake_get([])
        get = lambda url, headers, timeout=20: (seen.append(url), self.INDEX if "-index.htm" in url else plain(url, headers))[1]
        release = "https://www.sec.gov/Archives/edgar/data/1/2/ex991.htm"
        fs = news.filings("ORCL", 36, NOW, get)
        self.assertEqual((fs[0]["press_release"], "press_release" in fs[1]), ([release], False))
        index = "https://www.sec.gov/Archives/edgar/data/320193/000032019326000101/0000320193-26-000101-index.htm"
        self.assertEqual([u for u in seen if "-index" in u], [index])
        self.assertTrue(news.document(index, get).endswith(  # what the market feed links to
            f"In this filing:\n8-K: https://www.sec.gov/Archives/edgar/data/1/2/a8k.htm\nEX-99.1: {release}"))
        news.filings("ORCL", 180 * 24, NOW, get)  # a long look back doesn't open them all
        self.assertEqual(len([u for u in seen if "-index" in u]), 2)

        def down(url, headers, timeout=20):
            if "-index" in url:
                raise ConnectionError("down")
            return plain(url, headers)
        self.assertIn("ConnectionError", news.filings("ORCL", 36, NOW, down)[0]["press_release_error"])


class Quotes(unittest.TestCase):
    PAGES = {"https://a.com/1": b"<p>The Company now expects revenue of&nbsp;$1.2\n billion,</p> <p>up from \xe2\x80\x9c$1.1 billion\xe2\x80\x9d</p>",
             "https://a.com/2": b"<p>An order worth $40 million</p>"}

    def check(self, quotes, sources=("https://a.com/1", "https://a.com/2")):
        keep = Path(tempfile.mkdtemp())
        self.kept = lambda: sorted(gzip.decompress(f.read_bytes()).decode() for f in keep.iterdir())
        return news.check({"quotes": quotes, "sources": list(sources)}, lambda url, h, timeout=20: self.PAGES[url], keep)

    def test_a_site_that_never_answers_does_not_hold_up_the_read(self):
        def get(url, headers, timeout=20):
            if "slow" in url:
                time.sleep(5)
            return b"revenue rose"
        with mock.patch.object(news, "CHECK_SECONDS", 0.2):
            start = time.monotonic()
            got = news.check({"quotes": ["revenue rose", "margin fell"], "sources": ["https://slow.com/", "https://a.com/"]}, get,
                             Path(tempfile.mkdtemp()))
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual([u["quote"] for u in got["unconfirmed"]], ["margin fell"])
        self.assertIn("https://slow.com/ (TimeoutError)", got["unconfirmed"][0]["why"])

    def test_finds_a_quote_whatever_its_spacing_and_marks(self):
        got = self.check(["the company now expects revenue of $1.2 billion", 'up from "$1.1 billion"', "expects revenue ... up from",
                          "An order worth $40 million"])
        self.assertEqual(got["unconfirmed"], [])
        self.assertEqual(len(got["kept"]), 2)
        self.assertIn("An order worth $40 million", self.kept())

    def test_names_what_it_cant_find_and_never_refuses(self):
        self.assertEqual(self.check(["revenue of $12 billion"])["unconfirmed"],
                         [{"quote": "revenue of $12 billion", "why": "not in its sources"}])
        got = self.check(["An order worth $40 million", "x y"], ["https://a.com/2", "https://blocked.com/", "0000320193-26-000101"])
        self.assertEqual([u["quote"] for u in got["unconfirmed"]], ["x y"])
        self.assertIn("couldn't open https://blocked.com/ (KeyError), 0000320193-26-000101 (ValueError), and not in the others", got["unconfirmed"][0]["why"])
        self.assertEqual(self.kept(), ["An order worth $40 million"])


class Alpaca(unittest.TestCase):
    def test_headlines(self):
        seen = []
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY_ID": "k", "ALPACA_API_SECRET_KEY": "s"}):
            hs = news.headlines("orcl", 24, now=NOW, get=fake_get(seen))
        self.assertEqual(hs[0]["headline"], "Oracle raises outlook")
        self.assertIn("symbols=ORCL", seen[0][0])
        self.assertIn("start=2026-12-01T14%3A00%3A00Z", seen[0][0])
        self.assertEqual(seen[0][1]["APCA-API-KEY-ID"], "k")

    def test_a_slow_price_source_does_not_hold_up_the_feed(self):
        calls = []
        def get(url, headers, timeout=20):
            calls.append(url)
            return json.dumps({"AAPL": {"latestTrade": {"p": 200}}}).encode()
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY_ID": "k", "ALPACA_API_SECRET_KEY": "s"}), \
                mock.patch.object(news.time, "monotonic", side_effect=[0, 5, 21]):
            self.assertEqual(news.prices([f"A{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(300)], get), {"AAPL": 200.0})
        self.assertEqual(len(calls), 1)

    def test_prices_for_many_stocks_at_once(self):
        seen = []

        def get(url, headers, timeout=20):
            seen.append(url)
            return json.dumps({"A": {"latestTrade": {"p": 4.5}}, "B": {"latestTrade": None, "dailyBar": {"c": 20}}, "C": None}).encode()
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY_ID": "k", "ALPACA_API_SECRET_KEY": "s"}):
            self.assertEqual(news.prices(["A", "B", "C", "BRK-B"], get), {"A": 4.5, "B": 20.0})
            self.assertNotIn("BRK-B", seen[0])  # one symbol it doesn't know fails the whole call
            news.prices([f"{a}{b}" for a in "ABCDEFGHIJ" for b in "ABCDEFGHIJKLMNO"], get)
            self.assertEqual(len(seen), 3)
            many = [f"{a}{b}" for a in "ABCDEFGHIJ" for b in "ABCDEFGHIJKLMNO"]

            def odd(url, headers, timeout=20):
                if "AA%2C" in url:
                    raise ConnectionError("400")
                return get(url, headers)
            self.assertEqual(news.prices(many, odd), {"A": 4.5, "B": 20.0})
            with self.assertRaises(ConnectionError):
                news.prices(["AA", "AB"], odd)

    def test_gather_reports_what_is_missing(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            out = news.gather("ORCL", get=fake_get([]))
        self.assertIn("FP_SEC_USER_AGENT", out["filings_error"])
        self.assertIn("ALPACA_API_KEY_ID", out["news_error"])


def entry(cik, items, at):
    return (f'<entry><title>8-K - A Co ({cik:010d}) (Filer)</title><link href="https://www.sec.gov/{cik}"/>'
            f'<summary type="html">{items}</summary><updated>{at}</updated></entry>')


class Feed(unittest.TestCase):
    ATOM = ('<feed xmlns="http://www.w3.org/2005/Atom">'
            + entry(320193, "Item 2.02: Results of Operations &lt;br&gt;Item 9.01: Exhibits", "2026-12-02T07:05:00-05:00")
            + entry(320193, "Item 5.02: Departure of Directors", "2026-12-02T06:05:00-05:00")
            + entry(99, "Item 8.01: Other Events", "2026-12-02T06:00:00-05:00")
            + entry(320193, "Item 8.01: Other Events", "2026-11-30T06:00:00-05:00") + "</feed>")
    ALPACA = [{"news": [{"created_at": "2026-12-02T13:00:00Z", "headline": "Big order", "url": "u1", "symbols": ["MU"]},
                        {"created_at": "2026-12-02T12:00:00Z", "headline": "Movers", "url": "u2", "symbols": list("ABCD")}],
               "next_page_token": "p2"}, {"news": [], "next_page_token": None}]
    RSS = ("<rss><channel><item><title>Wins contract</title><link>w1</link><pubDate>Wed, 02 Dec 2026 12:30 GMT</pubDate>"
           "<description>ACME (NASDAQ: ACME) and again (Nasdaq: ACME)</description></item><item><title>Old</title><link>w2</link>"
           "<pubDate>Mon, 30 Nov 2026 12:30 GMT</pubDate><description>(NYSE: OLD)</description></item></channel></rss>")

    def get(self, broken=""):
        pages = iter(self.ALPACA)

        def get(url, headers, timeout=20):
            if broken and broken in url:
                raise ConnectionError("down")
            if url == news.TICKERS_URL:
                return json.dumps(TICKERS).encode()
            if "sec.gov" in url:
                return self.ATOM.encode()
            return json.dumps(next(pages)).encode() if "alpaca" in url else self.RSS.encode()
        return get

    def feed(self, broken=""):
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY_ID": "k", "ALPACA_API_SECRET_KEY": "s",
                                          "FP_SEC_USER_AGENT": "fine-print a@example.com"}):
            return news.feed(18, now=NOW, get=self.get(broken))

    def test_groups_every_source_by_stock(self):
        got = self.feed()
        self.assertEqual(got["sources"], {"sec": 1, "alpaca": 1, "globenewswire": 1, "prnewswire": 1, "prnewswire_health": 1})
        self.assertEqual(got["stocks"]["ORCL"], ["sec, 12-02 07:05, 8-K: Results of Operations, https://www.sec.gov/320193"])
        self.assertEqual(got["stocks"]["MU"], ["alpaca, 12-02 08:00, Big order, u1"])
        self.assertEqual(set(got["stocks"]), {"ORCL", "MU", "ACME"})  # no roundups, unknown filers or old news

    def test_one_source_down_never_stops_the_others(self):
        got = self.feed(broken="globenewswire")
        self.assertIn("failed: ConnectionError", got["sources"]["globenewswire"])
        self.assertEqual(set(got["stocks"]), {"ORCL", "MU", "ACME"})


    def test_a_source_that_doesnt_reach_back_far_enough_says_so(self):
        with mock.patch.object(news, "MAX_PAGES", 1):
            self.assertEqual(self.feed()["sources"]["alpaca"], "1, cut short: nothing from before 12-02 07:00 ET")


class Env(unittest.TestCase):
    def test_env_file_never_overrides_the_shell(self):
        p = Path(tempfile.mkdtemp()) / ".env"
        p.write_text('# keys\nFP_TEST_A="from file"\nFP_TEST_B=file\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {"FP_TEST_B": "shell"}):
            news.load_env(p)
            self.assertEqual((os.environ["FP_TEST_A"], os.environ["FP_TEST_B"]), ("from file", "shell"))


if __name__ == "__main__":
    unittest.main()
