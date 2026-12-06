"""Regression tests for causal price action discovery, execution and shadow."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from beagle import engine, pa_shadow, store
from dashboard import server
from nakedk.price_action import HOUR, STEP, WARMUP, Profile, context, load_protocol, select
from research.pa_execution import Market, _exit, run_book, summarize
from research.pa_walkforward import windows, weekly_delta


PROFILE = Profile("test", "Test", ("breakout",), 1, 1, 2, 3, .5)


def candle(time, o=100, h=101, low=99, close=100):
    return [time, o, h, low, close, 100]


def evidence(ts=0, price=100, atr=4):
    return {"ready": True, "as_of": ts, "price": price, "atr": atr,
            "setups": {"breakout": {"quality": 3, "side": "long", "level": 99, "checks": {}}}}


def book(hours, events, profile=PROFILE, **opts):
    start, end = 0, 4 * HOUR
    params = dict(risk_pct=.5, commission_bps=5, slip_bps=1, embargo_hours=1)
    return run_book(Market.build(hours, events), profile, start, end, **{**params, **opts})


class EvidenceTest(unittest.TestCase):
    def test_prior_range_excludes_the_signal_bar(self):
        rows = [candle((i - WARMUP) * STEP) for i in range(WARMUP)]
        rows[-1] = candle(-STEP, 100, 106, 99, 105.8)
        data = context(rows)
        self.assertEqual(data["range"], [99, 101])
        self.assertEqual(data["as_of"], 0)
        self.assertEqual(data["setups"]["breakout"]["side"], "long")
        self.assertEqual(data["setups"]["breakout"]["level"], 101)

    def test_gap_resets_the_warmup_and_conflict_is_an_abstention(self):
        rows = [candle(i * STEP) for i in range(WARMUP)]
        rows[20][0] += HOUR
        self.assertEqual(context(rows)["reason"], "gap")
        data = evidence()
        data["setups"]["failed_breakout"] = {**data["setups"]["breakout"], "side": "short"}
        profile = Profile("both", "Both", ("breakout", "failed_breakout"), 0, 1, 2, 3, .5)
        self.assertEqual(select(data, profile)["reason"], "conflict")

    def test_protocol_has_stable_hash_and_rejects_bad_configuration(self):
        rules, profiles, fingerprint = load_protocol()
        self.assertIn("legacy", profiles)
        self.assertEqual(len(fingerprint), 64)
        rules["profiles"][0]["hold_hours"] = 49
        with TemporaryDirectory() as temp:
            bad = Path(temp) / "custom.json"
            bad.write_text(json.dumps(rules))
            with self.assertRaisesRegex(ValueError, "bad profile"):
                load_protocol(bad)


class ExecutionTest(unittest.TestCase):
    def test_paid_entry_and_stop_first_reconcile_actual_risk(self):
        hours = [candle(0, 100, 110, 94), candle(HOUR), candle(2 * HOUR), candle(3 * HOUR)]
        trade = book(hours, {0: evidence()})["ledger"][0]
        self.assertEqual(trade["reason"], "double_touch")
        self.assertAlmostEqual(trade["net"], -trade["risk"])
        self.assertGreater(trade["entry"], 100)
        self.assertLess(trade["exit"], 96)
        self.assertAlmostEqual(trade["r"], -1)

    def test_next_open_gap_and_embargo_block_before_opening(self):
        hours = [candle(0, 109, 110, 108, 109), candle(HOUR), candle(2 * HOUR), candle(3 * HOUR)]
        result = book(hours, {0: evidence(), 3 * HOUR: evidence(3 * HOUR)})
        self.assertEqual(result["events"]["opening_gap"], 1)
        self.assertEqual(result["events"]["opportunities"], 1)
        self.assertFalse(result["ledger"])

    def test_target_gap_known_at_open_and_stop_gap_uses_open_price(self):
        self.assertEqual(_exit(1, 96, 108, candle(0, 109, 110, 95)), (108, "target_gap", 0))
        self.assertEqual(_exit(-1, 104, 92, candle(0, 112, 113, 111)), (112, "stop_gap", 0))

    def test_hourly_drawdown_includes_open_risk_and_no_duplicate_positions(self):
        hours = [candle(0, 100, 101, 97, 97), candle(HOUR, 97, 103, 97, 102),
                 candle(2 * HOUR, 102, 107, 102, 107), candle(3 * HOUR)]
        response = book(hours, {0: evidence(), HOUR: evidence(HOUR)})
        self.assertEqual(response["events"]["occupied"], 1)
        self.assertEqual(len(response["ledger"]), 1)
        result, _ = summarize({"BTC": response})
        self.assertGreater(result["return_pct"], 0)
        self.assertGreater(result["drawdown_pct"], 0)

    def test_folds_do_not_repeat_held_out_time_and_small_pair_reports_no_ci(self):
        rules, _, _ = load_protocol()
        folds = list(windows(0, 800 * 24 * HOUR, rules["walk_forward"]))
        self.assertGreater(len(folds), 1)
        self.assertEqual(folds[0][-1], folds[1][-2])
        self.assertIsNone(weekly_delta([(0, 1), (HOUR, 1.1)], [(0, 1), (HOUR, 1.2)]))


class ShadowTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = str(Path(temp.name) / "beagle.db")
        store.init(self.db)

    def payload(self, signal, history=None):
        return {"candles": history or [{"t": signal - STEP, "c": 100}],
                "price_action": {"ready": True, "as_of": signal, "profiles": {
                    "structure": {"side": "long", "setup": "pullback"},
                    "legacy": {"reason": "neutral"},
                }}}

    def test_concurrent_writes_and_exact_target_settlement(self):
        def record(_):
            return pa_shadow.observe(self.db, "BTCUSDT", self.payload(STEP),
                                     "structure", "digest", 1, STEP + 100)

        with ThreadPoolExecutor(max_workers=6) as pool:
            result = list(pool.map(record, range(10)))
        self.assertEqual(sum(result), 1)
        self.assertEqual(pa_shadow.report(self.db)["rows"][0]["status"], "pending")
        mixed = self.payload(STEP, [{"t": 0, "c": 100}, {"t": STEP, "c": 104}])
        pa_shadow.observe(self.db, "BTCUSDT", mixed, "structure", "digest", 1, STEP + HOUR)
        self.assertEqual(pa_shadow.report(self.db)["rows"][0]["status"], "pending")
        pa_shadow.observe(self.db, "BTCUSDT", self.payload(2 * STEP, [
            {"t": 0, "c": 100}, {"t": STEP, "c": 104}
        ]), "legacy", "digest", 1, 2 * STEP + 100)
        lookup = {row["profile"]: row for row in pa_shadow.report(self.db)["rows"]}
        self.assertEqual(lookup["structure"]["status"], "hit")
        self.assertEqual(lookup["structure"]["target_price"], 104)
        self.assertEqual(lookup["legacy"]["status"], "abstained")
        self.assertFalse(store.open_plans(self.db))
        self.assertFalse(store.outbox_pending(self.db))

    def test_late_record_and_missing_target_do_not_create_hindsight_hits(self):
        self.assertFalse(pa_shadow.observe(self.db, "BTCUSDT", self.payload(STEP),
                                          "structure", "d", 1, STEP + HOUR + 1))
        self.assertTrue(pa_shadow.observe(self.db, "BTCUSDT", self.payload(STEP),
                                         "structure", "d", 1, STEP + 1))
        pa_shadow.observe(self.db, "BTCUSDT", self.payload(3 * STEP, [
            {"t": 0, "c": 100}, {"t": 2 * STEP, "c": 105}
        ]), "legacy", "d", 1, 3 * STEP)
        observations = pa_shadow.report(self.db, "BTCUSDT")["rows"]
        self.assertIn("missing", [row["status"] for row in observations])
        self.assertNotIn("hit", [row["status"] for row in observations])

    def test_shipped_ledger_hash_matches_and_filters_fold(self):
        response = server.api_walk_ledger({"fold": ["4"], "book": ["selected"]})
        self.assertNotIn("error", response)
        self.assertEqual(len(response["rows"]), 65)
        self.assertEqual(len(response["metadata"]["sha256"]), 64)
        self.assertTrue(all(row["fold"] == 4 and row["book"] == "selected" for row in response["rows"]))
        self.assertIn("error", server.api_walk_ledger({"fold": ["../secret"]}))

    def test_server_keeps_shadow_optional_and_report_read_only(self):
        with patch.object(server, "DB", self.db), patch.object(engine, "load_settings", return_value={"pa_shadow_profile": "off"}):
            result = server.api_price_action({"symbol": ["BTCUSDT"]})
        self.assertEqual(result["profile"], "off")
        self.assertEqual(result["rows"], [])
        self.assertIn("stop_atr", result["profiles"][0])
        self.assertEqual(engine._sanitise({**engine.DEFAULTS, "pa_shadow_profile": "invalid"})["pa_shadow_profile"], "off")
