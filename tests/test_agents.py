import os
import sys
import time
import unittest
from unittest import mock

from fineprint import agents


class Agent(unittest.TestCase):
    """The real call, with a stand-in for the `claude` program."""

    def call(self, body: str, minutes=1.0, agent="decider", extra=()):
        real, self.cmd, self.env = agents.subprocess.Popen, None, None

        def popen(cmd, **kw):
            self.cmd, self.env = cmd, kw["env"]
            return real([sys.executable, "-c", body], **kw)
        with mock.patch.object(agents.subprocess, "Popen", popen):
            return agents.claude(agent, "go", minutes, "an-id", extra)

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
        with mock.patch.object(agents.subprocess, "Popen", side_effect=FileNotFoundError("claude")):
            self.assertIn("didn't start", agents.claude("decider", "go", 1, "an-id"))


if __name__ == "__main__":
    unittest.main()
