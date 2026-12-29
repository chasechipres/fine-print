"""Starting an agent from code: a `claude -p` of its own, signed in with the owner's Claude plan, with a time limit.

It starts without CLAUDE.md, and it can't ask anybody anything: what would need a yes is refused. An API key in the environment
would be used and billed instead of the plan, so whoever starts one checks `paid_key` first.
"""

import contextlib
import json
import os
import signal
import subprocess

from . import paths

MINUTES = {"finder": 45, "reader": 35, "reviewer": 25, "decider": 35, "second-opinion": 35, "quotes": 4, "weekly": 30}
SAME_JOB = {"second-opinion": "decider"}  # an agent that does the job in another one's file


def paid_key() -> str | None:
    """Why `claude -p` would bill an API account instead of using the plan, or None."""
    found = [k for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
             if os.environ.get(k)]
    return f"{', '.join(found)} is set, and Claude Code would bill that instead of your plan: remove it" if found else None


def job(agent: str | None) -> str:
    """The instructions of the agent whose job this one does, to put in its prompt. Left to open that file itself it could use a
    command the hook refuses (`cat`), and stop there. "" for an agent with a job of its own."""
    if agent not in SAME_JOB:
        return ""
    text = (paths.ROOT / ".claude" / "agents" / f"{SAME_JOB[agent]}.md").read_text(encoding="utf-8")
    text = text.split("\n---\n", 1)[1].strip()  # without the settings at the top
    return "\n\n# The job\n\n" + text.replace("fp decide <<", "fp decide --second <<")  # or its answers would count as the other one's


def claude(agent: str | None, prompt: str, minutes: float, session: str, extra: tuple[str, ...] = (), title: str = "") -> str | None:
    """Run one agent to its end, or stop it after `minutes`. Returns why it failed, or None."""
    return answer(agent, prompt, minutes, session, extra, title)[0]


def answer(agent: str | None, prompt: str, minutes: float, session: str, extra: tuple[str, ...] = (), title: str = "") -> tuple[str | None, str]:
    """(why it failed or None, what it said last). agent None: plain Claude with CLAUDE.md, for the weekly review. title: what
    Claude Code calls the session. A version that can't name one refuses to start, so then it's started without."""
    why, said = _start(agent, prompt, minutes, session, (*extra, "--name", title) if title else extra, bool(agent or extra))
    if title and "unknown option '--name'" in (why or ""):
        why, said = _start(agent, prompt, minutes, session, extra, bool(agent or extra))
    return why, said


def _start(agent: str | None, prompt: str, minutes: float, session: str, extra: tuple[str, ...], bare: bool) -> tuple[str | None, str]:
    env = dict(os.environ)
    if bare:  # an agent started this way would get CLAUDE.md, which its own file leaves out
        env.update(CLAUDE_CODE_DISABLE_CLAUDE_MDS="1", CLAUDE_CODE_DISABLE_AUTO_MEMORY="1")
    cmd = ["claude", "-p", prompt + job(agent), *(["--agent", agent] if agent else []), "--session-id", session, "--output-format", "json",
           "--permission-mode", "auto", "--permission-prompts", "none", *extra]
    try:
        p = subprocess.Popen(cmd, cwd=paths.ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", start_new_session=True)
    except OSError as e:
        return f"claude didn't start: {e}", ""
    try:
        out, err = p.communicate(timeout=minutes * 60)
    except subprocess.TimeoutExpired:
        _end(p)
        return f"stopped after {minutes:.0f} minutes", ""
    try:
        got = json.loads(out)
        got = got[-1] if isinstance(got, list) else got
        failed = got.get("is_error") or p.returncode
        said = str(got.get("result") or "")
        return ((said or got.get("subtype") or "it ended on an error")[:300] if failed else None), said
    except (ValueError, AttributeError, IndexError):
        return f"no answer ({(err or out or 'nothing printed').strip()[-300:]})", ""


def _end(p: subprocess.Popen) -> None:
    """Stop an agent and every command it started."""
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        with contextlib.suppress(OSError):
            os.killpg(p.pid, sig) if hasattr(os, "killpg") else p.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            p.communicate(timeout=10)
            return
