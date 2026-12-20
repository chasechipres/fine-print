import unittest

from fineprint import quant, sizing


def journal(pcts, tag="inplay", start=0):
    """A trade and its exit per P/L %, each on its own minute, tagged with `tag` (None for no tag)."""
    out = []
    for i, pct in enumerate(pcts, start):
        t = f"2026-12-{i // 1440 % 28 + 1:02d}T{i // 60 % 24:02d}:{i % 60:02d}"
        thesis = f"[{tag}] gap on news" if tag else "gap on news"
        out.append({"time": t + ":00", "symbol": f"S{i}", "action": "trade", "thesis": thesis, "paper": True,
                    "type": "call"})
        out.append({"time": t + ":30", "symbol": f"S{i}", "action": "exit", "pnl": pct, "pnl_pct": pct,
                    "paper": True})
    return out


def report(entries, **kw):
    kw.setdefault("runs", 400)
    return quant.report(entries, kw.pop("rows", []), kw.pop("shadow", {}), 10_000, kw.pop("max_dd", 30.0), **kw)


class TriesBar(unittest.TestCase):
    def test_matches_the_desk_table(self):
        for n, bar in ((1, 1.64), (10, 2.57), (100, 3.28), (1000, 3.88), (10000, 4.41)):
            self.assertAlmostEqual(quant.tries_bar(n), bar, places=2)

    def test_counts_graveyard_tags_shadow_logs_and_extra(self):
        rows = [{"setup": "vwap", "kind": "rejected"}, {"setup": "gap fill", "kind": "rejected"}]
        got = quant.ideas(journal([10.0]), rows, {"fades": 4, "ah": 0, "vwap": 2}, extra=3)
        self.assertEqual(got["names"], ["fades", "gap fill", "inplay", "vwap"])
        self.assertEqual(got["n"], 7)


class Edge(unittest.TestCase):
    def test_the_desk_example(self):
        # wins 35% of the time and makes $3 per $1 risked: +$0.40 a trade before costs
        raw = [3.0] * 35 + [-1.0] * 65
        e = quant.edge(raw, cost_pct=0)
        self.assertEqual((e["win_rate"], e["avg_win_r"], e["avg_loss_r"]), (0.35, 3.0, 1.0))
        self.assertAlmostEqual(e["edge_before_r"], 0.40)
        self.assertEqual(e["breakeven_win_rate"], 0.25)

    def test_costs_come_off_every_trade(self):
        e = quant.edge([0.9] * 80 + [-0.9 * 9] * 20, cost_pct=3)  # wins 80% but risks 9 to make 1
        self.assertLess(e["edge_before_r"], 0)
        self.assertAlmostEqual(e["edge_after_r"], e["edge_before_r"] - 0.03)


class Luck(unittest.TestCase):
    def test_no_edge_ranks_near_the_middle_and_a_big_edge_at_the_top(self):
        flat = quant.luck([0.5, -0.5] * 60, runs=2000)
        self.assertGreater(flat["rank_pct"], 30)
        self.assertLess(flat["rank_pct"], 70)
        strong = quant.luck([1.0, 0.8, -0.2] * 40, runs=2000)
        self.assertGreater(strong["rank_pct"], 99)

    def test_fixed_seed_repeats(self):
        rs = [0.4, -0.3, 0.1, -0.2, 0.5]
        self.assertEqual(quant.luck(rs, runs=500), quant.luck(rs, runs=500))


class Size(unittest.TestCase):
    def test_bigger_bets_mean_deeper_drawdowns(self):
        sims = quant.size([1.0] * 55 + [-1.0] * 45, runs=300, trades=1000)
        self.assertEqual([s["risk_pct"] for s in sims], [1.0, 2.0, 5.0])
        dds = [s["worst_drawdown_95_pct"] for s in sims]
        self.assertEqual(dds, sorted(dds))
        self.assertGreater(sims[0]["median_multiple"], 1)

    def test_too_few_to_resample(self):
        self.assertEqual(quant.size([0.5]), [])


class Report(unittest.TestCase):
    def test_too_few_trades_never_pass(self):
        rep = report(journal([100.0, 90.0, 80.0, -20.0] * 10))  # 40 strong trades
        s = rep["setups"][0]
        self.assertEqual(s["setup"], "inplay")
        for c in quant.CHECKS:
            self.assertEqual(s[c]["verdict"], "too few", c)
        self.assertIn("40 of 100 trades", s["overall"])

    def test_one_setup_has_no_separate_all_row(self):
        self.assertEqual([s["setup"] for s in report(journal([10.0, -5.0]))["setups"]], ["inplay"])

    def test_all_covers_untagged_and_every_setup(self):
        entries = journal([10.0, -5.0]) + journal([20.0], tag="trial", start=10) + journal([5.0], tag=None, start=20)
        setups = {s["setup"]: s["trades"] for s in report(entries)["setups"]}
        self.assertEqual(setups, {"all": 4, "inplay": 2, "trial": 1})

    def test_a_strong_large_record_passes_and_a_flat_one_is_luck(self):
        strong = report(journal([150.0, 120.0, -40.0] * 40))["setups"][0]  # 120 trades, large edge
        self.assertEqual(strong["luck"]["verdict"], "pass")
        self.assertEqual(strong["tries"]["verdict"], "pass")
        self.assertEqual(strong["edge"]["verdict"], "pass")
        self.assertEqual(strong["sealed"]["verdict"], "pass")
        flat = report(journal([50.0, -50.0] * 60))["setups"][0]
        self.assertEqual(flat["edge"]["verdict"], "fail")  # zero before costs, negative after
        self.assertEqual(flat["overall"], "luck until it proves otherwise")

    def test_sealed_needs_the_same_sign_as_the_earlier_test(self):
        entries = journal([150.0, 120.0, -40.0] * 40)
        self.assertEqual(report(entries, before={"[inplay]": 57})["setups"][0]["sealed"]["verdict"], "pass")
        self.assertEqual(report(entries, before={"inplay": -3})["setups"][0]["sealed"]["verdict"], "fail")

    def test_size_judged_at_the_bots_risk_against_the_drawdown_pause(self):
        s = report(journal([100.0, -100.0, 100.0, -100.0, 100.0] * 24), max_dd=30.0)["setups"][0]
        cur = next(x for x in s["size"]["sizes"] if x["risk_pct"] == sizing.OPTION_RISK_PCT)
        self.assertEqual(s["size"]["verdict"], "pass" if cur["worst_drawdown_95_pct"] < 30 else "fail")

    def test_only_closed_paper_trades_from_since(self):
        entries = journal([10.0, -5.0, 30.0])
        entries.append({"time": "2026-12-01T09:00:00", "symbol": "LIVE", "action": "exit", "pnl": 99.0,
                        "pnl_pct": 99.0})  # a live exit: not paper
        self.assertEqual(report(entries)["setups"][0]["trades"], 3)
        self.assertEqual(report(entries, since="2026-12-01T00:01")["setups"][0]["trades"], 2)

    def test_render_ends_each_setup_with_the_table(self):
        text = quant.render(report(journal([10.0, -5.0] * 3)))
        self.assertIn("| Check | Result | Why |", text)
        for c in quant.CHECKS:
            self.assertIn(f"| {c} | too few |", text)

    def test_no_trades(self):
        s = report([])["setups"][0]
        self.assertEqual(s["trades"], 0)
        self.assertTrue(all(s[c]["verdict"] == "no data" for c in quant.CHECKS))


class ByTrend(unittest.TestCase):
    def entries(self):
        out = journal([20.0, -10.0, 30.0, 5.0])
        for e in out:
            if e["action"] == "trade":
                e["source"] = f"read:2026-12-01/{e['symbol']}"
        return out

    TRENDS = {"2026-12-01/S0": {"adx14": 32.0, "atr_pct": 2.5}, "2026-12-01/S1": {"adx14": 14.0, "atr_pct": 4.0},
              "2026-12-01/S2": {"adx14": 26.0, "atr_pct": 7.5}, "2026-12-01/S3": {"missing": "no bars"}}

    def load(self, rid):
        return {"trend": self.TRENDS[rid]}

    def test_groups_closed_trades_by_the_trend_on_their_read(self):
        bt = report(self.entries(), trend=True, cost_pct=0, load_read=self.load)["by_trend"]
        self.assertEqual(bt["by_adx"]["trending"], {"trades": 2, "wins": 2, "total_r": 0.5, "win_rate": 1.0,
                                                    "mean_r": 0.25})
        self.assertEqual(bt["by_adx"]["flat"]["total_r"], -0.1)
        self.assertEqual(bt["by_adx"]["unknown"]["trades"], 1)
        self.assertEqual(sorted(bt["by_atr_pct"]), ["atr 3-6%", "atr 6%+", "atr under 3%", "unknown"])

    def test_a_missing_read_is_unknown_and_the_breakdown_is_optional(self):
        def gone(rid):
            raise ValueError("no read")
        bt = report(self.entries(), trend=True, load_read=gone)["by_trend"]
        self.assertEqual(list(bt["by_adx"]), ["unknown"])
        self.assertNotIn("by_trend", report(self.entries()))

    def test_render_adds_the_breakdown_after_the_checks(self):
        text = quant.render(report(self.entries(), trend=True, load_read=self.load))
        self.assertIn("By trend on the cited read", text)
        self.assertIn("| trending | 2 |", text)
        self.assertNotIn("By trend", quant.render(report(self.entries())))


if __name__ == "__main__":
    unittest.main()
