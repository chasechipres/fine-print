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

    def test_paper_writes_refused_while_another_machine_holds_it(self):
        import argparse
        from unittest import mock

        import fineprint
        from fineprint import init, paper

        start = argparse.Namespace(action="start", cash=1500, restart=True)
        exits_ = argparse.Namespace(action="exits", what=[], quote=[])
        with mock.patch.object(lock, "LOCK", self.path), mock.patch.object(lock, "machine", lambda: "laptop"), \
                mock.patch.object(init, "remote", lambda p: ""):  # never pull the real private repo in a test
            lock.acquire(self.path, "vm")
            for cmd, a in ((fineprint.cmd_paper, start), (fineprint.cmd_drift, exits_)):
                with self.assertRaisesRegex(SystemExit, "vm holds the session lock"):
                    cmd(a)
            with mock.patch.object(paper, "load", lambda: None), mock.patch.object(paper, "summary", lambda s: {}), \
                    mock.patch.object(fineprint, "out", lambda o: None):
                fineprint.cmd_paper(argparse.Namespace(action="status"))  # reading is fine

    def test_same_machine_refreshes(self):
        lock.acquire(self.path, "pc", NOW)
        self.assertEqual(lock.acquire(self.path, "pc", NOW + timedelta(minutes=5))["time"], "2026-10-14T07:18:00")

    def test_release_leaves_another_machines_lock(self):
        lock.acquire(self.path, "pc", NOW)
        self.assertEqual(lock.release(self.path, "mac"), {"released": False, "held_by": "pc"})
        self.assertEqual(lock.read(self.path)["machine"], "pc")


if __name__ == "__main__":
    unittest.main()
