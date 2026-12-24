"""Doc facts that mirror the code or config (README.md, docs/*.md and CONTRIBUTING.md, checked as one text). Runs in
the pre-commit hook, so a change that makes the docs stale fails the commit; fix the docs (or the check) in the same
commit. The docs describe the defaults in templates/private/guardrails.toml, not anyone's private copy."""
import json
import re
import unittest
from pathlib import Path

from fineprint import dailyloss, exits, gate, guardrails, leveraged, lock, paths, sizing

ROOT = Path(__file__).resolve().parent.parent
DOC_FILES = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]
DOCS = "\n".join(f.read_text(encoding="utf-8") for f in DOC_FILES)
CLAUDE_MD = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
SKILLS = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / ".claude" / "skills").glob("*/SKILL.md"))
COMMAND = re.compile(r"\bfp (\w+)")


def table_row(label: str) -> str:
    m = re.search(rf"^\| {re.escape(label)} \|(.*)\|$", DOCS, re.M)
    if not m:
        raise AssertionError(f"docs limits table has no '{label}' row")
    return m.group(1)


def subcommands() -> set[str]:
    return set(re.findall(r'sub\.add_parser\("(\w+)"', (ROOT / "fineprint" / "__init__.py").read_text(encoding="utf-8")))


TEMPLATE_GUARDRAILS = guardrails.load(paths.TEMPLATE / "guardrails.toml")


class LimitsTable(unittest.TestCase):
    lim = TEMPLATE_GUARDRAILS["limits"]

    def assertPct(self, label, pct, before="≤ "):
        self.assertIn(f"{before}{pct:g}%", table_row(label), f"'{label}' row should say {before}{pct:g}%")

    def test_stock_order(self):
        self.assertPct("Stock order", self.lim["max_order_pct"])

    def test_options(self):
        self.assertPct("Options", self.lim["max_option_premium_pct"])
        self.assertIn(f"≥ {self.lim['min_option_dte']} days to expiry", table_row("Options"))

    def test_per_day(self):
        row = table_row("Per day")
        self.assertIn(f"≤ {self.lim['max_new_positions_per_day']} new positions", row)
        self.assertIn(f"≤ {self.lim['max_daily_deployed_pct']:g}% of the account deployed", row)

    def test_daily_loss(self):
        self.assertPct("Daily loss stop", self.lim["max_daily_loss_pct"], before="")

    def test_drawdown(self):
        pct = self.lim.get("max_drawdown_pct", dailyloss.DEFAULT_DRAWDOWN_PCT)
        self.assertPct("Drawdown pause", pct, before="")

    def test_blocked_symbols(self):
        listed = set(re.findall(r"\b[A-Z]{2,5}\b", table_row("Blocked both ways")))
        configured = {s for b in TEMPLATE_GUARDRAILS.get("blocked", []) for s in b["symbols"]}
        self.assertEqual(listed, configured)


class CommandsExist(unittest.TestCase):
    def test_docs_commands(self):
        self.assertEqual(set(COMMAND.findall(DOCS)) - subcommands(), set())

    def test_claude_md_commands(self):
        self.assertEqual(set(COMMAND.findall(CLAUDE_MD)) - subcommands(), set())

    def test_skills_commands(self):
        self.assertEqual(set(COMMAND.findall(SKILLS)) - subcommands(), set())

    def test_no_old_names(self):
        for name, text in (("docs", DOCS), ("CLAUDE.md", CLAUDE_MD), ("skills", SKILLS)):
            self.assertNotIn("rhgex", text, name)


class RepoLayout(unittest.TestCase):
    def test_every_module_listed(self):
        tree = DOCS.split("## Repo layout", 1)[1].split("```", 2)[1]
        listed = set(re.findall(r"([a-z_]+\.py)\b", tree.split("fineprint/", 1)[1].split("templates/", 1)[0]))
        actual = {p.name for p in (ROOT / "fineprint").glob("*.py")} - {"__main__.py"}
        self.assertEqual(listed, actual)

    def test_permission_lists_match(self):
        perms = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]
        deny, ask = perms["deny"], perms.get("ask", [])
        denied = re.search(r"Claude can't edit `([^`]+)`: it's on its deny list", DOCS)
        self.assertIsNotNone(denied, "docs should say what Claude can't edit")
        self.assertTrue(any(f"Edit(./{denied.group(1)}" in d for d in deny), f"{denied.group(1)} isn't denied")
        asks = re.search(r"Editing the hook\s+code \(([^)]*)\), your limits\s+\(`([^`]+)`\) or `([^`]+)` asks you first",
                         DOCS)
        self.assertIsNotNone(asks, "docs should say Claude asks before editing the hook code, limits and settings")
        hook_files = {Path(f).name for f in re.findall(r"`([\w./]+\.py)`", asks.group(1))}
        asked_code = {Path(m).name for a in ask for m in re.findall(r"Edit\(\./fineprint/([\w.]+)\)", a)}
        self.assertEqual(hook_files, asked_code)
        for path in [f"fineprint/{f}" for f in hook_files] + [asks.group(2), asks.group(3)]:
            self.assertIn(f"Edit(./{path})", ask)
            self.assertFalse(any(path in d for d in deny), f"{path} is on the ask list, not deny")

    def test_hook_commands_run_the_package(self):
        hooks = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
        for stage, event in (("pre", "PreToolUse"), ("post", "PostToolUse")):
            self.assertIn(f"-m fineprint hook {stage}", hooks[event][0]["hooks"][0]["command"])


class ExitAndSizingFacts(unittest.TestCase):
    def test_exit_signals(self):
        code = set(re.findall(r'out\.append\("([A-Z_0-9]+)"\)', (ROOT / "fineprint" / "exits.py").read_text(encoding="utf-8")))
        code.discard("NO_PRICE")
        for sig in code:
            self.assertIn(sig, DOCS)

    def test_expiry_days(self):
        words = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five"}
        self.assertIn(f"closes options {words[exits.EXPIRY_EXIT_DAYS]} days before expiry", DOCS)

    def test_risk_per_trade(self):
        self.assertIn(f"**{sizing.OPTION_RISK_PCT:g}% of the account**", DOCS)  # the docs size options, not shares

    def test_time_stops(self):
        self.assertIn(f"{exits.SHARE_TIME_STOP_DAYS}-trading-day time stop ({leveraged.TIME_STOP_DAYS} for", DOCS)

    def test_lock_hours(self):
        self.assertIn(f"under {lock.STALE_HOURS} hours old", DOCS)

    def test_strategy_numbers(self):
        self.assertIn(f"target at {gate.TARGET_R:g}R", DOCS)
        self.assertIn(f"triggered by {gate.ENTRY_CUTOFF} ET", DOCS)
        self.assertIn(f"first {gate.ORB_MINUTES} minutes", DOCS)
        self.assertIn(f"materiality is at least {gate.MIN_MATERIALITY}", DOCS)
        self.assertIn(f"confidence at least {gate.MIN_CONFIDENCE:g}", DOCS)
        self.assertIn(f"gapped up at least {gate.MIN_GAP_PCT:g}%", DOCS)


if __name__ == "__main__":
    unittest.main()
