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


class Env(unittest.TestCase):
    def test_env_file_never_overrides_the_shell(self):
        p = Path(tempfile.mkdtemp()) / ".env"
        p.write_text('# keys\nFP_TEST_A="from file"\nFP_TEST_B=file\n', encoding="utf-8")
        with mock.patch.dict(os.environ, {"FP_TEST_B": "shell"}):
            news.load_env(p)
            self.assertEqual((os.environ["FP_TEST_A"], os.environ["FP_TEST_B"]), ("from file", "shell"))


if __name__ == "__main__":
    unittest.main()
