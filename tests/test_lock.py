import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fineprint import lock

NOW = datetime(2026, 10, 14, 7, 13)


class Lock(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "session.lock"

    def test_acquire_and_release(self):
        lock.acquire(self.path, "pc", NOW)
        self.assertEqual(lock.read(self.path)["machine"], "pc")
        self.assertTrue(lock.release(self.path, "pc")["released"])
        self.assertIsNone(lock.read(self.path))

    def test_other_machine_blocked_while_fresh(self):
        lock.acquire(self.path, "pc", NOW)
        with self.assertRaisesRegex(ValueError, "pc holds the session lock"):
            lock.acquire(self.path, "mac", NOW + timedelta(minutes=150))
        self.assertEqual(lock.acquire(self.path, "mac", NOW + timedelta(hours=3))["machine"], "mac")  # stale

    def test_held_elsewhere(self):
        self.assertIsNone(lock.held_elsewhere(self.path, "pc", NOW))
        lock.acquire(self.path, "pc", NOW)
        self.assertIsNone(lock.held_elsewhere(self.path, "pc", NOW))
        self.assertIn("pc holds the session lock", lock.held_elsewhere(self.path, "vm", NOW))
        self.assertIsNone(lock.held_elsewhere(self.path, "vm", NOW + timedelta(hours=3)))

    def test_refresh_renews_only_this_machines_lock_and_at_most_hourly(self):
        self.assertEqual(lock.refresh(self.path, "pc", NOW), {"refreshed": False, "held_by": None})  # takes none
        lock.acquire(self.path, "pc", NOW)
        self.assertFalse(lock.refresh(self.path, "pc", NOW + timedelta(minutes=30))["refreshed"])
        self.assertEqual(lock.refresh(self.path, "vm", NOW + timedelta(minutes=90)), {"refreshed": False, "held_by": "pc"})
        self.assertTrue(lock.refresh(self.path, "pc", NOW + timedelta(minutes=90))["refreshed"])
        # refreshed at 08:43, so at 11:13 (four hours after the 07:13 acquire) it still blocks other machines
        self.assertIsNotNone(lock.held_elsewhere(self.path, "vm", NOW + timedelta(hours=4)))

    def test_paper_writes_refused_while_another_machine_holds_it(self):
        import argparse
        from unittest import mock

        import fineprint
        from fineprint import init, paper

        args = lambda action, quote=(): argparse.Namespace(action=action, quote=list(quote), key=None)  # noqa: E731
        with mock.patch.object(lock, "LOCK", self.path), mock.patch.object(lock, "machine", lambda: "laptop"), \
                mock.patch.object(init, "remote", lambda p: ""):  # never pull the real private repo in a test
            lock.acquire(self.path, "vm")
            for a in (args("check"), args("status", ["NVDA=1,2"]), args("cancel")):
                with self.assertRaisesRegex(SystemExit, "vm holds the session lock"):
                    fineprint.cmd_paper(a)
            with mock.patch.object(paper, "status", lambda q: {"ok": True}), \
                    mock.patch.object(fineprint, "out", lambda o: None):
                fineprint.cmd_paper(args("status"))  # reading is fine

    def test_same_machine_refreshes(self):
        lock.acquire(self.path, "pc", NOW)
        self.assertEqual(lock.acquire(self.path, "pc", NOW + timedelta(minutes=5))["time"], "2026-10-14T07:18:00")

    def test_release_leaves_another_machines_lock(self):
        lock.acquire(self.path, "pc", NOW)
        self.assertEqual(lock.release(self.path, "mac"), {"released": False, "held_by": "pc"})
        self.assertEqual(lock.read(self.path)["machine"], "pc")


if __name__ == "__main__":
    unittest.main()
