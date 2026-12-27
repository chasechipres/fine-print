import json
import os
import tempfile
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
        self.assertTrue(news.to_text(b"a" * 50, limit=10).endswith("[... cut at 10 characters]"))


class Alpaca(unittest.TestCase):
    def test_headlines(self):
        seen = []
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY_ID": "k", "ALPACA_API_SECRET_KEY": "s"}):
            hs = news.headlines("orcl", 24, now=NOW, get=fake_get(seen))
        self.assertEqual(hs[0]["headline"], "Oracle raises outlook")
        self.assertIn("symbols=ORCL", seen[0][0])
        self.assertIn("start=2026-12-01T14%3A00%3A00Z", seen[0][0])
        self.assertEqual(seen[0][1]["APCA-API-KEY-ID"], "k")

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
