import concurrent.futures
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from beagle import decision, store, push
from beagle.decision_worker import Monitor
from nakedk import chart_archive, decision_rules as r

M = r.MINUTE
BASE = 28_500_000 * M


def flat(end, size=480):
    return [(end - (size - i) * M, 100., 100.08, 99.92, 100., 100.) for i in range(size)]


def evidence(when=BASE, kind="shock", side=1):
    facts = {"change_bps": 60., "threshold_bps": 30., "volume_ratio": 1.9}
    if kind == "breakout":
        facts = {"level": 99., "buffer": .1}
    return {"version": r.VERSION, "closed_at": when, "price": 100., "risk_distance": 1.,
            "regime_15m": "range", "context_4h": {"regime": "up", "closed_at": when},
            "events": [{"kind": kind, "minutes": 1, "side": side, "facts": facts}]}


class RuleTests(unittest.TestCase):
    def test_closed_only_and_revision(self):
        data = flat(BASE)
        hidden = (BASE, 100., 200., 99., 200., 1_000)
        self.assertEqual(r.observe(data, BASE), r.observe(data + [hidden], BASE))
        self.assertEqual(r.market_bars([hidden], M, BASE), [])
        self.assertEqual(len(r.market_bars([hidden, hidden], M, BASE + M)), 1)
        with self.assertRaises(ValueError):
            r.market_bars([hidden, (BASE, 100., 120., 99., 120., 900)], M, BASE + M)

    def test_detect_shock_and_suppress_on_gap(self):
        data = flat(BASE + M)
        data[-1] = (BASE, 100., 102., 99.9, 101., 400.)
        got = r.observe(data, BASE + M)
        self.assertEqual(got["events"][0]["kind"], "shock")
        self.assertIsNone(r.observe(data[:211] + data[212:], BASE + M))
        self.assertEqual(len(r.aggregate(data[:1] + data[2:5], 5)), 0)

    def test_fail_closed_and_double_touch(self):
        after = [(BASE + i*M, 100., 100.1, 99.9, 100., 1.) for i in range(1, 31)]
        after[0] = (BASE + M, 100., 102., 98., 100., 1.)
        snap = evidence()
        self.assertEqual(r.evaluate(snap, BASE + 3_000, after, BASE + 30*M)["status"], "pending")
        result = r.evaluate(snap, BASE + 3_000, after, BASE + 31*M)
        self.assertEqual(result["entry_at"], BASE + M)
        self.assertEqual(result["reason"], "double_touch_stop")
        self.assertLess(result["net_r"], -1)
        self.assertEqual(r.evaluate(snap, BASE + 3_000, after[1:], BASE + 31*M)["status"], "data_gap")
        snap["events"].append(evidence(side=-1)["events"][0])
        self.assertEqual(r.evaluate(snap, BASE, [], BASE)["status"], "conflict")

    def test_replay_end_is_causal_and_pure(self):
        stamp = chart_archive.catalog("BTCUSDT", "5m")["first"] + 200 * 5*M
        with patch("nakedk.analysis.klines", side_effect=AssertionError("must stay offline")), \
             patch("nakedk.analysis.track_patterns", side_effect=AssertionError("no state write")):
            frame = chart_archive.frame("BTCUSDT", "5m", stamp)
            following = chart_archive.frame("BTCUSDT", "5m", stamp + 5*M)
        self.assertEqual(frame["data"]["candles"][-1]["t"], stamp - 5*M)
        self.assertEqual(frame["data"]["candles"], following["data"]["candles"][:-1])
        self.assertEqual(frame["data"]["pattern_states"], [])
        self.assertEqual(frame["decision"]["closed_at"], stamp)
        with self.assertRaises(ValueError):
            chart_archive.frame("BTCUSDT", "5m", stamp + 1)


class DecisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = str(Path(tmp.name) / "test.sqlite3")
        store.init(self.db)
        self.cfg = {"decision_enabled": True, "decision_llm": True, "decision_push": True,
                    "auto_push": True, "decision_calls_hour": 3, "decision_calls_day": 3,
                    "active_symbols": ["BTCUSDT","ETHUSDT"]}

    def test_exactly_one_db_event_in_concurrent_scans(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            result = list(pool.map(lambda _: decision.record(
                self.db, "BTCUSDT", evidence(), BASE + 1000, self.cfg), range(8)))
        self.assertEqual(sum(item is not None for item in result), 1)
        self.assertEqual(len(store.outbox_pending(self.db)), 1)
        self.assertEqual(store.outbox_pending(self.db)[0]["urgent"], 1)
        self.assertIsNone(decision.record(self.db, "BTCUSDT", evidence(BASE + M), BASE + M + 1000, self.cfg))
        self.assertEqual(len(decision.view(self.db, self.cfg)["rows"]), 1)

    def test_model_budget_reserved_and_validated(self):
        a = decision.record(self.db, "BTCUSDT", evidence(BASE, "breakout"), BASE + 2500, self.cfg)
        b = decision.record(self.db, "ETHUSDT", evidence(BASE, "breakout"), BASE + 2500, self.cfg)
        job1 = decision.claim(self.db, BASE + 4000, self.cfg, True)
        job2 = decision.claim(self.db, BASE + 4800, self.cfg, True)
        self.assertEqual({job1["id"], job2["id"]}, {a, b})
        decision.record(self.db, "BTCUSDT", evidence(BASE + M, "breakout", -1), BASE + M + 1000, self.cfg)
        self.assertIsNone(decision.claim(self.db, BASE + M + 1500, self.cfg, True))
        shock = decision.record(self.db, "ETHUSDT", evidence(BASE + M), BASE + M + 1000, self.cfg)
        job3 = decision.claim(self.db, BASE + M + 2000, self.cfg, True)
        self.assertEqual(job3["id"], shock)
        self.assertIsNone(decision.claim(self.db, BASE + M + 2500, self.cfg, True))
        response = {"summary": "价格波动", "action": "watch", "refs": [1],
                    "confirmation": "等结构确认", "invalidation": "回到突破区"}
        with patch.object(decision.llm, "chat", return_value={
            "enabled": True, "content": json.dumps({**response, "refs": [True]})}):
            self.assertIsNone(decision.interpret(job3))
        with patch.object(decision.llm, "chat", return_value={
            "enabled": True, "content": json.dumps(response), "model": "test"}):
            note = decision.interpret(job3)
        decision.finish(self.db, job3, note, BASE + M + 6000, self.cfg)
        out = decision.view(self.db, self.cfg, "ETHUSDT")["rows"][0]
        self.assertEqual(out["model_status"], "ready")
        self.assertEqual(out["model_note"]["action"], "watch")
        self.assertEqual(out["model_delivery"], "pending")

    def test_expired_delivery_never_reaches_qq_and_retries_are_bounded(self):
        now = decision.clock() // M * M
        cfg = {**self.cfg, "decision_calls_hour": 12}
        with patch.object(store, "_now", return_value=now):
            decision.record(self.db, "BTCUSDT", evidence(now), now + 2000, cfg)
        job = decision.claim(self.db, now + 3000, cfg, True)
        other = decision.claim(self.db, now + 90_000, cfg, True)
        self.assertEqual(other["attempts"], 2)
        decision.finish(self.db, job, {"action":"watch"}, now + 91_000, cfg)
        decision.finish(self.db, other, None, now + 92_000, cfg)
        self.assertEqual(decision.view(self.db, cfg)["rows"][0]["model_status"], "failed")
        with patch.object(push.time, "time", return_value=(now + 5*M) / 1000), \
             patch.object(push, "resolve_target", return_value="group:fake"), \
             patch.object(push, "_run_send", side_effect=AssertionError("must not send")):
            self.assertEqual(push.push_outbox(self.db, cfg)[0]["status"], "stale_skip")

    def test_qq_budget_leaves_urgent_path(self):
        cfg = {**self.cfg, "decision_push_hour": 1}
        one = decision.record(self.db, "BTCUSDT", evidence(BASE, "breakout"), BASE + 2000, cfg)
        two = decision.record(self.db, "ETHUSDT", evidence(BASE, "breakout"), BASE + 2000, cfg)
        three = decision.record(self.db, "ETHUSDT", evidence(BASE + M), BASE + M + 2000, cfg)
        rows = {row["id"]: row for row in decision.view(self.db, cfg)["rows"]}
        self.assertEqual(rows[one]["delivery"], "pending")
        self.assertIsNone(rows[two]["delivery"])
        self.assertEqual(rows[three]["delivery"], "pending")

    def test_monitor_incremental_fetch_and_safe_mode(self):
        used = []
        def request(symbol, tf, limit):
            used.append((tf, limit))
            if tf == "1m":
                return data[-limit:]
            return []
        data = flat(BASE)
        monitor = Monitor(self.db, lambda: {**self.cfg, "auto_push": False})
        with patch.object(monitor, "request", side_effect=request), \
             patch.object(decision, "clock", return_value=BASE + 2000):
            self.assertTrue(monitor.collect("BTCUSDT", BASE))
        next_bar = (BASE, 100., 101., 99., 101., 300.)
        data = data + [next_bar]
        with patch.object(monitor, "request", side_effect=request), \
             patch.object(decision, "clock", return_value=BASE + M + 2000):
            self.assertTrue(monitor.collect("BTCUSDT", BASE + M))
        self.assertEqual(used, [("1m", r.WINDOW + 1), ("4h", 20), ("1m", 5)])
        self.assertEqual(decision.view(self.db, self.cfg)["rows"][0]["priority"], 2)
        self.assertEqual(store.outbox_pending(self.db), [])

    def test_real_fill_links_observation_and_deduplicates(self):
        oid = decision.record(self.db, "BTCUSDT", evidence(), BASE + 1000, self.cfg)
        fill = {"ref":"spot:a-1", "event_id":oid, "entry_at":BASE+2*M, "exit_at":BASE+3*M,
                "side":1, "entry":100.0, "exit":102.0, "quantity":2.0, "fees":1.0}
        self.assertEqual(decision.import_fill(self.db, fill, BASE + 4*M)["net_bps"], 150)
        self.assertTrue(decision.import_fill(self.db, fill, BASE + 4*M)["duplicate"])
        with self.assertRaises(FileExistsError):
            decision.import_fill(self.db, {**fill,"fees":2.0}, BASE + 4*M)
        with self.assertRaises(ValueError):
            decision.import_fill(self.db, {**fill,"ref":"spot:b", "entry_at":BASE}, BASE + 4*M)
        report = decision.review(self.db, BASE + 4*M)
        self.assertEqual((report["actual_count"], report["actual_net_bps"]), (1, 150))
        self.assertEqual(report["receipts"][0]["symbol"], "BTCUSDT")
