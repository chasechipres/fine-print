"""Set up and sync private/: your own limits, blocked symbols, notes, journal and exit plans.

`fp init` is safe to re-run: it creates whatever is missing from templates/private/, never overwrites a file,
and ends with a status report. Three ways in:
    fp init                      new private folder, tracked only on this machine (a local git repo)
    fp init --github             same, plus a private GitHub repo <you>/fine-print-private to sync through
    fp init --clone              a second machine: clone <you>/fine-print-private
<you> is whoever `gh` is logged in as; pass a NAME or URL to either flag to use another repo.

`fp init --fresh [--cash N]` moves a private folder from rh-gex-trader to fine-print, once per machine: it
removes the old strategy's files (posts, insights, scored calls, watches) and the old track record (journal,
ledger, plans), keeps guardrails.toml, CLAUDE.md and the wash-sale log, and starts the fine-print paper account.
Git history keeps everything it removes.

`fp sync` commits private/ and, when it has a remote, pulls and pushes it. Every run uses it.
"""

import functools
import os
import subprocess
import tomllib
from pathlib import Path

from . import paths

# Files under the ignored state/ and logs/ that every machine needs. `sync` un-ignores any of them an older
# .gitignore still hides (init never overwrites it), so the paper account or a plan never stays on one machine.
SYNCED = ("logs/finds.jsonl", "logs/facts.jsonl", "logs/decisions.jsonl", "logs/reviews.jsonl", "logs/stops.jsonl",
          "logs/refused.jsonl", "logs/account.jsonl", "logs/followed.jsonl", "logs/trades.jsonl",
          "state/plans.json", "state/ledger.jsonl", "state/session.lock", "state/paper_account.json",
          "logs/journal.jsonl", "logs/wash_sales.jsonl", "logs/fades.jsonl", "logs/afterhours.jsonl",
          "logs/vwap.jsonl", "logs/winprob.jsonl", "logs/options.jsonl",
          # The record of the strategies dropped on 2026-12-26: nothing writes these any more, and nothing removes them.
          "logs/outcomes.jsonl",
          "logs/shadow.jsonl", "logs/books.jsonl", "logs/drops.jsonl", "logs/gamma.jsonl", "logs/liquidity.jsonl",
          "logs/graveyard.jsonl")
LOCAL_LOGS = ("logs/monitor.jsonl",)  # each machine's own, from the old watcher
REPO_NAME = "fine-print-private"  # every user's private repo, under their own GitHub account
AUTO = "auto"  # --clone with no URL: <gh user>/REPO_NAME


# Variables that point git at a specific repo. Git sets some of them while a hook runs; inherited, they would aim
# every command below at the repo running the hook instead of `cwd`. Git's own list wins; this is the fallback.
REPO_ENV = ("GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
            "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE", "GIT_GRAFT_FILE",
            "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX", "GIT_SHALLOW_FILE",
            "GIT_COMMON_DIR")


@functools.cache
def repo_env() -> frozenset[str]:
    """The git variables that point git at a particular repo, to clear before running git elsewhere."""
    try:
        res = subprocess.run(["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True)
        listed = res.stdout.split() if res.returncode == 0 else []
    except OSError:
        listed = []
    return frozenset(REPO_ENV) | frozenset(listed)


def clean_env() -> dict[str, str]:
    """This process's environment without git's repo variables."""
    return {k: v for k, v in os.environ.items() if k not in repo_env()}


def git(*args: str, cwd: Path = paths.ROOT, check: bool = True) -> subprocess.CompletedProcess:
    """Run git in `cwd` with a clean environment and capture its output."""
    return subprocess.run(["git", *args], cwd=cwd, check=check, capture_output=True, text=True, env=clean_env())


def gh_user() -> str:
    """The GitHub login `gh` is signed in as."""
    try:
        res = subprocess.run(["gh", "api", "user", "-q", ".login"], capture_output=True, text=True, env=clean_env())
    except FileNotFoundError:
        raise ValueError("the GitHub CLI (gh) isn't installed; pass the private repo's URL to --clone")
    if res.returncode or not res.stdout.strip():
        raise ValueError("gh isn't logged in (run `gh auth login`), or pass the private repo's URL to --clone")
    return res.stdout.strip()


def clone_url(clone: str) -> str:
    """The URL to clone private/ from: the user's own default private repo, or the URL given."""
    return f"https://github.com/{gh_user()}/{REPO_NAME}.git" if clone == AUTO else clone


def _write_new(dest: Path, data: bytes) -> bool:
    """Write dest unless it exists."""
    if dest.exists():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return True


def copy_templates(template: Path, private: Path) -> list[str]:
    """Copy every template file that private/ doesn't have yet; never overwrite. Returns what was made."""
    made = []
    for src in sorted(template.rglob("*")):
        rel = src.relative_to(template)
        if src.is_file() and _write_new(private / rel, src.read_bytes()):
            made.append(rel.as_posix())
    return made


def missing_limits(private: Path, template: Path) -> list[str]:
    """[limits] keys the template has and your guardrails.toml doesn't (new settings after an update)."""
    try:
        mine = tomllib.loads((private / "guardrails.toml").read_text(encoding="utf-8")).get("limits", {})
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        return []
    theirs = tomllib.loads((template / "guardrails.toml").read_text(encoding="utf-8"))["limits"]
    return sorted(set(theirs) - set(mine))


def remote(private: Path) -> str:
    """private/'s origin URL, or an empty string when it has none."""
    if not (private / ".git").exists():
        return ""
    return git("remote", "get-url", "origin", cwd=private, check=False).stdout.strip()


def status(private: Path = paths.PRIVATE, template: Path = paths.TEMPLATE) -> dict:
    """What private/ has: whether it exists and is a git repo, where it syncs, and template files or limits
    it's missing."""
    url = remote(private)
    missing = [p.relative_to(template).as_posix() for p in template.rglob("*")
               if p.is_file() and not (private / p.relative_to(template)).exists()]
    return {
        "private": str(private),
        "exists": private.is_dir(),
        "git_repo": (private / ".git").exists(),
        "guardrails": (private / "guardrails.toml").exists(),
        "sync": url or "local only: commits stay on this machine (add a remote with `fp init --github`)",
        "missing_template_files": missing,
        "new_limits_to_add": missing_limits(private, template),
    }


def init(clone: str = "", github: str = "", root: Path = paths.ROOT, private: Path = paths.PRIVATE,
         template: Path = paths.TEMPLATE) -> dict:
    """Set up private/: clone it (another machine), or create it from the templates as its own git repo and,
    optionally, a private GitHub repo. Safe to re-run; returns a report and the status."""
    report: dict = {}
    if clone:
        if private.exists() and any(private.iterdir()):
            raise ValueError(f"{private} already exists and isn't empty; move it aside to clone into it")
        clone = clone_url(clone)
        git("clone", clone, str(private), cwd=root)
        report["cloned"] = clone
    private.mkdir(exist_ok=True)
    report["created"] = copy_templates(template, private)
    if not (private / ".git").exists():
        git("init", "-q", "-b", "main", cwd=private)
    git("config", "core.hooksPath", "../.githooks", cwd=private)  # the secret scan runs on private commits too
    for key in ("user.name", "user.email"):  # commit as whoever this clone commits as, if git has no global identity
        mine = git("config", key, cwd=private, check=False).stdout.strip()
        theirs = git("config", key, cwd=root, check=False).stdout.strip()
        if not mine and theirs:
            git("config", key, theirs, cwd=private)
    if not git("rev-parse", "--verify", "-q", "HEAD", cwd=private, check=False).stdout.strip():
        git("add", "-A", cwd=private)
        git("commit", "-q", "-m", "private: initial setup from fineprint init", cwd=private)
    if github and not remote(private):
        subprocess.run(["gh", "repo", "create", github, "--private", "--source", str(private),
                        "--remote", "origin", "--push"], check=True, capture_output=True, text=True, env=clean_env())
        report["github"] = remote(private)
    return {**report, "status": status(private, template)}


def conflicted(private: Path) -> bool:
    """Whether private/ has unmerged files: a pull stopped on a conflict and the user has to resolve it."""
    if not (private / ".git").exists():
        return False
    return bool(git("ls-files", "-u", cwd=private, check=False).stdout.strip())


TWO_WRITER_SIGNS = ("CONFLICT", "would be overwritten", "divergent")  # git's words for histories that split


def two_writers(error: str, private: Path = paths.PRIVATE) -> bool:
    """Whether a failed pull means two machines changed private/ (resolve it by hand) rather than a network or
    GitHub hiccup."""
    return conflicted(private) or any(s in error for s in TWO_WRITER_SIGNS)


def unignore_synced(private: Path) -> list[str]:
    """Add a `!path` line to private/.gitignore for each SYNCED file it still ignores. Returns those added."""
    added = [r for r in SYNCED if git("check-ignore", "-q", "--no-index", r, cwd=private, check=False).returncode == 0]
    if added:
        gi = private / ".gitignore"
        text = gi.read_text(encoding="utf-8") if gi.exists() else ""
        text += "" if not text or text.endswith("\n") else "\n"
        gi.write_text(text + "".join(f"!{r}\n" for r in added), encoding="utf-8")
    return added


def sync(message: str, pull_only: bool = False, private: Path = paths.PRIVATE) -> dict:
    """Commit private/, then pull and push it if it has a remote. A conflict stops here for the user."""
    if not (private / ".git").exists():
        raise ValueError("private/ isn't set up; run `uv run fp init` (see README)")
    out: dict = {"committed": False, "pulled": False, "pushed": False}
    if not pull_only:
        if added := unignore_synced(private):
            out["unignored"] = added
        git("add", "-A", cwd=private)
        if git("diff", "--cached", "--quiet", cwd=private, check=False).returncode:
            res = git("commit", "-q", "-m", message, cwd=private, check=False)
            if res.returncode:
                raise ValueError(f"commit refused: {(res.stdout + res.stderr).strip()}")
            out["committed"] = True
    if not remote(private):
        return {**out, "remote": "none (local only)"}
    res = git("pull", "--no-edit", "-q", cwd=private, check=False)
    if res.returncode:
        raise ValueError(f"pull failed; stop and ask the user, don't hand-merge state: {(res.stdout + res.stderr).strip()}")
    out["pulled"] = True
    if not pull_only:
        res = git("push", "-q", cwd=private, check=False)
        if res.returncode:
            raise ValueError(f"push failed: {(res.stdout + res.stderr).strip()}")
        out["pushed"] = True
    return out


# The fresh start. Tracked files of the old strategy, and its old track record: git history keeps them all.
OLD_TRACKED = ("notes/posts", "notes/insights.md", "notes/heatseeker-guide.md", "notes/reviews", "logs/calls.json",
               "state/watches.json", "logs/journal.jsonl", "state/ledger.jsonl", "state/plans.json")
OLD_PAPER = "state/paper.json"  # the old paper account: local to each machine, never synced
OLD_LOCAL = (OLD_PAPER, "state/monitor.json", "logs/monitor.jsonl")
OLD_IGNORE_RULES = ("!state/watches.json", "!logs/calls.json")  # the old strategy's sync rules, dropped
FRESH_MARK = "FRESH_START"  # in private/: this folder already made the move, so a second machine only cleans up
EMPTY_RECORD = "_No closed trades yet. The first cycle fills this in._"
LOCK_FILE = "state/session.lock"


def _old_paper(private: Path) -> dict | None:
    import json

    p = private / OLD_PAPER
    return json.loads(p.read_text()) if p.exists() else None


def _pull_or_abort(private: Path) -> None:
    """Pull private/; a pull that stops on a conflict is aborted, so private/ is never left mid-merge."""
    res = git("pull", "--no-edit", "-q", cwd=private, check=False)
    if res.returncode:
        if git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=private, check=False).returncode == 0:
            git("merge", "--abort", cwd=private, check=False)
        raise ValueError(f"pull failed (private/ left as it was): {(res.stdout + res.stderr).strip()}")


def _publish(private: Path, rel: str, message: str) -> None:
    """Commit and push one file (or its removal) alone, leaving every other change in private/ uncommitted."""
    if not remote(private):
        return
    res = git("add", "-A", "-f", "--", rel, cwd=private, check=False)  # -f: even if an old .gitignore hides it
    if res.returncode:
        raise ValueError(f"git add {rel} failed: {(res.stdout + res.stderr).strip()}")
    if git("diff", "--cached", "--quiet", "--", rel, cwd=private, check=False).returncode:
        res = git("commit", "-q", "-m", message, "--", rel, cwd=private, check=False)
        if res.returncode:
            raise ValueError(f"commit refused: {(res.stdout + res.stderr).strip()}")
    _pull_or_abort(private)
    res = git("push", "-q", cwd=private, check=False)
    if res.returncode:
        raise ValueError(f"push failed: {(res.stdout + res.stderr).strip()}")


def _merged_gitignore(old: str, template: str) -> str:
    """The template's rules, plus any rule of the owner's own (not a comment, not an old-strategy rule)."""
    theirs = set(template.splitlines())
    mine = [line for line in old.splitlines() if line.strip() and not line.startswith("#")
            and line not in theirs and line not in OLD_IGNORE_RULES]
    if not mine:
        return template
    return template.rstrip("\n") + "\n# kept from your own .gitignore\n" + "\n".join(mine) + "\n"


def _renamed_readme(text: str) -> str:
    """The README's own words, pointed at fine-print instead of rh-gex-trader: the name and commands. URLs are left
    as they are: GitHub redirects a renamed repo's old address, so they work before and after the public rename."""
    import re

    def words(part: str) -> str:
        return re.sub(r"\brhgex\b", "fp", part.replace("rh-gex-trader", "fine-print"))

    parts = re.split(r"(https?://[^\s)>\]]+)", text)  # odd indexes are URLs
    return "".join(p if i % 2 else words(p) for i, p in enumerate(parts))


def _fresh_checks(private: Path, cash: float | None) -> bool:
    """Every reason to refuse --fresh, checked before anything changes. Returns whether this is the first machine."""
    from . import exits

    old = _old_paper(private)
    if old and (old.get("positions") or any(o.get("state") == "open" for o in old.get("orders", []))):
        raise ValueError(f"the old paper account ({OLD_PAPER}) still has positions or open orders: close them "
                         "with the old code (or `fp paper` won't see them), then run --fresh")
    if old and old.get("active") and not (private / "state" / "paper_account.json").exists() and cash is None:
        raise ValueError("this machine is paper trading and no fine-print paper account exists yet: pass "
                         "--cash N to start it here, or run --fresh with --cash on the first machine and pull")
    first = not (private / FRESH_MARK).exists()
    if first:
        held = exits.open_plans(exits.load(private / "state" / "plans.json"))
        if held:
            raise ValueError(f"open plans ({', '.join(p['symbol'] for p in held)}): close every position and "
                             "plan under the old strategy first")
    return first


def fresh(cash: float | None = None, private: Path = paths.PRIVATE, template: Path = paths.TEMPLATE,
          today: str | None = None) -> dict:
    """Move private/ from rh-gex-trader to fine-print. The checks run before anything changes (a refusal never
    touches the remote), then again under the session lock, which is published on its own so two machines can't
    both be the first, and released and published again however the run ends. The first machine removes the old
    files, resets the track record, merges .gitignore, starts the paper account (with cash) and pushes; every later
    machine finds FRESH_MARK after its pull and only removes its own local leftovers. A machine that was paper
    trading is never left without a paper account: that would let the hook through to real orders."""
    import json
    from datetime import date

    from . import lock, paper, record

    if not (private / ".git").exists():
        raise ValueError("private/ isn't set up; run `fp init` first")
    if remote(private):
        _pull_or_abort(private)
    _fresh_checks(private, cash)  # refuse early: no lock taken, nothing pushed
    lock_path = private / LOCK_FILE
    lock.acquire(lock_path)  # refuses while another machine holds it
    account = private / "state" / "paper_account.json"
    try:
        _publish(private, LOCK_FILE, "fresh start: take the session lock")
        first = _fresh_checks(private, cash)  # again: the pull may have brought another machine's move
        report: dict = {"removed_local": [p for p in OLD_LOCAL if (private / p).exists()]}
        for p in report["removed_local"]:
            (private / p).unlink()
        if first:
            report["removed"] = [p for p in OLD_TRACKED if (private / p).exists()]
            removed = git("rm", "-r", "-q", "--ignore-unmatch", "--", *OLD_TRACKED, cwd=private, check=False)
            if removed.returncode:
                raise ValueError(f"git rm failed: {removed.stderr.strip()}")
            for p in OLD_TRACKED:  # an untracked copy git rm left behind (an older .gitignore hid it)
                if (private / p).is_file():
                    (private / p).unlink()
            gi = private / ".gitignore"
            old_rules = gi.read_text(encoding="utf-8") if gi.exists() else ""
            gi.write_text(_merged_gitignore(old_rules, (template / ".gitignore").read_text(encoding="utf-8")),
                          encoding="utf-8")
            readme = private / "README.md"
            try:  # only the track record resets; whatever else the owner wrote stays, pointed at fine-print
                record.write_readme(EMPTY_RECORD, readme)
                readme.write_text(_renamed_readme(readme.read_text(encoding="utf-8")), encoding="utf-8")
            except (FileNotFoundError, ValueError):
                readme.write_bytes((template / "README.md").read_bytes())
            mark = f"rh-gex-trader -> fine-print fresh start {today or date.today()}\n"
            (private / FRESH_MARK).write_text(mark, encoding="utf-8")
        report["created"] = copy_templates(template, private)
        if cash is not None:
            if account.exists():
                report["paper"] = "already started (synced from another machine); --cash ignored"
            else:
                paper.start(cash, account)
                report["paper"] = f"started with ${cash:,.2f}"
        report["first_machine"] = first
    except BaseException:
        lock.release(lock_path)
        try:  # never leave the lock published by a run that stopped: it would block the other machine for hours
            _publish(private, LOCK_FILE, "fresh start: stopped, release the session lock")
        except Exception:
            pass
        raise
    lock.release(lock_path)
    try:  # the release goes up on its own first, so a failed final sync can't leave the lock published
        _publish(private, LOCK_FILE, "fresh start: release the session lock")
        report["sync"] = sync("fresh start: fine-print" if first else "fresh start: local cleanup", private=private)
    except ValueError as e:
        raise ValueError(f"the fresh start is done here but didn't reach the private repo ({e}); run `fp sync` "
                         "once the connection works, before any session starts on another machine") from e
    report["paper_active"] = account.exists() and json.loads(account.read_text()).get("active", False)
    return report
