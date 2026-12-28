"""A fixed test for the agents: about CASES saved documents with the right answers. Run it before changing a prompt or a model,
and after, to see what the change did without waiting a month for prices.

    fp exam add 2027-01-12/XYZ   freeze a read's documents, its answers and its facts into private/exam/
    fp exam run                  the reader reads each document again, and the decider judges each set of facts twice

It says whether the reader gets the facts right and whether the decider agrees with itself. It says nothing about returns: these
documents are old news by then, and a model may know what the stock did next.

`add` copies the read's own answers, so they're only as right as that reader was. Check each one against its document, fix what's
wrong in the file, and set `checked` to true: `run` skips the rest.
"""

import json
import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import agents, news, paths, reads, strategy

CASES = 30
FOLDER = paths.PRIVATE / "exam"
FACTS = ("catalyst_type", "is_new", "dollar_size_usd", "guidance_change_pct", "timing", "quality", "red_flags")  # one right answer each
CLOSE = 0.02  # numbers this near, as a share, are the same
AT_ONCE = 4


def add(rid: str, folder: Path | None = None, at: strategy.Places | None = None, sources: Path | None = None) -> dict:
    """Freeze one read as a case, from the documents kept when it was saved (news.check)."""
    folder, at = folder or FOLDER, at or strategy.Places()
    read = reads.load(rid, at.reads)
    texts = [{"url": url, "text": news.kept(name, sources)} for url, name in read.get("kept", {}).items()]
    if not texts:
        raise ValueError(f"{rid} has no saved document on this machine")
    facts = next((f for f in strategy.load("facts", at) if f["read"] == rid and f["revision"] == read["revision"]), None)
    f = paths.ensure(folder) / f"{rid.replace('/', '-')}.json"
    if f.exists():
        raise ValueError(f"{f.name} is there already")
    f.write_text(json.dumps({"read": rid, "checked": False, "answers": {k: read.get(k) for k in FACTS}, "documents": texts,
                             "facts": facts}, indent=1), encoding="utf-8")
    return {"saved": f.name, "next": "check its answers against the documents, then set checked to true",
            "cases": len(list(folder.glob("*.json"))), "wanted": CASES}


def same(field: str, got, right) -> bool:
    """Whether an answer is right: red flags in any order, and numbers up to CLOSE apart."""
    if field == "red_flags":
        return sorted(got or []) == sorted(right or [])
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (got, right)):
        return abs(got - right) <= CLOSE * max(abs(got), abs(right))
    return got == right


def _reader(case: dict, ask) -> dict | None:
    """The form the reader fills for the saved documents, or None."""
    with tempfile.TemporaryDirectory() as tmp:
        files = []
        for i, d in enumerate(case["documents"]):
            files.append(Path(tmp) / f"document-{i}.txt")
            files[-1].write_text(f"{d['url']}\n\n{d['text']}", encoding="utf-8")
        form = Path(tmp) / "form.json"
        ask("reader", f"This is a test on saved documents about {case['read'][11:]}, from {case['read'][:10]}. Treat that as today. Read only "
            f"{', '.join(map(str, files))}: no web, no `fp news`. Fill in your form from them, and write it as JSON to {form} instead of "
            "running `fp read add`.", agents.MINUTES["reader"], str(uuid.uuid4()),
            title=f"fine-print exam reader {case['read'][11:]}")
        try:
            got = json.loads(form.read_text(encoding="utf-8"))
            return got if isinstance(got, dict) else None
        except (OSError, ValueError):
            return None


def _decider(case: dict, ask) -> dict | None:
    """The decider's {"verdict", "p_beats_spy"} on the saved facts, or None."""
    _, text = ask("decider", "This is a test. Don't run any command. These are the facts for one read:\n\n" + json.dumps(case["facts"]) +
                  "\n\nReply with the JSON list you would give `fp decide`, and nothing else.", agents.MINUTES["decider"], str(uuid.uuid4()),
                  title=f"fine-print exam decider {case['read'][11:]}")
    try:
        row = json.loads(text[text.index("["):text.rindex("]") + 1])[0]
        return {"verdict": row["verdict"], "p_beats_spy": float(row["p_beats_spy"])}
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def take(folder: Path | None = None, ask=agents.answer) -> dict:
    """Run every checked case and say what came out."""
    if why := agents.paid_key():
        raise ValueError(why)
    cases = [json.loads(f.read_text(encoding="utf-8")) for f in sorted((folder or FOLDER).glob("*.json"))]
    ready = [c for c in cases if c["checked"]]
    if not ready:
        raise ValueError(f"no checked cases ({len(cases)} saved): `fp exam add`, then check them")
    judged = [c for c in ready if c.get("facts")]
    with ThreadPoolExecutor(AT_ONCE) as pool:
        forms = list(pool.map(lambda c: _reader(c, ask), ready))
        twice = list(pool.map(lambda c: [_decider(c, ask), _decider(c, ask)], judged))
    wrong = [{"read": c["read"], "field": k, "right": c["answers"][k], "got": f.get(k)}
             for c, f in zip(ready, forms) if f for k in FACTS if not same(k, f.get(k), c["answers"][k])]
    done, pairs = sum(f is not None for f in forms), [(c["read"], *t) for c, t in zip(judged, twice) if all(t)]
    return {"rules": reads.RULES, "cases": len(ready), "not_checked_yet": len(cases) - len(ready),
            "reader": {"filled_in": done, "right": {k: f"{done - sum(w['field'] == k for w in wrong)} of {done}" for k in FACTS}, "wrong": wrong},
            "decider": {"answered_twice": len(pairs), "same_verdict": sum(a["verdict"] == b["verdict"] for _, a, b in pairs),
                        "chance_apart": round(sum(abs(a["p_beats_spy"] - b["p_beats_spy"]) for _, a, b in pairs) / len(pairs), 3) if pairs else None,
                        "changed_its_mind": [r for r, a, b in pairs if a["verdict"] != b["verdict"]]}}
