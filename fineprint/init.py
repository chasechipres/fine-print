"""Set up and sync private/: your own limits, blocked symbols, notes, journal and exit plans.

`fp init` is safe to re-run: it creates whatever is missing from templates/private/, never overwrites a file,
and ends with a status report. Three ways in:
    fp init                      new private folder, tracked only on this machine (a local git repo)
    fp init --github             same, plus a private GitHub repo <you>/fine-print-private to sync through
    fp init --clone              a second machine: clone <you>/fine-print-private
<you> is whoever `gh` is logged in as; pass a NAME or URL to either flag to use another repo.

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
SYNCED = ("state/plans.json", "state/ledger.jsonl", "state/session.lock", "state/paper_account.json")
SYNCED_LOGS = "logs/*.jsonl"  # every log: they're the record, the ones nothing writes any more included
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
    """Add a `!path` line to private/.gitignore for each synced file or pattern it still ignores. Returns those added."""
    probe = {**{r: r for r in SYNCED}, SYNCED_LOGS: "logs/any-log.jsonl"}  # what stands for each: a name no line lists
    added = [r for r, f in probe.items()
             if git("check-ignore", "-q", "--no-index", f, cwd=private, check=False).returncode == 0]
    if added:
        gi = private / ".gitignore"
        text = gi.read_text(encoding="utf-8") if gi.exists() else ""
        text += "" if not text or text.endswith("\n") else "\n"
        gi.write_text(text + "".join(f"!{r}\n" for r in added), encoding="utf-8")
    return added


def pull(private: Path) -> subprocess.CompletedProcess:
    """Get what's new, and merge it with commits made here that aren't pushed yet: a log saved from elsewhere (mine.py) may
    arrive in the middle of a run. A change to state/ on the other side is a second machine running the day, so that still
    stops for the user, as does a file both sides changed."""
    res = git("fetch", "-q", cwd=private, check=False)
    if res.returncode:
        return res
    unpushed = git("rev-list", "--count", "@{u}..HEAD", cwd=private, check=False).stdout.strip()
    theirs = git("diff", "--name-only", "HEAD...@{u}", cwd=private, check=False).stdout.split("\n")
    if unpushed not in ("", "0") and (both := [f for f in theirs if f.startswith("state/")]):
        raise ValueError(f"pull failed; stop and ask the user, don't hand-merge state: divergent {', '.join(both)}")
    return git("merge", "--no-edit", "-q", "@{u}", cwd=private, check=False)


def sync(message: str, pull_only: bool = False, private: Path = paths.PRIVATE) -> dict:
    """Commit private/, then pull and push it if it has a remote. A conflict stops here for the user (see `pull`)."""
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
    res = pull(private)
    if res.returncode:
        raise ValueError(f"pull failed; stop and ask the user, don't hand-merge state: {(res.stdout + res.stderr).strip()}")
    out["pulled"] = True
    if not pull_only:
        res = git("push", "-q", cwd=private, check=False)
        if res.returncode:
            raise ValueError(f"push failed: {(res.stdout + res.stderr).strip()}")
        out["pushed"] = True
    return out
