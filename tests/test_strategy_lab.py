import copy
import unittest

from nakedk import chart_archive, strategy_lab as lab
from nakedk.bars import INTERVAL_MS


class StrategyTests(unittest.TestCase):
    def test_confirmation_markers_have_prefix_invariance(self):
        rows = chart_archive.archive("BTCUSDT", "5m")[:400]
        at = rows[-18][0]
        before = lab.chart_marks(rows[:-17])
        full = lab.chart_marks(rows)
        overlap = {m["t"]: m for m in full if m["t"] <= at}
        expected = {m["t"]: m for m in before if m["t"] in overlap}
        self.assertTrue(overlap)
        self.assertEqual(overlap, expected)
        existing = lab.chart_marks(rows[:-17])
        changed = rows[:-17] + [(ts, o, h * 2, low / 2, c, v * 4) for ts, o, h, low, c, v in rows[-17:]]
        partial = {m["t"]: m for m in lab.chart_marks(changed) if m["t"] <= at}
        self.assertTrue(all(partial[m["t"]] == m for m in existing if m["t"] in partial))

    def test_invalid_rule_is_rejected(self):
        spec = copy.deepcopy(lab.EXAMPLES["structure"])
        for field in ("__class__", "[close+1]", "future_return"):
            spec["long"][0][0] = field
            with self.assertRaises(ValueError):
                lab.validate(spec)
        spec["long"][0] = ["bos", "==", True]
        with self.assertRaises(ValueError):
            lab.validate(spec)
        spec["long"][0] = ["bos", "==", 1]
        spec["exit"]["hold_minutes"] = 30.5
        with self.assertRaises(ValueError):
            lab.validate(spec)

    def test_strategy_uses_next_minute_costs_and_separate_periods(self):
        report = lab.run("ETHUSDT", "5m", lab.EXAMPLES["reclaim"])
        self.assertGreater(report["periods"]["first"]["trades"], 20)
        self.assertGreater(report["periods"]["later"]["trades"], 20)
        for key in ("first", "later"):
            rows = report["periods"][key]["ledger"]
            for t in rows:
                self.assertEqual(t["signal_at"] % INTERVAL_MS["5m"], 0)
                self.assertEqual(t["entry_at"] - t["signal_at"], 60_000)
                self.assertGreaterEqual(t["exit_at"], t["entry_at"])
                self.assertTrue(t["evidence"]["reclaim"])
                self.assertEqual(t["signal_at"] < report["split"], key == "first")
                if key == "first":
                    self.assertLessEqual(t["exit_at"], report["split"])
            self.assertTrue(all(a["exit_at"] <= b["signal_at"] for a,b in zip(rows, rows[1:])))
        free = copy.deepcopy(lab.EXAMPLES["reclaim"])
        free["exit"]["cost_bps"] = 0
        baseline = lab.run("ETHUSDT", "5m", free)
        assert baseline["periods"]["later"]["mean_net_bps"] > report["periods"]["later"]["mean_net_bps"]

    def test_simultaneous_long_short_are_counted_no_fills(self):
        spec = {"name":"冲突测试", "long":[["rsi",">=",0]], "short":[["rsi",">=",0]],
                "exit":{"atr_stop":1,"target_r":2,"hold_minutes":30,"cost_bps":12}}
        report = lab.run("BTCUSDT", "30m", spec)
        self.assertEqual(report["periods"]["later"]["trades"], 0)
        self.assertGreater(report["periods"]["later"]["conflicts"], 100)
