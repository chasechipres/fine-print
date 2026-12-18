import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import fineprint
from fineprint import site

START = "2026-12-01T06:30:00-05:00"
CALL, SPREAD = "NVDA 2026-12-24 200C", "AMD 2026-12-24 150/160C"


def filled(oid, key, side, qty, px, at):
    return {"id": oid, "key": key, "side": side, "qty": qty, "type": "limit", "limit": px, "stop": None,
            "placed": at, "state": "filled", "fill_price": px, "filled": at}


def account(*orders, started=START):
    return {"active": True, "started": started, "starting_cash": 1500, "cash": 1500, "positions": {},
            "orders": list(orders), "next_id": len(orders) + 1, "value": None}


CLOSED_CALL = (filled(1, CALL, "buy", 2, 3.45, "2026-12-18T09:31:00-05:00"),
               filled(2, CALL, "sell", 2, 4.10, "2026-12-18T11:02:00-05:00"))


class Fake:
    """A stand-in for the ingest API: answers each POST with the next code in `codes` (201 once they run out)."""

    def __init__(self, *codes):
        self.codes, self.calls = list(codes), []

    def __call__(self, url, token, key, trade):
        self.calls.append((url, token, key, trade))
        code = self.codes.pop(0) if self.codes else 201
        if isinstance(code, Exception):
            raise code
        return code, '{"error":"invalid trade"}' if code == 422 else ""


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.paper = Path(self.dir.name) / "paper_account.json"
        self.sent = Path(self.dir.name) / "state" / "site_sent.json"
        env = mock.patch.dict(os.environ, {"INGEST_TOKEN": "t0ken", "FP_INGEST_URL": "https://example.test/ingest"})
        env.start()
        self.addCleanup(env.stop)
        no_env_file = mock.patch("fineprint.news.load_env")  # never read the developer's own .env
        no_env_file.start()
        self.addCleanup(no_env_file.stop)

    def tearDown(self):
        self.dir.cleanup()

    def write(self, state):
        self.paper.write_text(json.dumps(state))

    def push(self, post, **kw):
        return site.push(self.paper, self.sent, post=post, **kw)


class ClosedFills(Base):
    def test_a_closed_position_sends_both_fills_in_utc(self):
        fills, held = site.closed_fills(account(*CLOSED_CALL))
        self.assertEqual(held, 0)
        self.assertEqual([f["key"] for f in fills], ["fp-paper-2026-12-01T06:30:00-05:00-1",
                                                     "fp-paper-2026-12-01T06:30:00-05:00-2"])
        self.assertEqual(fills[0]["trade"], {"instrument": CALL, "symbol": "NVDA", "asset": "option", "side": "buy",
                                             "quantity": 2, "price": 3.45, "multiplier": 100,
                                             "filled_at": "2026-12-18T14:31:00Z", "mode": "paper"})
        self.assertEqual(fills[1]["trade"]["filled_at"], "2026-12-18T16:02:00Z")

    def test_an_open_position_is_held_back(self):
        fills, held = site.closed_fills(account(filled(1, CALL, "buy", 2, 3.45, "2026-12-18T09:31:00-05:00")))
        self.assertEqual((fills, held), ([], 1))

    def test_a_partial_exit_waits_for_the_rest(self):
        orders = [filled(1, SPREAD, "buy", 3, 1.20, "2026-12-18T09:40:00-05:00"),
                  filled(2, SPREAD, "sell", 1, 1.90, "2026-12-18T10:10:00-05:00")]
        self.assertEqual(site.closed_fills(account(*orders)), ([], 2))
        orders.append(filled(3, SPREAD, "sell", 2, 0.80, "2026-12-18T15:50:00-05:00"))
        fills, held = site.closed_fills(account(*orders))
        self.assertEqual((len(fills), held), (3, 0))
        self.assertEqual({f["trade"]["symbol"] for f in fills}, {"AMD"})
        self.assertEqual({f["trade"]["multiplier"] for f in fills}, {100})

    def test_a_reopened_contract_sends_the_closed_round_only(self):
        orders = [*CLOSED_CALL, filled(3, CALL, "buy", 1, 2.00, "2026-12-19T09:35:00-05:00")]
        fills, held = site.closed_fills(account(*orders))
        self.assertEqual(([f["key"][-1] for f in fills], held), (["1", "2"], 1))

    def test_resting_and_cancelled_orders_are_not_fills(self):
        resting = {**filled(3, CALL, "sell", 2, 9.0, START), "state": "open"}
        cancelled = {**filled(4, CALL, "buy", 1, 1.0, START), "state": "cancelled"}
        fills, held = site.closed_fills(account(*CLOSED_CALL, resting, cancelled))
        self.assertEqual((len(fills), held), (2, 0))

    def test_shares_send_a_multiplier_of_one(self):
        orders = [filled(1, "CRWV", "buy", 10, 53.05, "2026-12-18T09:31:00-05:00"),
                  filled(2, "CRWV", "sell", 10, 54.00, "2026-12-18T10:31:00-05:00")]
        fills, _ = site.closed_fills(account(*orders))
        self.assertEqual({(f["trade"]["asset"], f["trade"]["multiplier"], f["trade"]["instrument"]) for f in fills},
                         {("stock", 1, "CRWV")})

    def test_naive_times_are_this_machines_local_time(self):
        fills, _ = site.closed_fills(account(filled(1, CALL, "buy", 1, 1.0, "2026-12-18T09:31:00"),
                                             filled(2, CALL, "sell", 1, 1.1, "2026-12-18T10:31:00")))
        self.assertRegex(fills[0]["trade"]["filled_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

    def test_keys_fit_the_apis_rules(self):
        fills, _ = site.closed_fills(account(*CLOSED_CALL, started="2026-12-01T06:30:00.123+00:00"))
        for f in fills:
            self.assertRegex(f["key"], r"^[A-Za-z0-9._:-]{1,128}$")


class Push(Base):
    def test_off_without_a_token(self):
        self.write(account(*CLOSED_CALL))
        with mock.patch.dict(os.environ, {"INGEST_TOKEN": ""}):
            fake = Fake()
            self.assertIn("skipped", self.push(fake))
        self.assertEqual(fake.calls, [])

    def test_no_paper_account_sends_nothing(self):
        fake = Fake()
        self.assertEqual(self.push(fake), {"skipped": "no paper account here"})

    def test_sends_once_with_the_token_and_url(self):
        self.write(account(*CLOSED_CALL))
        fake = Fake()
        self.assertEqual(self.push(fake), {"sent": 2, "rejected": 0, "pending": 0, "held_open": 0})
        self.assertEqual({(c[0], c[1]) for c in fake.calls}, {("https://example.test/ingest", "t0ken")})
        self.assertEqual(self.push(fake)["sent"], 0)
        self.assertEqual(len(fake.calls), 2)

    def test_no_account_value_cash_or_pnl_is_sent(self):
        self.write(account(*CLOSED_CALL))
        fake = Fake()
        self.push(fake)
        for _, _, _, trade in fake.calls:
            self.assertEqual(set(trade), {"instrument", "symbol", "asset", "side", "quantity", "price", "multiplier",
                                          "filled_at", "mode"})
            self.assertEqual(trade["mode"], "paper")

    def test_a_network_error_stops_and_the_next_run_retries(self):
        self.write(account(*CLOSED_CALL))
        res = self.push(Fake(201, OSError("timed out")))
        self.assertEqual((res["sent"], res["pending"]), (1, 1))
        self.assertIn("couldn't reach", res["stopped"])
        fake = Fake()
        self.assertEqual(self.push(fake)["sent"], 1)
        self.assertEqual([c[2][-1] for c in fake.calls], ["2"])

    def test_a_refused_token_stops_with_a_hint(self):
        self.write(account(*CLOSED_CALL))
        res = self.push(Fake(401))
        self.assertEqual(res["sent"], 0)
        self.assertIn("INGEST_TOKEN", res["stopped"])
        self.assertFalse(self.sent.exists())

    def test_an_invalid_fill_is_logged_and_not_retried(self):
        self.write(account(*CLOSED_CALL))
        res = self.push(Fake(422))
        self.assertEqual((res["sent"], res["rejected"]), (1, 1))
        self.assertIn("invalid", next(iter(json.loads(self.sent.read_text())["rejected"].values())))
        fake = Fake()
        self.assertEqual(self.push(fake)["pending"], 0)
        self.assertEqual(fake.calls, [])

    def test_a_negative_spread_fill_is_not_sent(self):
        self.write(account(filled(1, SPREAD, "buy", 1, 0.50, START), filled(2, SPREAD, "sell", 1, -0.05, START)))
        fake = Fake()
        res = self.push(fake)
        self.assertEqual((res["sent"], res["rejected"], len(fake.calls)), (1, 1, 1))

    def test_a_run_sends_at_most_the_limit(self):
        self.write(account(*CLOSED_CALL))
        res = self.push(Fake(), limit=1)
        self.assertEqual((res["sent"], res["pending"]), (1, 1))

    def test_a_restarted_paper_account_starts_a_new_sent_log(self):
        self.write(account(*CLOSED_CALL))
        self.push(Fake())
        self.write(account(*CLOSED_CALL, started="2026-12-20T06:30:00-05:00"))
        fake = Fake()
        self.assertEqual(self.push(fake)["sent"], 2)
        self.assertTrue(all("2026-12-20" in c[2] for c in fake.calls))

    def test_status_counts_without_sending(self):
        self.write(account(*CLOSED_CALL, filled(3, CALL, "buy", 1, 2.0, "2026-12-19T09:35:00-05:00")))
        st = site.status(self.paper, self.sent)
        self.assertEqual((st["publishing"], st["pending"], st["held_open"]), ("on", 2, 1))


class Post(unittest.TestCase):
    """The real HTTP call, against a local server."""

    def serve(self, code):
        seen = {}
        local = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"})
        local.start()
        self.addCleanup(local.stop)

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                seen["headers"] = dict(self.headers)
                seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(code)
                self.end_headers()
                self.wfile.write(b'{"error":"quantity: want more than 0"}' if code == 422 else b'{"id":1}')

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}/api/ingest/trades", seen

    def test_headers_and_body(self):
        url, seen = self.serve(201)
        trade = {"instrument": "CRWV", "symbol": "CRWV"}
        self.assertEqual(site._post(url, "t0ken", "fp-paper-x-1", trade), (201, ""))
        self.assertEqual(seen["headers"]["Authorization"], "Bearer t0ken")
        self.assertEqual(seen["headers"]["Idempotency-Key"], "fp-paper-x-1")
        self.assertEqual(seen["headers"]["Content-Type"], "application/json")
        self.assertEqual(seen["body"], trade)

    def test_an_error_answer_comes_back_with_its_body(self):
        url, _ = self.serve(422)
        code, body = site._post(url, "t", "k", {})
        self.assertEqual(code, 422)
        self.assertIn("quantity", body)


class Sync(unittest.TestCase):
    def run_sync(self, **patches):
        args = SimpleNamespace(message="m", pull=False)
        buf = io.StringIO()
        with mock.patch("fineprint.init.sync", return_value={"committed": True}), \
                mock.patch.multiple("fineprint.site", **patches), redirect_stdout(buf):
            fineprint.cmd_sync(args)
        return json.loads(buf.getvalue())

    def test_sync_publishes_when_a_token_is_set(self):
        out = self.run_sync(config=lambda: ("u", "t"), push=lambda: {"sent": 2})
        self.assertEqual(out, {"committed": True, "site": {"sent": 2}})

    def test_sync_says_nothing_about_the_site_when_off(self):
        self.assertEqual(self.run_sync(config=lambda: None), {"committed": True})

    def test_a_publishing_failure_never_breaks_a_sync(self):
        def boom():
            raise KeyError("orders")

        out = self.run_sync(config=lambda: ("u", "t"), push=boom)
        self.assertEqual(out["committed"], True)
        self.assertIn("KeyError", out["site"]["error"])


if __name__ == "__main__":
    unittest.main()
