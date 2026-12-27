"""Where everything lives. The public repo holds the code and the playbook; everything personal lives in
private/, a separate git repo cloned inside this one (and ignored by it). `fp init` creates it.

private/
    CLAUDE.md          your account notes, timezone and schedule, why each symbol is blocked
    guardrails.toml    your limits and blocked symbols (the hook reads these)
    README.md          your track record (`fp record --readme`)
    reads/             catalyst reads, one per ticker per day (`fp read add`)
    notes/             weekly reviews
    logs/              journal.jsonl, wash_sales.jsonl, graveyard.jsonl; what each agent answered (finds, facts,
                       decisions, reviews), what code refused, the account's days, and what every stock did next
                       (followed); and the logs of the strategies dropped on 2026-12-26
    state/             plans.json, ledger.jsonl, session.lock, paper_account.json (synced); account.json and
                       site_sent.json (local only)
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "templates" / "private"
PRIVATE = ROOT / "private"

GUARDRAILS = PRIVATE / "guardrails.toml"
README = PRIVATE / "README.md"
NOTES = PRIVATE / "notes"
READS = PRIVATE / "reads"
LOGS = PRIVATE / "logs"
STATE = PRIVATE / "state"


def ready(path: Path) -> bool:
    """Whether path can be written: anywhere outside private/, and inside it once `fp init` has made it."""
    return not path.is_relative_to(PRIVATE) or PRIVATE.is_dir()


def ensure(folder: Path) -> Path:
    """Create folder to write into. Inside private/, only once `fp init` has made private/ itself."""
    if not ready(folder):
        raise FileNotFoundError("private/ isn't set up; run `uv run fp init` (see README)")
    folder.mkdir(parents=True, exist_ok=True)
    return folder
