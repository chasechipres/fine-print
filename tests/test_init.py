import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fineprint import guardrails, hook, init, paths

# The developer's own git config (tag/commit signing, hooks) must not leak into the temp repos.
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def run(*args, cwd):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True, env=init.clean_env())


def run_out(*args, cwd) -> str:
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=init.clean_env()).stdout


class Base(unittest.TestCase):
    def setUp(self):
        # Run inside a git hook (pre-commit runs these tests), git's GIT_DIR / GIT_INDEX_FILE would aim every
        # command here at the real repo. Tests use only temp repos.
        mock.patch.dict(os.environ, {**init.clean_env(), **GIT_ENV}, clear=True).start()
        self.addCleanup(mock.patch.stopall)
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.private = self.root / "private"
        self.template = paths.TEMPLATE

    def init(self, **kw):
        return init.init(root=self.root, private=self.private, template=self.template, **kw)


class NewPrivateFolder(Base):
    def test_creates_every_template_file_and_a_git_repo(self):
        res = self.init()
        for rel in ("CLAUDE.md", "guardrails.toml", "README.md", ".gitignore", "reads/.gitkeep"):
            self.assertTrue((self.private / rel).exists(), rel)
        st = res["status"]
        self.assertTrue(st["git_repo"] and st["guardrails"])
        self.assertEqual(st["missing_template_files"], [])
        self.assertIn("local only", st["sync"])

    def test_rerun_never_overwrites(self):
        self.init()
        (self.private / "guardrails.toml").write_text("[limits]\nmax_order_pct = 1\n")
        res = self.init()
        self.assertEqual(res["created"], [])
        self.assertIn("max_order_pct = 1", (self.private / "guardrails.toml").read_text())

    def test_reports_limits_added_to_the_template_later(self):
        self.init()
        (self.private / "guardrails.toml").write_text("[limits]\nmax_order_pct = 1\n")
        self.assertIn("max_drawdown_pct", init.status(self.private, self.template)["new_limits_to_add"])

    def test_template_guardrails_load_and_cover_every_limit_the_code_reads(self):
        lim = guardrails.load(self.template / "guardrails.toml")["limits"]
        for key in ("max_order_pct", "max_option_premium_pct", "max_daily_deployed_pct", "max_daily_loss_pct",
                    "max_drawdown_pct", "min_option_dte", "max_new_positions_per_day", "require_limit_orders"):
            self.assertIn(key, lim)

    def test_account_values_stay_out_of_git(self):
        self.init()
        (self.private / "state").mkdir()
        (self.private / "state" / "account.json").write_text("{}")
        init.sync("t", private=self.private)
        tracked = subprocess.run(["git", "ls-files"], cwd=self.private, capture_output=True, text=True).stdout
        self.assertNotIn("account.json", tracked)


class UsernameDefault(Base):
    def test_clone_defaults_to_the_gh_login(self):
        with mock.patch.object(init, "gh_user", return_value="someone"):
            self.assertEqual(init.clone_url(init.AUTO), "https://github.com/someone/fine-print-private.git")

    def test_an_explicit_url_wins(self):
        self.assertEqual(init.clone_url("https://example.com/x.git"), "https://example.com/x.git")

    def test_gh_not_logged_in_asks_for_a_url(self):
        failed = subprocess.CompletedProcess([], 1, stdout="", stderr="not logged in")
        with mock.patch.object(init.subprocess, "run", return_value=failed), self.assertRaises(ValueError) as e:
            init.gh_user()
        self.assertIn("gh auth login", str(e.exception))

    def test_cli_flags_without_values_use_the_defaults(self):
        import fineprint
        seen = {}
        with mock.patch.object(fineprint, "cmd_init", lambda a: seen.update(vars(a))), \
                mock.patch("sys.argv", ["fp", "init", "--github"]):
            fineprint.main()
        self.assertEqual((seen["github"], seen["clone"]), (init.REPO_NAME, ""))
        with mock.patch("sys.argv", ["fp", "init", "--clone"]):
            parsed = {}
            with mock.patch.object(fineprint, "cmd_init", lambda a: parsed.update(vars(a))):
                fineprint.main()
        self.assertEqual(parsed["clone"], init.AUTO)


class Fresh(Base):
    OLD = {"notes/posts/2026-10-13-0946-orcl.md": "post", "notes/insights.md": "x", "notes/heatseeker-guide.md": "x",
           "logs/journal.jsonl": "{}\n", "state/ledger.jsonl": "{}\n", "state/plans.json": "[]",
           "logs/calls.json": "[]", "state/watches.json": "[]", "logs/wash_sales.jsonl": "{\"symbol\": \"GME\"}\n"}

    def old_folder(self):
        self.init()
        for rel, text in self.OLD.items():
            (self.private / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.private / rel).write_text(text)
        (self.private / "state" / "paper.json").write_text('{"active": true}')  # local, never synced
        init.sync("old", private=self.private)

    def tracked(self, private):
        return run_out("git", "ls-files", cwd=private).split()

    def test_first_machine_removes_the_old_strategy_and_starts_paper(self):
        self.old_folder()
        res = init.fresh(1500, self.private, self.template, today="2026-12-02")
        self.assertTrue(res["first_machine"])
        for rel in self.OLD:
            if rel != "logs/wash_sales.jsonl":
                self.assertFalse((self.private / rel).exists(), rel)
        self.assertFalse((self.private / "state" / "paper.json").exists())
        self.assertTrue((self.private / "logs" / "wash_sales.jsonl").exists())  # a tax record: kept
        self.assertTrue((self.private / "guardrails.toml").exists())
        self.assertIn("2026-12-02", (self.private / init.FRESH_MARK).read_text())
        self.assertTrue(res["paper_active"])
        tracked = self.tracked(self.private)
        self.assertIn("state/paper_account.json", tracked)
        self.assertNotIn("logs/journal.jsonl", tracked)
        self.assertIn("track-record:start", (self.private / "README.md").read_text())
        (self.private / "logs" / "journal.jsonl").write_text('{"symbol": "ORCL"}\n')  # fine-print trading began
        self.assertFalse(init.fresh(None, self.private, self.template)["first_machine"])
        self.assertTrue((self.private / "logs" / "journal.jsonl").exists())  # a rerun never wipes the new record

    def test_a_second_machine_only_cleans_up(self):
        bare = self.root / "remote.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(bare), cwd=self.root)
        self.old_folder()
        run("git", "remote", "add", "origin", str(bare), cwd=self.private)
        run("git", "push", "-q", "-u", "origin", "main", cwd=self.private)
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        init.init(clone=str(bare), root=other, private=other / "private", template=self.template)
        (other / "private" / "state" / "paper.json").write_text('{"active": true}')
        init.fresh(1500, self.private, self.template)
        res = init.fresh(2000, other / "private", self.template)
        self.assertFalse(res["first_machine"])
        self.assertFalse((other / "private" / "notes" / "insights.md").exists())  # came with the pull
        self.assertIn("already started", res["paper"])
        self.assertEqual(res["removed_local"], ["state/paper.json"])
        self.assertTrue(res["paper_active"])

    def assertUntouched(self):
        self.assertTrue((self.private / "notes" / "insights.md").exists())
        self.assertTrue((self.private / "state" / "paper.json").exists())
        self.assertFalse((self.private / init.FRESH_MARK).exists())

    def test_refuses_with_open_plans(self):
        self.old_folder()
        (self.private / "state" / "plans.json").write_text('[{"symbol": "GME", "status": "open"}]')
        with self.assertRaisesRegex(ValueError, "open plans \\(GME\\)"):
            init.fresh(1500, self.private, self.template)
        self.assertUntouched()  # every check runs before anything is removed

    def test_refuses_with_old_paper_positions_or_orders(self):
        self.old_folder()
        for state in ('{"active": true, "positions": {"GOOGL": {"qty": 3}}, "orders": []}',
                      '{"active": true, "positions": {}, "orders": [{"key": "GOOGL", "state": "open"}]}'):
            (self.private / "state" / "paper.json").write_text(state)
            with self.assertRaisesRegex(ValueError, "positions or open orders"):
                init.fresh(1500, self.private, self.template)
            self.assertUntouched()

    def test_never_leaves_a_paper_machine_without_a_paper_account(self):
        self.old_folder()
        with self.assertRaisesRegex(ValueError, "pass --cash"):
            init.fresh(None, self.private, self.template)
        self.assertUntouched()

    def test_refuses_while_another_machine_holds_the_lock(self):
        from datetime import datetime

        self.old_folder()
        (self.private / "state" / "session.lock").write_text(
            json.dumps({"machine": "another-box", "time": datetime.now().isoformat(timespec="seconds")}))
        with self.assertRaisesRegex(ValueError, "another-box holds the session lock"):
            init.fresh(1500, self.private, self.template)
        self.assertUntouched()

    def test_keeps_the_owners_readme_and_reports_only_what_existed(self):
        self.old_folder()
        readme = self.private / "README.md"
        readme.write_text(readme.read_text().replace("<!-- track-record:start -->",
                                                     "My own note.\n\n<!-- track-record:start -->\n| old | row |"))
        (self.private / "logs" / "calls.json").unlink()
        init.sync("no calls", private=self.private)
        res = init.fresh(1500, self.private, self.template)
        text = readme.read_text()
        self.assertIn("My own note.", text)
        self.assertNotIn("| old | row |", text)
        self.assertIn(init.EMPTY_RECORD, text)
        self.assertNotIn("logs/calls.json", res["removed"])
        self.assertIn("state/watches.json", res["removed"])
        self.assertIsNone(json.loads((self.private / "state" / "session.lock").read_text())
                          if (self.private / "state" / "session.lock").exists() else None)  # released

    def test_cash_needs_fresh_and_fresh_runs_alone(self):
        import fineprint

        for argv in (["fp", "init", "--cash", "1500"], ["fp", "init", "--fresh", "--clone"],
                     ["fp", "init", "--fresh", "--github"], ["fp", "init", "--fresh", "--check"]):
            with mock.patch("sys.argv", argv), self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                fineprint.main()

    def with_remote(self):
        bare = self.root / "remote.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(bare), cwd=self.root)
        self.old_folder()
        run("git", "remote", "add", "origin", str(bare), cwd=self.private)
        run("git", "push", "-q", "-u", "origin", "main", cwd=self.private)

    def test_a_refused_run_unpublishes_its_lock_and_commits_nothing_else(self):
        self.with_remote()
        (self.private / "CLAUDE.md").write_text("my half-done edit")
        (self.private / "state" / "paper.json").write_text('{"active": true, "positions": {"GOOGL": {}}}')
        with self.assertRaisesRegex(ValueError, "positions or open orders"):
            init.fresh(1500, self.private, self.template)
        on_remote = run_out("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.private).split()
        self.assertNotIn("state/session.lock", on_remote)
        self.assertIn("CLAUDE.md", run_out("git", "status", "--porcelain", cwd=self.private))  # still uncommitted
        log = run_out("git", "log", "--format=%s", "-3", cwd=self.private)
        self.assertNotIn("session lock", log)  # refused before taking the lock: nothing pushed at all

    def test_a_refusal_after_the_lock_releases_it_on_the_remote(self):
        self.with_remote()
        checks = iter([True, ValueError("another machine moved first")])

        def fake_checks(private, cash):
            r = next(checks)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(init, "_fresh_checks", fake_checks), self.assertRaisesRegex(ValueError, "moved first"):
            init.fresh(1500, self.private, self.template)
        on_remote = run_out("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.private).split()
        self.assertNotIn("state/session.lock", on_remote)
        log = run_out("git", "log", "--format=%s", "-2", cwd=self.private)
        self.assertIn("stopped, release the session lock", log)

    def test_a_failed_final_sync_still_releases_the_lock(self):
        self.with_remote()

        def failing_sync(message, pull_only=False, private=None):
            if message.startswith("fresh start: fine-print"):
                raise ValueError("push failed: network")
            return init.__dict__["_real_sync"](message, pull_only, private)

        init._real_sync = init.sync
        self.addCleanup(delattr, init, "_real_sync")
        with mock.patch.object(init, "sync", failing_sync), self.assertRaisesRegex(ValueError, "run `fp sync`"):
            init.fresh(1500, self.private, self.template)
        on_remote = run_out("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.private).split()
        self.assertNotIn("state/session.lock", on_remote)  # the release went up on its own

    def test_the_lock_is_published_even_if_an_old_gitignore_hides_it(self):
        self.with_remote()
        gi = self.private / ".gitignore"
        gi.write_text(gi.read_text().replace("!state/session.lock", ""))
        (self.private / "state" / "session.lock").write_text('{"machine": "pc", "time": "2026-12-02T09:00:00"}')
        init._publish(self.private, init.LOCK_FILE, "take")
        on_remote = run_out("git", "ls-tree", "-r", "--name-only", "origin/main", cwd=self.private).split()
        self.assertIn("state/session.lock", on_remote)

    def test_a_conflicting_pull_is_aborted(self):
        self.with_remote()
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        init.init(clone=str(self.root / "remote.git"), root=other, private=other / "private", template=self.template)
        (other / "private" / "state").mkdir(exist_ok=True)
        (other / "private" / "state" / "session.lock").write_text('{"machine": "vm", "time": "2026-12-02T09:00:00"}')
        init._publish(other / "private", init.LOCK_FILE, "vm takes the lock")
        (self.private / "state" / "session.lock").write_text('{"machine": "pc", "time": "2026-12-02T09:00:01"}')
        run("git", "config", "pull.rebase", "false", cwd=self.private)  # merge on pull, as many setups do
        with self.assertRaisesRegex(ValueError, "pull failed"):
            init._publish(self.private, init.LOCK_FILE, "pc takes the lock")
        self.assertFalse(init.conflicted(self.private))  # the conflicting merge was started, then aborted
        self.assertNotEqual(subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=self.private,
                                           capture_output=True, env=init.clean_env()).returncode, 0)

    def test_merges_gitignore_and_points_the_readme_at_fine_print(self):
        self.old_folder()
        gi = self.private / ".gitignore"
        gi.write_text(gi.read_text() + "!logs/calls.json\nscratch/\n")
        readme = self.private / "README.md"
        readme.write_text("This is your private half of [rh-gex-trader](https://github.com/me/rh-gex-trader), "
                          "refreshed by `rhgex record --readme`. Commit with rhgex sync; synced to "
                          "rh-gex-trader-private.\n\n<!-- track-record:start -->\nold\n<!-- track-record:end -->\n")
        init.sync("old readme", private=self.private)
        init.fresh(1500, self.private, self.template)
        rules = gi.read_text().splitlines()
        self.assertIn("scratch/", rules)  # the owner's own rule stays
        self.assertNotIn("!logs/calls.json", rules)  # the old strategy's goes
        self.assertIn("!state/paper_account.json", rules)
        text = readme.read_text()
        self.assertIn("[fine-print](https://github.com/me/rh-gex-trader)", text)  # GitHub redirects the URL
        self.assertIn("`fp record --readme`", text)
        self.assertIn("Commit with fp sync; synced to fine-print-private.", text)
        self.assertNotIn("rh-gex-trader", text.replace("https://github.com/me/rh-gex-trader", ""))
        self.assertNotIn("rhgex", text)


class Conflicts(Base):
    def test_conflicted_after_two_machines_change_the_same_file(self):
        bare = self.root / "remote.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(bare), cwd=self.root)
        self.init()
        run("git", "remote", "add", "origin", str(bare), cwd=self.private)
        run("git", "push", "-q", "-u", "origin", "main", cwd=self.private)
        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        init.init(clone=str(bare), root=other, private=other / "private", template=self.template)
        self.assertFalse(init.conflicted(self.private))
        for where, text in ((self.private, "mine"), (other / "private", "theirs")):
            (where / "reads" / "x.json").write_text(text)
        init.sync("a", private=self.private)
        with self.assertRaises(ValueError) as e:
            init.sync("b", private=other / "private")
        # git stops either on a conflict or, with no pull strategy configured, on divergent branches
        self.assertTrue(init.two_writers(str(e.exception), other / "private"))
        self.assertFalse(init.two_writers("pull failed: Could not resolve host: github.com", self.private))


class Sync(Base):
    def test_local_only_commits(self):
        self.init()
        (self.private / "reads" / "b.json").write_text("{}")
        res = init.sync("t", private=self.private)
        self.assertEqual((res["committed"], res["remote"]), (True, "none (local only)"))

    def test_pushes_to_a_remote_and_a_second_machine_clones_it(self):
        bare = self.root / "remote.git"
        run("git", "init", "-q", "--bare", "-b", "main", str(bare), cwd=self.root)
        self.init()
        run("git", "remote", "add", "origin", str(bare), cwd=self.private)
        run("git", "push", "-q", "-u", "origin", "main", cwd=self.private)
        (self.private / "reads" / "c.json").write_text("{}")
        self.assertTrue(init.sync("t", private=self.private)["pushed"])

        other = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        init.init(clone=str(bare), root=other, private=other / "private", template=self.template)
        self.assertTrue((other / "private" / "reads" / "c.json").exists())

    def test_refuses_without_private(self):
        with self.assertRaises(ValueError):
            init.sync("t", private=self.private)

    def test_every_synced_file_is_tracked(self):
        self.init()
        for rel in init.SYNCED:
            (self.private / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.private / rel).write_text("[]")
        (self.private / "state" / "account.json").write_text("{}")
        self.assertNotIn("unignored", init.sync("t", private=self.private))
        tracked = subprocess.run(["git", "ls-files"], cwd=self.private, capture_output=True, text=True,
                                 env=init.clean_env()).stdout.split()
        self.assertTrue(set(init.SYNCED) <= set(tracked))
        self.assertNotIn("state/account.json", tracked)

    def test_every_log_is_synced_or_named_local(self):
        code = "".join(p.read_text(encoding="utf-8") for p in (paths.ROOT / "fineprint").glob("*.py"))
        logs = {f"logs/{n}" for n in re.findall(r'LOGS / "([\w.]+)"', code)}
        logs |= {f"logs/{n}.jsonl" for n in re.findall(r'_append\("(\w+)"', code)}
        self.assertIn("logs/decisions.jsonl", logs)
        self.assertEqual(logs - set(init.SYNCED) - set(init.LOCAL_LOGS), set())

    def test_an_older_gitignore_gets_the_missing_files_unignored(self):
        self.init()
        gi = self.private / ".gitignore"
        gi.write_text("state/*\n!state/plans.json\nlogs/*\n!logs/journal.jsonl")  # before the paper account synced
        for rel in ("state/paper_account.json", "logs/wash_sales.jsonl"):
            (self.private / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.private / rel).write_text("[]")
        res = init.sync("t", private=self.private)
        self.assertIn("state/paper_account.json", res["unignored"])
        self.assertIn("logs/wash_sales.jsonl", res["unignored"])
        self.assertNotIn("state/plans.json", res["unignored"])
        tracked = subprocess.run(["git", "ls-files"], cwd=self.private, capture_output=True, text=True,
                                 env=init.clean_env()).stdout.split()
        self.assertTrue({"state/paper_account.json", "logs/wash_sales.jsonl"} <= set(tracked))
        self.assertEqual(init.unignore_synced(self.private), [])  # idempotent


class HookEnvironment(Base):
    def test_git_ignores_a_hook_s_repo_variables(self):
        decoy = self.root / "decoy"
        run("git", "init", "-q", str(decoy), cwd=self.root)
        with mock.patch.dict(os.environ, {"GIT_DIR": str(decoy / ".git"), "GIT_INDEX_FILE": str(decoy / ".git" / "index")}):
            self.init()
        self.assertTrue((self.private / ".git").exists())
        self.assertEqual(subprocess.run(["git", "log", "--oneline"], cwd=decoy, capture_output=True, text=True,
                                        env=init.clean_env()).stdout, "")

    def test_uses_git_s_own_list_of_repo_variables(self):
        listed = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True).stdout.split()
        self.assertTrue(set(listed) <= init.repo_env())

    def test_falls_back_to_the_built_in_list_without_git(self):
        init.repo_env.cache_clear()
        self.addCleanup(init.repo_env.cache_clear)
        with mock.patch.object(init.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(init.repo_env(), frozenset(init.REPO_ENV))


class FailClosed(unittest.TestCase):
    def test_missing_guardrails_names_the_fix(self):
        with self.assertRaises(FileNotFoundError) as e:
            guardrails.load(Path(tempfile.mkdtemp()) / "guardrails.toml")
        self.assertIn("fp init", str(e.exception))

    def test_hook_denies_orders_without_private(self):
        missing = Path(tempfile.mkdtemp()) / "guardrails.toml"
        event = {"tool_name": "mcp__robinhood-trading__place_equity_order",
                 "tool_input": {"account_number": "X", "symbol": "NKE", "side": "sell", "type": "limit",
                                "quantity": "1", "limit_price": "34"}}
        real_load, printed = guardrails.load, []
        with mock.patch.object(guardrails, "load", lambda: real_load(missing)), \
                mock.patch.object(hook.json, "load", return_value=event), \
                mock.patch("builtins.print", side_effect=lambda s: printed.append(json.loads(s))):
            hook.main("pre")
        out = printed[-1]["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("fp init", out["permissionDecisionReason"])

    def test_hook_post_records_nothing_without_private(self):
        missing = Path(tempfile.mkdtemp()) / "private"
        state = missing / "state"
        portfolio = {"tool_name": "mcp__robinhood-trading__get_portfolio", "tool_input": {"account_number": "X"},
                     "tool_response": {"data": {"total_value": "1000"}}}
        order = {"tool_name": "mcp__robinhood-trading__place_equity_order",
                 "tool_input": {"account_number": "X", "symbol": "NKE", "side": "sell", "type": "limit",
                                "quantity": "1", "limit_price": "34"}}
        with mock.patch.object(paths, "PRIVATE", missing),                 mock.patch.object(hook, "ACCOUNT", state / "account.json"),                 mock.patch.object(hook, "LEDGER", state / "ledger.jsonl"):
            hook.post(portfolio)
            hook.post(order)
        self.assertFalse(missing.exists())

    def test_writers_refuse_without_private_instead_of_creating_it(self):
        missing = Path(tempfile.mkdtemp()) / "private"
        with mock.patch.object(paths, "PRIVATE", missing), self.assertRaises(FileNotFoundError) as e:
            paths.ensure(missing / "state")
        self.assertIn("fp init", str(e.exception))
        self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
