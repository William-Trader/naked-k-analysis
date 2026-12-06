"""Regressions for the native dashboard, plan database and historical engine."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from beagle import engine, push, store
from dashboard import server
from nakedk import backtest, bars, plans


def make_plan(symbol="BTCUSDT"):
    return plans.build(symbol, "4h", "long", price=100, atr=2, trigger=99,
                       stop=96, target1=106, target2=109, confidence=60, setup="H2")


class DurablePlanTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = str(Path(temp.name) / "beagle.db")
        store.init(self.db)

    def test_concurrent_arming_only_creates_one_plan_event_and_message(self):
        event = {"type": "armed", "price": 100, "ts": int(time.time() * 1000)}

        def arm(_):
            return store.commit_plan(self.db, make_plan(), event=event,
                                     message=lambda *_: "armed")

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(arm, range(12)))
        self.assertEqual(sum(bool(result) for result in results), 1)
        self.assertEqual(len(store.open_plans(self.db)), 1)
        self.assertEqual(len(store.plan_events(self.db)), 1)
        self.assertEqual(len(store.outbox_pending(self.db)), 1)

    def test_formatting_failure_rolls_back_plan_and_event(self):
        event = {"type": "armed", "price": 100, "ts": int(time.time() * 1000)}

        def fail(*args):
            raise RuntimeError("renderer failed")

        with self.assertRaisesRegex(RuntimeError, "renderer failed"):
            store.commit_plan(self.db, make_plan(), event=event, message=fail)
        self.assertEqual(store.open_plans(self.db), [])
        self.assertEqual(store.plan_events(self.db), [])
        self.assertEqual(store.outbox_pending(self.db), [])

    def test_stale_confirmation_cannot_revive_a_manually_voided_plan(self):
        stale = store.save_plan(self.db, make_plan())
        current = engine.void_plan(self.db, stale, settings={"push_severity": ["invalidated"]})
        self.assertEqual(current["status"], "void")
        event = {"type": "confirmed", "price": 99, "ts": 2000, "to_status": "confirmed"}
        result = store.commit_plan(self.db, plans.apply(stale, event), expected=stale, event=event)
        self.assertIsNone(result)
        self.assertEqual(store.get_plan(self.db, stale["id"])["status"], "void")
        self.assertEqual([r["type"] for r in store.plan_events(self.db)], ["void"])
        self.assertEqual(len(store.outbox_pending(self.db)), 1)

    def test_ttl_expires_without_a_quote(self):
        data = {**make_plan(), "status": "triggered", "ttl_at": 1000}
        plan = store.save_plan(self.db, data)
        with patch.object(engine, "last_price", return_value=None):
            events = engine.tick({"auto_trigger": True}, self.db)
        self.assertEqual(events[0]["type"], "expired")
        self.assertEqual(store.get_plan(self.db, plan["id"])["status"], "void")

    def test_claim_expiration_cannot_let_old_worker_overwrite(self):
        oid = store.outbox_add(self.db, 1, "qq", "text")
        with patch.object(store, "_now", return_value=1000):
            first = store.outbox_claim(self.db, oid, lease_ms=10)
            self.assertIsNone(store.outbox_claim(self.db, oid, lease_ms=10))
        with patch.object(store, "_now", return_value=1011):
            second = store.outbox_claim(self.db, oid, lease_ms=10)
            store.outbox_mark(self.db, oid, "sent", lease=first)
            self.assertEqual(store.outbox_summary(self.db)["counts"], {"pending": 1})
            store.outbox_mark(self.db, oid, "sent", lease=second)
            self.assertEqual(store.outbox_summary(self.db)["counts"], {"sent": 1})

    def test_parallel_sends_deliver_once_and_skip_without_burning_budget(self):
        oid = store.outbox_add(self.db, 1, "qq", "one")
        cfg = {"max_alert_age_min": 0}
        with patch.object(push, "resolve_target", return_value=""), patch.object(push, "_quiet", return_value=False):
            push.push_outbox(self.db, cfg)
        with store.connect(self.db) as conn:
            self.assertEqual(conn.execute("SELECT attempts FROM outbox").fetchone()[0], 0)
        store.outbox_mark(self.db, oid, "pending", attempted=False)
        with patch.object(push, "_quiet", return_value=False), \
                patch.object(push, "resolve_target", return_value="group:mock"), \
                patch.object(push, "_run_send") as send:
            send.return_value.returncode = 0
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda _: push.push_outbox(self.db, cfg), range(12)))
            send.assert_called_once()

    def test_configured_open_plan_limit_is_atomic(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(
                lambda symbol: store.commit_plan(self.db, make_plan(symbol), max_open=2),
                ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"],
            ))
        self.assertEqual(sum(bool(result) for result in results), 2)

    def test_market_state_rejects_late_evidence_and_dedupes_parallel_updates(self):
        def commit(direction, ts):
            return store.commit_market_state(self.db, "BTCUSDT", {"direction": direction},
                                             ts, 60_000, lambda change: str(change), 0)

        commit("long", 100)
        commit("long", 300)
        self.assertFalse(commit("short", 200))
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: commit("short", 400), range(8)))
        self.assertEqual(sum(bool(result) for result in results), 1)
        self.assertEqual(len(store.outbox_pending(self.db)), 1)

    def test_quiet_hours_preserve_messages_until_delivery(self):
        oid = store.outbox_add(self.db, 2, "qq", "old")
        with store.connect(self.db) as conn:
            conn.execute("UPDATE outbox SET created_at=1 WHERE id=?", (oid,))
        with patch.object(push, "resolve_target", return_value="group:mock"), \
                patch.object(push, "_quiet", return_value=True):
            self.assertEqual(push.push_outbox(self.db)[0]["status"], "quiet_skip")
        store.outbox_mark(self.db, oid, "pending", "quiet_hours", attempted=False)
        with patch.object(push, "resolve_target", return_value="group:mock"), \
                patch.object(push, "_quiet", return_value=False), \
                patch.object(push, "_run_send") as send:
            send.return_value.returncode = 0
            self.assertEqual(push.push_outbox(self.db)[0]["status"], "sent")
            send.assert_called_once()

    def test_incomplete_analysis_does_not_arm_or_notify(self):
        p = {"symbol": "BTCUSDT", "data_health": {"ready": False}}
        with patch.object(engine.analysis, "analyze_symbol", return_value=p), \
                patch.object(engine, "build_plan") as create, patch.object(engine, "notify_market_state") as notify:
            result = engine.analyze_symbol("BTCUSDT", {"mode": "single"}, self.db)
        self.assertIn("automation_paused", result)
        create.assert_not_called()
        notify.assert_not_called()


class HistoricalModelTest(unittest.TestCase):
    def test_30m_excludes_forming_rows(self):
        self.assertEqual(bars.closed_bars([[0], [1_800_000]], "30m", 1_800_000), [[0]])
        self.assertEqual(bars.closed_bars([[0]], "4h", 1), [])

    def test_causal_window_excludes_pre_signal_and_after_exit(self):
        hour = 3_600_000
        ks = [[0, 100, 101, 99, 100, 3], [4 * hour, 100, 102, 97, 101, 3]]
        path = [[i * hour, 100, 101, 80 if i in (1, 8) else 99, 100, 1] for i in range(9)]
        signal = {"direction": "long", "confidence": 60, "stop": 95, "target": 105}
        with patch.object(backtest, "stance", return_value=signal):
            new = backtest._simulate(ks, 0, 1, 1, 0, path, feats={0: {"adx14": 25}})[0]
            old = backtest._simulate(ks, 0, 1, 1, 0, path, feats={0: {"adx14": 25}}, legacy_path=True)[0]
            path[4] = [4 * hour, 90, 92, 89, 91, 1]
            gap = backtest._simulate(ks, 0, 1, 1, 0, path, feats={0: {"adx14": 25}})[0]
        self.assertFalse(new["hit_stop"])
        self.assertEqual(new["entry_ts"], 4 * hour)
        self.assertEqual(new["path_coverage"], 1)
        self.assertTrue(old["hit_stop"])
        self.assertEqual(gap["exit_price"], 90)
        self.assertEqual(backtest._stats([gap])["max_drawdown"], -10.0)


class HTTPMaintenanceTest(unittest.TestCase):
    def test_preserves_auth_routes_and_records_responses(self):
        with server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
            thread = Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(thread.join, 1)
            port = httpd.server_address[1]

            def request(path, headers=None, method="GET", body=None):
                conn = HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    conn.request(method, path, body, headers or {})
                    result = conn.getresponse()
                    return result.status, result.read()
                finally:
                    conn.close()

            try:
                with patch.object(server, "TOKEN", "api-test-token"), \
                        patch.object(server, "_payload", return_value={"symbol": "BTCUSDT"}):
                    auth = {"Authorization": "Bearer api-test-token"}
                    self.assertEqual(request("/api/ping")[0], 200)
                    self.assertEqual(request("/api/symbol?symbol=BTCUSDT")[0], 401)
                    self.assertEqual(request("/api/symbol?symbol=BTCUSDT&token=api-test-token")[0], 200)
                    self.assertEqual(request("/api/analyze", auth, "POST", '{"symbol":"BTCUSDT"}')[0], 200)
                    self.assertEqual(request("/api/analyze", auth, "POST", "[]")[0], 400)
                    disallowed = {**auth, "Origin": "https://elsewhere.example"}
                    self.assertEqual(request("/api/analyze", disallowed, "POST", "{}")[0], 403)
                    code, body = request("/api/plan/action", auth, "POST", '{"plan_id":"bad"}')
                    self.assertEqual(code, 200)
                    self.assertEqual(json.loads(body)["error"], "bad plan_id")
                    code, body = request("/api/metrics", auth)
                    self.assertEqual(code, 200)
                    self.assertIn(b'endpoint="analyze"', body)
            finally:
                httpd.shutdown()
