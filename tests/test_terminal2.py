"""Point-in-time metrics and contract checks for the original terminal."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from beagle import engine
from dashboard import server
from nakedk import analysis, trend
from research import audit_direction


class TrendTests(unittest.TestCase):
    def test_bull_bear_scores_are_mirrored_including_unsigned_adx(self):
        bull = dict(price=104, ema20=101, ema50=100, adx14=25, adx_slope=2,
                    pos20=.7, ret24h=2, ema_slope=.6)
        bear = dict(price=96, ema20=99, ema50=100, adx14=25, adx_slope=2,
                    pos20=.3, ret24h=-2, ema_slope=-.6)
        up = trend.trend_score(bull)
        down = trend.trend_score(bear)
        self.assertGreater(up["score"], 50)
        self.assertLess(down["score"], 50)
        self.assertAlmostEqual(up["score"] + down["score"], 100)
        self.assertNotEqual(trend.trend_score(bear, legacy=True)["score"], down["score"])

    def test_audit_accuracy_coverage_and_economic_outcome_are_separate(self):
        rows = [
            {"target": 1, "return_pct": .1, "ts": 0, "calls": {"chosen": 1}},
            {"target": -1, "return_pct": -.1, "ts": audit_direction.STEP, "calls": {"chosen": -1}},
            {"target": -1, "return_pct": 2, "ts": audit_direction.STEP * 2, "calls": {"chosen": 0}},
        ]
        result = audit_direction.metrics(rows, "chosen", 12)
        self.assertEqual(result["trades"], 2)
        self.assertEqual(result["coverage_pct"], 66.67)
        self.assertEqual(result["direction_accuracy_pct"], 100)
        self.assertEqual(result["mean_net_pct"], -.02)
        self.assertEqual(result["net_win_rate_pct"], 0)

    def test_audit_waits_for_next_open_and_requires_four_hourly_rows(self):
        step = audit_direction.STEP
        count = audit_direction.WARMUP
        base = [[i * step, 100, 105, 95, 100, 100] for i in range(count + 1)]
        hour = audit_direction.HOUR
        start = count * step
        observed = [[start + i * hour, 110, 120, 90, 115, 100] for i in range(4)]
        with patch.object(audit_direction, "features_from_klines", return_value={}) as features, \
                patch.object(audit_direction, "calls", return_value={"example": 1}):
            rows = audit_direction.observations("BTCUSDT", base, observed, {"skipped": 0})
            self.assertEqual(features.call_args.args[0][-1][0], start - step)
            self.assertEqual(rows[0]["ts"], start)
            self.assertAlmostEqual(rows[0]["return_pct"], 100 * (115 / 110 - 1))
            self.assertEqual(audit_direction.observations("BTCUSDT", base, observed[:-1], {"skipped": 0}), [])


class ChartTests(unittest.TestCase):
    def test_chart_interval_returns_geometry_without_pattern_writes(self):
        now = 144_000_000
        klines = [[i * 3_600_000, 100, 102, 97, 100, 42] for i in range(-40, 45)]
        with patch.object(analysis.time, "time", return_value=now / 1000), \
                patch.object(analysis, "klines", return_value=klines), \
                patch.object(analysis, "track_patterns") as write, \
                patch.object(analysis, "_pattern_states") as read:
            result = analysis.chart_interval("BTCUSDT", "1h")
        self.assertTrue(result["data"]["annotations"])
        self.assertEqual(result["data"]["candles"][-1]["t"] + 3_600_000, now)
        self.assertNotIn("plan", result)
        write.assert_not_called()
        read.assert_not_called()

    def test_chart_context_cache_is_independent_and_invalidated_by_settings(self):
        query = {"symbol": ["BTCUSDT"], "interval": ["1h"]}
        with patch.dict(server._chart_cache, clear=True), \
                patch.object(analysis, "chart_interval", side_effect=[
                    {"as_of": int(server.time.time() * 1000), "sample": "one"},
                    {"as_of": int(server.time.time() * 1000), "sample": "two"},
                ]) as builder:
            self.assertEqual(server.api_chart(query)["sample"], "one")
            self.assertEqual(server.api_chart(query)["sample"], "one")
            server._invalidate("BTCUSDT")
            self.assertEqual(server.api_chart(query)["sample"], "two")
            self.assertIn("error", server.api_chart({"symbol": ["BTCUSDT"], "interval": ["9h"]}))
            self.assertEqual(builder.call_count, 2)

    def test_price_change_marks_closed_session_approximation(self):
        step = 3_600_000
        rows = [[0, 100, 101, 99, 100, 1],
                [47 * step, 140, 145, 139, 142, 1],
                [48 * step, 142, 147, 140, 145, 1]]
        result = analysis._summary_24h(rows, 900, "1h")
        self.assertTrue(result["approximate"])
        self.assertEqual(result["start_at"], step)
        self.assertEqual(result["change24h"], 45)
        self.assertIsNone(analysis._summary_24h(rows[-2:], 900, "1h")["change24h"])

    def test_settings_does_not_report_success_on_failed_persistence(self):
        with TemporaryDirectory() as directory:
            root = Path(directory) / "settings.json"
            root.mkdir()
            with self.assertRaises(OSError):
                engine.save_settings({"trigger_seconds": 30}, os.fspath(root))
