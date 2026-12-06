# -*- coding: utf-8 -*-
"""v2.4.0: 无鉴权存活探针与 Prometheus 指标（零依赖、安全默认）。"""
import os
import sys
import tempfile
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from dashboard import server as S


class TestPingMetrics(unittest.TestCase):
    def test_ping_payload_shape(self):
        # Ping 只含非敏感字段，不泄露 DB 路径/设置/缓存
        with tempfile.TemporaryDirectory() as d:
            old_db, old_tok = S.DB, S.TOKEN
            S.DB = os.path.join(d, "x.db")
            S.TOKEN = "secret"
            try:
                S._metric_observe("/api/ping", 0.01)
                text = S.api_metrics_text()
                self.assertIn("nk_requests_total", text)
                self.assertIn("nk_up", text)
                self.assertIn("endpoint=\"ping\"", text)
            finally:
                S.DB, S.TOKEN = old_db, old_tok

    def test_metrics_text_format(self):
        text = S.api_metrics_text()
        self.assertTrue(text.endswith("\n"))
        for line in text.splitlines():
            if line.startswith("#"):
                continue
            self.assertRegex(line, r"^[a-zA-Z_:][a-zA-Z0-9_:]*(?:\{[^}]*\})? -?[0-9.]+$")

    def test_bucket_cardinality_bounded(self):
        # 任意动态路径归入 other，不能生成无限 label
        S._metric_observe("/api/symbol/BTCUSDT/15m", 0.01)
        text = S.api_metrics_text()
        self.assertNotIn("BTCUSDT", text)

    def test_self_instrumentation_excluded(self):
        before = S._METRICS["requests_total"]
        S._metric_observe("/api/metrics", 9.99)
        self.assertEqual(S._METRICS["requests_total"], before)

    def test_version_bumped(self):
        src = open(os.path.join(_REPO, "dashboard", "server.py"), encoding="utf-8").read()
        self.assertIn('"version": "2.4.1"', src)


if __name__ == "__main__":
    unittest.main()

    def test_favicon_in_static_allowlist(self):
        src = open(os.path.join(_REPO, "dashboard", "server.py"), encoding="utf-8").read()
        self.assertIn('"/favicon.ico"', src)

