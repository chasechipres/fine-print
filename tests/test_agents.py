import os
import sys
import time
import unittest
from unittest import mock

from fineprint import agents


class Agent(unittest.TestCase):
    """The real call, with a stand-in for the `claude` program."""

    def call(self, body: str, minutes=1.0, agent="decider", extra=(), title=""):
        real, self.cmd, self.env = agents.subprocess.Popen, None, None

        def popen(cmd, **kw):
            self.cmd, self.env = cmd, kw["env"]
            return real([sys.executable, "-c", body, *cmd[1:]], **kw)
        with mock.patch.object(agents.subprocess, "Popen", popen):
            return agents.claude(agent, "go", minutes, "an-id", extra, title)

    def test_reads_the_answer_and_the_error(self):
        self.assertIsNone(self.call("print('{\"is_error\": false, \"result\": \"ok\"}')"))
        self.assertEqual(self.cmd[1:7], ["-p", "go", "--agent", "decider", "--session-id", "an-id"])
        self.assertEqual(self.env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")
        self.assertEqual(self.call("print('{\"is_error\": true, \"result\": \"Please run /login\"}')"), "Please run /login")
        self.assertIn("boom", self.call("import sys; sys.exit('boom')"))

    def test_the_second_opinion_gets_the_deciders_job_in_its_prompt(self):
        self.call("print('{}')", agent="second-opinion")
        prompt = self.cmd[2]
        self.assertTrue(prompt.startswith("go\n"))
        job = (agents.paths.ROOT / ".claude" / "agents" / "decider.md").read_text(encoding="utf-8").split("\n---\n", 1)[1].strip()
        self.assertEqual(prompt.split("# The job\n\n")[1].replace("fp decide --second <<", "fp decide <<"), job)  # word for word
        self.assertNotIn("fp decide <<", prompt)  # that would save its answers as the decider's
        self.assertIn("fp decide --second <<'EOF'", prompt)
        self.call("print('{}')", agent="decider")
        self.assertEqual(self.cmd[2], "go")

    def test_names_the_session(self):
        self.assertIsNone(self.call("print('{}')", title="fine-print morning finder"))
        self.assertEqual(self.cmd[-2:], ["--name", "fine-print morning finder"])

    def test_a_claude_that_cant_name_a_session_still_does_the_job(self):
        old = "import sys\nif '--name' in sys.argv: sys.exit(\"error: unknown option '--name'\")\nprint('{\"result\": \"ok\"}')"
        self.assertIsNone(self.call(old, title="fine-print morning finder", extra=("--allowedTools", "a-tool")))
        self.assertEqual(self.cmd[-2:], ["--allowedTools", "a-tool"])
        self.assertEqual(self.env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"], "1")

    def test_a_name_doesnt_take_the_playbook_away(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("CLAUDE_CODE_DISABLE_CLAUDE_MDS", None)
            self.call("print('{}')", agent=None, title="fine-print record weekly review")
        self.assertNotIn("CLAUDE_CODE_DISABLE_CLAUDE_MDS", self.env)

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
