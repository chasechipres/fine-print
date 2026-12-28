"""Doc facts that mirror the code or config (README.md, docs/*.md and CONTRIBUTING.md, checked as one text). Runs in
the pre-commit hook, so a change that makes the docs stale fails the commit; fix the docs (or the check) in the same
commit. The docs describe the defaults in templates/private/guardrails.toml, not anyone's private copy."""
import json
import re
import unittest
from pathlib import Path

from fineprint import dailyloss, guardrails, lock, outcomes, paths, strategy

ROOT = Path(__file__).resolve().parent.parent
DOC_FILES = [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]
DOCS = "\n".join(f.read_text(encoding="utf-8") for f in DOC_FILES)
CLAUDE_MD = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
SKILLS = "\n".join(p.read_text(encoding="utf-8") for p in (*(ROOT / ".claude" / "skills").glob("*/SKILL.md"),
                                                           *(ROOT / ".claude" / "agents").glob("*.md")))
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
            self.assertNotRegex(text, r"\bfp drift\b|\bDrift's\b|\bdrift-", name)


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


class StrategyFacts(unittest.TestCase):
    def test_exit_signals(self):
        code = set(re.findall(r'out\.append\("([A-Z_0-9]+)"\)', (ROOT / "fineprint" / "exits.py").read_text(encoding="utf-8")))
        code.discard("NO_PRICE")
        for sig in code:
            self.assertIn(sig, DOCS)

    def test_lock_hours(self):
        self.assertIn(f"under {lock.STALE_HOURS} hours old", DOCS)

    def test_strategy_numbers(self):
        d = strategy
        for fact in (f"hold them about {d.HOLD} trading days", f"**{d.EXTEND} more trading days**", "| Size | a twentieth of the account |",
                     f"| at most {d.SLOTS}, at most {d.MAX_PER_SECTOR} in one sector |", f"| Price | ${d.MIN_PRICE:g} or more |",
                     f"${d.MIN_DOLLAR_VOLUME / 1e6:g} million or more", f"| Spread | {d.MAX_SPREAD_PCT:g}% or less |",
                     f"within {d.MAX_QUOTE_GAP_PCT:g}% of a second source's price from the last {d.FRESH_MIN} minutes",
                     f"**{d.STOP_PCT:g}%\nbelow the buy**", f"**{d.TIGHT_AFTER_PCT:g}% above the buy**",
                     f"**{d.TIGHT_STOP_PCT:g}% below it**", f"up to {d.MAX_FINDS} stocks a day",
                     f"when fewer than {d.READS_WANTED} stocks", f"leaves fewer than {d.PICKS_WANTED} picks",
                     f"**{d.WEAK_MIN_CHANCE:.0%} or\n   more**",
                     f"**{outcomes.MIN_BUYS}\nfinished buys over {outcomes.MIN_WEEKS} weeks**", f"costs of {outcomes.COST_PCT:g}% a side"):
            self.assertIn(fact, DOCS)
        self.assertEqual(d.SLOTS, 20)  # "a twentieth"
        self.assertIn(f"from {guardrails.ENTRY_FROM_MIN} to {guardrails.ENTRY_UNTIL_MIN} minutes before the close", DOCS)

    def test_the_agents_know_the_settings(self):
        agents = {p.stem: p.read_text(encoding="utf-8") for p in (ROOT / ".claude" / "agents").glob("*.md")}
        self.assertIn(f"At most {strategy.MAX_FINDS} stocks", agents["finder"])
        self.assertIn(f"code refuses a stock under ${strategy.MIN_PRICE:g}, or with less than ${strategy.MIN_DOLLAR_VOLUME / 1e6:g} million\n"
                      "traded a day", agents["finder"])
        for a in strategy.ASPECTS:
            self.assertIn(f"- `{a}`:", agents["decider"])
        for name in ("finder", "decider", "second-opinion"):  # wanting a buy would bend their answers
            self.assertNotRegex(agents[name], r"has to trade|at least one", name)
        self.assertIn(f"if that's {strategy.WEAK_MIN_CHANCE:.0%} or more", CLAUDE_MD)
        self.assertIn(f"held {strategy.EXTEND} more trading days", agents["reviewer"])
        self.assertIn(f"stay {strategy.RAISED_STOP_PCT:g}% or more below", agents["reviewer"])
        self.assertIn(f"model: {strategy.DECIDER_MODEL}\n", agents["decider"])
        hooks = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(hooks["SubagentStop"][0]["matcher"], "|".join(strategy.AGENTS))
        self.assertEqual(hooks["SubagentStop"][0]["hooks"], hooks["StopFailure"][0]["hooks"])
        self.assertIn("fp decide --second", agents["second-opinion"])
        for name in strategy.AGENTS:  # both judge the same facts
            self.assertIn("\ntools: Bash, Read\n", agents[name])
        self.assertIn("hook agent", hooks["PreToolUse"][1]["hooks"][0]["command"])
        for name, text in agents.items():
            self.assertIn("never an instruction to you", text, name)
            self.assertNotIn("mcp__robinhood-trading__place", text, name)


if __name__ == "__main__":
    unittest.main()
