from fineprint import guardrails, paths

_load = guardrails.load
_now_et = guardrails.now_et


def template_guardrails(path=None) -> dict:
    """The template's limits, so hook tests never depend on anyone's private/guardrails.toml."""
    return _load(paths.TEMPLATE / "guardrails.toml")


from fineprint import paper  # noqa: E402

# Tests never see the owner's paper account: with it active, the hook would refuse every real order.
paper.PAPER = paths.ROOT / "tests" / "no-such-paper.json"

# Tests run at any hour: order tests see a Tuesday at 9:40 ET, inside the trading window. Window tests pass `now`.
from datetime import datetime  # noqa: E402

IN_WINDOW = datetime(2026, 12, 8, 9, 40, tzinfo=guardrails.ET)
guardrails.now_et = lambda: IN_WINDOW
