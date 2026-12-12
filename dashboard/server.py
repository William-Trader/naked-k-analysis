"""Zero-dependency API + static server for the price-action terminal.

Layers
------
dashboard/app/*.js   browser ES modules (no build step, no CDN)
nakedk/analysis.py   deterministic analysis payload
beagle/engine.py     automation: analyse -> plan -> trigger -> confirm
beagle/store.py      SQLite plans / plan_events / outbox
nakedk/llm.py        optional commentary + guarded parameter proposals

Endpoints are intentionally small JSON documents so the frontend can poll,
stream (SSE) or be replaced without touching the engine.
"""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import queue
import re
import sqlite3
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from beagle import decision, decision_worker, engine, pa_shadow, push, store
from nakedk import analysis, chart_archive, llm, plans, price_action, strategy_lab, symbol_params
from nakedk.markets import resolve, supports, universe

DB = os.environ.get("BEAGLE_DB", os.path.join(_REPO_ROOT, "beagle.db"))
DASH = os.path.dirname(os.path.abspath(__file__))
TOKEN = os.environ.get("NK_DASH_TOKEN", "")
PORT = int(os.environ.get("PORT", "8080"))
# Safe-by-default: bind loopback. Set NK_DASH_HOST=0.0.0.0 (plus a token) to
# expose the panel externally. Production used to listen on 0.0.0.0 with no
# token at all, making every read/write API anonymous.
HOST = os.environ.get("NK_DASH_HOST", "127.0.0.1")
CORS_ORIGINS = [x.strip() for x in
                os.environ.get("NK_DASH_CORS_ORIGINS", "").split(",") if x.strip()]
CACHE_TTL = 45
STALE_TTL = 600
MAX_CACHE_ENTRIES = 64
MAX_BODY_BYTES = 2 * 1024 * 1024
MAX_STREAMS = 40
SYMBOL = re.compile(r"[A-Z0-9_.:^=\-]{1,32}")

_cache = {}
_chart_cache = {}
CHART_INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h", "1d")
_build_locks = tuple(threading.Lock() for _ in range(64))
_cache_generation = 0
_drawings_lock = threading.Lock()
_refreshing = set()
_lock = threading.Lock()
_exec = ThreadPoolExecutor(max_workers=8, thread_name_prefix="nk-api")
_strategy_slots = threading.BoundedSemaphore(2)
_strategy_model_lock = threading.Lock()
_strategy_model_at = 0.0
_refresh_exec = ThreadPoolExecutor(max_workers=4, thread_name_prefix="nk-refresh")
_subs = []
_subs_lock = threading.Lock()
_LAST_AUTO_AT = 0
_AUTO_RUNS = 0
# v2.4.0 observability: in-process request/latency counters (no dependency).
_METRICS_LOCK = threading.Lock()
_METRICS = {
    "requests_total": 0,
    "request_seconds_sum": 0.0,
    "request_seconds_max": 0.0,
    "errors_total": 0,
    "by_path": {},
}
_START_TS = time.time()


def _metric_observe(path, elapsed, is_error=False):
    """Bounded-cardinality metrics: only count known API prefixes."""
    bucket = path.split("?")[0]
    if bucket == "/api/metrics":  # avoid self-instrumentation drift
        return
    if bucket.startswith("/app/") or bucket.startswith("/vendor/") or bucket in ("/styles.css", "/"):
        bucket = "static"
    elif bucket.startswith("/api/"):
        # Count nested operations under their first segment and bound labels.
        candidate = bucket.split("/")[2]
        bucket = candidate if candidate in {
            "ping", "health", "universe", "overview", "symbol", "plans", "events",
            "settings", "symbol-params", "llm", "knowledge", "stream", "params",
            "drawings", "plan", "analyze", "chart", "research", "price-action",
        } else "other"
    else:
        bucket = "other"
    with _METRICS_LOCK:
        _METRICS["requests_total"] += 1
        _METRICS["request_seconds_sum"] += elapsed
        if elapsed > _METRICS["request_seconds_max"]:
            _METRICS["request_seconds_max"] = elapsed
        if is_error:
            _METRICS["errors_total"] += 1
        d = _METRICS["by_path"]
        d[bucket] = d.get(bucket, 0) + 1


def api_metrics_text():
    """Prometheus text exposition v0.0.4; stdlib only, no第三方依赖."""
    with _METRICS_LOCK:
        m = dict(_METRICS)
        by_path = dict(m["by_path"])
    uptime = max(0.0, time.time() - _START_TS)
    lines = [
        "# HELP nk_up Process uptime in seconds.",
        "# TYPE nk_up gauge",
        "nk_up %.3f" % uptime,
        "# HELP nk_requests_total Requests served since start.",
        "# TYPE nk_requests_total counter",
        "nk_requests_total %d" % m["requests_total"],
        "# HELP nk_request_seconds_sum Sum of request durations.",
        "# TYPE nk_request_seconds_sum counter",
        "nk_request_seconds_sum %.6f" % m["request_seconds_sum"],
        "# HELP nk_request_seconds_max Max request duration.",
        "# TYPE nk_request_seconds_max gauge",
        "nk_request_seconds_max %.6f" % m["request_seconds_max"],
        "# HELP nk_errors_total Internal/server errors since start.",
        "# TYPE nk_errors_total counter",
        "nk_errors_total %d" % m["errors_total"],
        "# HELP nk_requests_by_endpoint_total Requests by API endpoint.",
        "# TYPE nk_requests_by_endpoint_total counter",
    ]
    for k in sorted(by_path):
        lines.append('nk_requests_by_endpoint_total{endpoint="%s"} %d' % (k, by_path[k]))
    return "\n".join(lines) + "\n"

STATIC_TYPES = {
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".map": "application/json",
}


# ---------------------------------------------------------------------------
# cache + broadcast
# ---------------------------------------------------------------------------

def _build_lock(symbol):
    return _build_locks[hash(symbol) % len(_build_locks)]


def _broadcast(event, data):
    with _subs_lock:
        dead = []
        for q in _subs:
            try:
                q.put_nowait((event, data))
            except Exception:
                dead.append(q)
        for q in dead:
            try:
                _subs.remove(q)
            except ValueError:
                pass


def _payload(symbol, force=False):
    """Cached plan-aware payload; stale-while-revalidate."""
    now = int(time.time() * 1000)
    with _lock:
        c = _cache.get(symbol)
    if c and not force:
        age = (now - c["ts"]) / 1000.0
        if age < CACHE_TTL:
            return c["data"]
        if age < STALE_TTL:
            _refresh(symbol)
            return c["data"]
    return _build(symbol, now, force=force)


def _refresh(symbol):
    with _lock:
        if symbol in _refreshing or len(_refreshing) >= 16:
            return
        _refreshing.add(symbol)

    def run():
        try:
            _build(symbol, force=True, background=True)
        except Exception:
            pass
        finally:
            with _lock:
                _refreshing.discard(symbol)

    _refresh_exec.submit(run)


def _build(symbol, now=None, force=False, *, background=False):
    with _build_lock(symbol):
        now = now or int(time.time() * 1000)
        with _lock:
            generation = _cache_generation
            c = _cache.get(symbol)
        if c and not force and now - c["ts"] < CACHE_TTL * 1000:
            return c["data"]
        settings = engine.load_settings()
        try:
            data = engine.analyze_symbol(symbol, settings, DB)
        except Exception as e:
            data = {"symbol": symbol, "error": str(e)[:300],
                    "as_of": now, "intervals": {}, "combined": {},
                    "plan": None, "candles": []}
        failure = bool(data.get("error")) or (
            not any(iv.get("candles") for iv in data.get("intervals", {}).values()))
        good_ts = c.get("good_ts", 0) if c else 0
        if failure and (background or not force) and good_ts and now - good_ts < STALE_TTL * 1000:
            data = {**c["data"], "cache_stale": True,
                    "refresh_error": "行情刷新失败，正在展示最后一次成功分析"}
            # A cached verdict cannot revive a plan already closed in SQLite.
            current = store.active_plan(DB, symbol)
            if not current:
                data["plan"] = None
            elif current.get("version") != (data.get("plan") or {}).get("version") or \
                    current.get("id") != (data.get("plan") or {}).get("id"):
                data["plan"] = plans.describe(current)
        if failure and not data.get("cache_stale"):
            good_ts = 0
        data["server_ts"] = now
        data["history"] = _history(symbol)
        with _lock:
            publish = generation == _cache_generation and (not failure or data.get("cache_stale"))
            if generation == _cache_generation and not (failure and force and not background):
                if len(_cache) >= MAX_CACHE_ENTRIES and symbol not in _cache:
                    del _cache[min(_cache, key=lambda key: _cache[key]["ts"])]
                _cache[symbol] = {"ts": now, "good_ts": good_ts if failure else now, "data": data}
        if publish:
            _broadcast("symbol", {"symbol": symbol, "price": data.get("price"),
                                  "plan": data.get("plan"), "combined": data.get("combined")})
        return data


def _history(symbol):
    try:
        return {"plans": store.list_plans(DB, symbol, 12),
                "events": store.plan_events(DB, None, 30, symbol=symbol)}
    except Exception:
        return {"plans": [], "events": []}


# ---------------------------------------------------------------------------
# API handlers
# ---------------------------------------------------------------------------

def api_health():
    try:
        store.init(DB)
        stats = store.plan_stats(DB)
        db_ok = True
    except Exception as e:
        stats = {"error": str(e)[:200]}
        db_ok = False
    s = engine.load_settings()
    with _lock:
        cached = sorted(_cache)
    return {
        "ok": db_ok,
        "service": "naked-k-price-action-terminal",
        "version": "2.4.0",
        "revision": "terminal-4",
        "as_of": int(time.time() * 1000),
        "db": DB,
        "plans": stats,
        "active_symbols": s.get("active_symbols"),
        "mode": s.get("mode"),
        "intervals": engine.intervals_for(s),
        "auto_analyze": s.get("auto_analyze"),
        "auto_trigger": s.get("auto_trigger"),
        "auto_push": s.get("auto_push"),
        "llm": llm.status(),
        "cache": cached,
        "qq_outbox": store.outbox_summary(DB) if db_ok else {},
        "last_auto_analysis": _LAST_AUTO_AT,
        "auto_runs": _AUTO_RUNS,
    }


def api_universe():
    s = engine.load_settings()
    return {"universe": universe(), "settings": s,
            "markets": sorted({x["market"] for x in universe()})}


def api_overview(q):
    s = engine.load_settings()
    raw = (q.get("symbols") or [""])[0]
    syms = [x.strip().upper() for x in raw.split(",") if x.strip()] or \
        list(s.get("active_symbols") or ["BTCUSDT", "ETHUSDT"])
    syms = syms[: int(s.get("max_symbols") or 6)]
    ivs = [x for x in (q.get("intervals") or [""])[0].split(",") if x]
    if ivs:
        s = dict(s)
        s["intervals"] = ivs
        s["mode"] = "multi" if len(ivs) > 1 else "single"
        if len(ivs) == 1:
            s["single_interval"] = ivs[0]
    syms = [sym for sym in dict.fromkeys(syms) if SYMBOL.fullmatch(sym)]
    futs = {sym: _exec.submit(_payload, sym) for sym in syms}
    out, errors = {}, {}
    for sym, fut in futs.items():
        try:
            out[sym] = fut.result()
        except Exception as e:
            errors[sym] = str(e)[:200]
    # Return the settings actually in effect. The local `s` above only
    # overrides `intervals` for this request but `_payload()` re-reads the
    # file, so echoing it used to poison the frontend state.
    return {"as_of": int(time.time() * 1000), "settings": engine.load_settings(),
            "symbols": out, "errors": errors}


def api_symbol(q):
    sym = (q.get("symbol") or [""])[0].strip().upper()
    if not sym:
        return {"error": "symbol required"}
    if not SYMBOL.fullmatch(sym):
        return {"error": "invalid symbol"}
    data = _payload(sym, force=(q.get("force") or ["0"])[0] in ("1", "true"))
    return {**data, "history": _history(sym)}


def api_chart(q):
    symbol = (q.get("symbol") or [""])[0].strip().upper()
    interval = (q.get("interval") or [""])[0].strip()
    if not SYMBOL.fullmatch(symbol) or interval not in CHART_INTERVALS:
        return {"error": "bad symbol/interval"}
    if not supports(symbol, interval):
        return {"error": "该数据源不支持此图表周期"}
    key = (symbol, interval)
    with _build_lock(key):
        now = int(time.time() * 1000)
        with _lock:
            cached = _chart_cache.get(key)
            generation = _cache_generation
        if cached and now - cached["as_of"] < CACHE_TTL * 1000:
            return cached
        try:
            result = analysis.chart_interval(symbol, interval)
        except (OSError, ValueError, RuntimeError):
            if cached and now - cached["as_of"] < STALE_TTL * 1000:
                return {**cached, "cache_stale": True}
            return {"error": "该周期的行情暂不可用"}
        with _lock:
            if generation == _cache_generation:
                if len(_chart_cache) >= MAX_CACHE_ENTRIES and key not in _chart_cache:
                    del _chart_cache[min(_chart_cache, key=lambda item: _chart_cache[item]["as_of"])]
                _chart_cache[key] = result
        return result


def api_chart_history(q):
    from nakedk.bars import INTERVAL_MS
    from nakedk.decision_rules import market_bars
    from nakedk.fetch import get_json

    symbol = (q.get("symbol") or [""])[0].strip().upper()
    interval = (q.get("interval") or [""])[0]
    before = int((q.get("before") or ["0"])[0])
    if (not decision.SYMBOL.fullmatch(symbol) or resolve(symbol)[0] != "binance"
            or interval not in CHART_INTERVALS or not 0 < before <= int(time.time() * 1000)):
        raise ValueError("invalid history request")
    raw = get_json(f"/api/v3/klines?symbol={symbol}&interval={interval}&limit=450&endTime={before - 1}",
                   timeout=5)
    return {"symbol": symbol, "interval": interval, "before": before,
            "candles": analysis._candles(market_bars(raw, INTERVAL_MS[interval], before))}


def api_research():
    path = os.path.join(_REPO_ROOT, "research", "results", "trend_audit_v1.json")
    try:
        with open(path, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, ValueError):
        return {"error": "趋势审计报告不可用"}


def api_price_action(q):
    symbol = (q.get("symbol") or [""])[0].strip().upper()
    if symbol and not SYMBOL.fullmatch(symbol):
        return {"error": "invalid symbol"}
    try:
        limit = max(1, min(120, int((q.get("limit") or ["40"])[0])))
        spec, profiles, digest = price_action.server_protocol()
    except (OSError, TypeError, KeyError, ValueError):
        return {"error": "研究配置不可读"}
    observations = pa_shadow.report(DB, symbol or None, limit)
    return {"profile": engine.load_settings()["pa_shadow_profile"],
            "protocol_version": spec["version"], "protocol_hash": digest,
            "profiles": [asdict(profile) for profile in profiles.values()], **observations}


def api_walk_forward():
    path = os.path.join(_REPO_ROOT, "research", "results", "pa_walk_forward_v1.json")
    try:
        with open(path, encoding="utf-8") as file:
            report = json.load(file)
        try:
            current = price_action.server_protocol()[2]
        except (OSError, TypeError, KeyError, ValueError):
            current = None
        return {**report, "configuration_matches": current == report.get("protocol_sha256")}
    except (OSError, ValueError):
        return {"error": "滚动研究报告不可用"}


def api_walk_ledger(q):
    fold = (q.get("fold") or [""])[0]
    book = (q.get("book") or [""])[0]
    if (fold and fold not in ("transfer_assets", "later_dates")
            and not re.fullmatch(r"[1-9][0-9]{0,2}", fold)):
        return {"error": "invalid fold"}
    if book not in ("", "legacy", "selected"):
        return {"error": "invalid book"}
    report = api_walk_forward()
    if report.get("error"):
        return report
    try:
        path = os.path.join(_REPO_ROOT, "research", "results", "pa_walk_forward_trades.json")
        with open(path, "rb") as file:
            payload = file.read()
        metadata = report["ledger"]
        if hashlib.sha256(payload).hexdigest() != metadata["sha256"]:
            return {"error": "成交账本与报告校验值不一致"}
        rows = [row for row in json.loads(payload)
                if (not fold or str(row["fold"]) == fold) and (not book or row["book"] == book)]
        return {"schema": "pa-execution-ledger/v1", "metadata": metadata,
                "protocol_sha256": report["protocol_sha256"],
                "fold": fold or None, "book": book or None, "rows": rows}
    except (OSError, TypeError, KeyError, ValueError):
        return {"error": "成交账本不可用"}


def api_plans(q):
    sym = (q.get("symbol") or [""])[0].strip().upper() or None
    return {"open": store.open_plans(DB, sym),
            "history": store.list_plans(DB, sym, 30),
            "events": store.plan_events(DB, None, 50),
            "stats": store.plan_stats(DB, sym)}


def api_events(q):
    try:
        limit = max(1, min(200, int((q.get("limit") or ["40"])[0])))
    except (TypeError, ValueError):
        limit = 40
    return {"plan_events": store.plan_events(DB, None, min(200, limit)),
            "alerts": _legacy_alerts(limit)}


def _legacy_alerts(limit=8):
    try:
        conn = sqlite3.connect(DB, timeout=5)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(
            "SELECT severity,text,status,created_at FROM alerts "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def api_knowledge(q):
    kb_dir = os.path.join(_REPO_ROOT, "knowledge")
    name = (q.get("file") or [""])[0]
    if name:
        name = os.path.basename(name)
        if not name.endswith(".md"):
            return {"error": "bad file"}
        try:
            with open(os.path.join(kb_dir, name), encoding="utf-8") as fh:
                return {"file": name, "content": fh.read()}
        except Exception as e:
            return {"error": str(e)[:200]}
    items = []
    try:
        for n in sorted(os.listdir(kb_dir)):
            if n.endswith(".md"):
                p = os.path.join(kb_dir, n)
                with open(p, encoding="utf-8") as fh:
                    head = fh.readline().strip().lstrip("#").strip()
                items.append({"file": n, "title": head,
                              "bytes": os.path.getsize(p)})
    except Exception as e:
        return {"error": str(e)[:200]}
    return {"modules": items}


def api_llm_annotate(body):
    sym = (body.get("symbol") or "").strip().upper()
    if not sym:
        return {"error": "symbol required"}
    p = _payload(sym)
    slim = {
        "symbol": p.get("symbol"), "price": p.get("price"),
        "change24h": p.get("change24h"),
        "combined": p.get("combined"), "mtf": p.get("mtf"),
        "intervals": {
            tf: {
                "stance": v.get("stance"), "structure": {
                    "state": (v.get("structure") or {}).get("state"),
                    "bos": (v.get("structure") or {}).get("bos"),
                    "levels": (v.get("structure") or {}).get("levels")},
                "features": v.get("features"),
                "patterns": [{"type": x.get("type"), "label": x.get("label"),
                              "direction": x.get("direction"),
                              "quality": x.get("quality")}
                             for x in (v.get("patterns") or [])[:4]],
                "levels": (v.get("annotations") or {}).get("levels"),
            }
            for tf, v in (p.get("intervals") or {}).items()
        },
    }
    return llm.annotate(slim)


def api_strategy_draft(body):
    global _strategy_model_at
    text = body.get("idea")
    if not isinstance(text, str) or not 5 <= len(text.strip()) <= 1200:
        return {"error": "请填写 5–1200 字的策略想法"}
    if not llm.status().get("enabled"):
        return {"error": "请先在设置中启用模型连接"}
    with _strategy_model_lock:
        now = time.monotonic()
        if now - _strategy_model_at < 20:
            return {"error": "策略草稿请求过于频繁"}
        _strategy_model_at = now
    prompt = ("用给定的因果字段编写策略。只返回 JSON，不输出程序代码或投资建议。"
              "long / short 最多 10 个条件，字段、运算符、数值构成数组。"
              "exit 中 atr_stop、target_r 均为 0.25–10，hold_minutes 为 5–240 整数，"
              "cost_bps 为 0–500。参考示例 " +
              json.dumps(strategy_lab.EXAMPLES["structure"], ensure_ascii=False) +
              "。字段定义 " + json.dumps(strategy_lab.FEATURES, ensure_ascii=False))
    reply = llm.chat([{"role":"system","content":prompt},{"role":"user","content":text}],
                     max_tokens=650, temperature=0, timeout=18,
                     caller="strategy_draft")
    if reply.get("error"):
        return {"error": "模型接口暂不可用"}
    try:
        return {"strategy": strategy_lab.validate(llm._json_block(reply.get("content"))),
                "model": str(reply.get("model", ""))[:100]}
    except (TypeError, ValueError):
        return {"error": "模型返回的草稿未通过规则校验，可调整描述重试"}


def api_llm_optimize(body):
    sym = (body.get("symbol") or "").strip().upper()
    if not sym:
        return {"error": "symbol required"}
    stats = store.plan_stats(DB, sym)
    prof = symbol_params.profile(sym)
    payload = {
        "symbol": sym,
        "current_params": {k: prof["effective"].get(k) for k in symbol_params.BOUNDS},
        "stats": stats,
        "recent_events": store.plan_events(DB, None, 40),
    }
    res = llm.propose_params(payload, symbol_params.BOUNDS, symbol_params.BOUNDS)
    res["validation"] = symbol_params.validate_patch(res.get("patch") or {})
    res["applied"] = False
    if body.get("apply") and res.get("patch") and not res["validation"]:
        res["profile"] = symbol_params.save(
            sym, res["patch"], source="llm",
            note=(res.get("rationale") or "manual LLM tune")[:180])
        _invalidate(sym)
        res["applied"] = True
    return res


def _invalidate(symbol=None):
    global _cache_generation
    with _lock:
        _cache_generation += 1
        if symbol is None:
            _cache.clear()
            _chart_cache.clear()
        else:
            _cache.pop(symbol, None)
            for key in [item for item in _chart_cache if item[0] == symbol]:
                _chart_cache.pop(key, None)


def api_settings(body=None):
    if body is None:
        return engine.load_settings()
    if not isinstance(body, dict):
        return {"error": "bad body"}
    s = engine.save_settings(body)
    _invalidate()
    _broadcast("settings", s)
    return s


def api_symbol_params(q, body=None):
    if body is not None:
        sym = (body.get("symbol") or "").strip().upper()
        if not sym:
            return {"error": "symbol required"}
        if body.get("revert"):
            profile = symbol_params.revert(sym)
        else:
            profile = symbol_params.save(
                sym, body.get("patch") or {}, source=body.get("source") or "manual",
                note=body.get("note") or "")
        _invalidate(sym)
        return {"profile": profile}
    sym = (q.get("symbol") or [""])[0].strip().upper()
    if sym:
        return {"profile": symbol_params.profile(sym)}
    return {"defaults": symbol_params.defaults(),
            "bounds": symbol_params.BOUNDS,
            "profiles": symbol_params.all_profiles()}


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def handle_one_request(self):
        self.started_at = time.monotonic()
        super().handle_one_request()

    def send_response(self, code, message=None):
        _metric_observe(getattr(self, "path", ""), time.monotonic() - self.started_at, code >= 400)
        super().send_response(code, message)

    def log_message(self, fmt, *args):
        if os.environ.get("NK_VERBOSE"):
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, body, ctype="application/json; charset=utf-8", status=200):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        gz = len(body) > 1200 and "gzip" in (self.headers.get("Accept-Encoding") or "")
        if gz:
            body = gzip.compress(body, 6)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        ao = self._cors_origin()
        if ao:
            self.send_header("Access-Control-Allow-Origin", ao)
            self.send_header("Vary", "Origin")
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _cors_origin(self):
        """Whitelist-based CORS. Empty config = no cross-origin access."""
        origin = self.headers.get("Origin")
        if "*" in CORS_ORIGINS:
            return "*"
        return origin if origin and origin in CORS_ORIGINS else None

    def _authorized(self, q):
        path = urlparse(self.path).path
        # Static assets contain no data. Requiring a token on them made the
        # panel white-screen as soon as NK_DASH_TOKEN was enabled, because
        # index.html cannot propagate the query token to <link>/<script>.
        if path in ("/", "/styles.css") or path.startswith("/app/") \
                or path.startswith("/vendor/"):
            return True
        # v2.4.0: liveness probe must stay unauthenticated for monitoring.
        # It exposes no data beyond service/version/timestamp.
        if path == "/api/ping":
            return True
        if not TOKEN:
            return True
        if hmac.compare_digest(self.headers.get("Authorization", "").encode(),
                               ("Bearer " + TOKEN).encode()):
            return True
        return hmac.compare_digest((q.get("token") or [""])[0].encode(), TOKEN.encode())

    def _body(self):
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= MAX_BODY_BYTES:
            raise OverflowError("body too large")
        body = json.loads(self.rfile.read(size) if size else b"{}")
        if not isinstance(body, dict):
            raise ValueError("JSON object required")
        return body

    def do_OPTIONS(self):
        self.send_response(204)
        ao = self._cors_origin()
        if ao:
            self.send_header("Access-Control-Allow-Origin", ao)
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        path = u.path
        if not self._authorized(q):
            self._send({"error": "unauthorized"}, status=401)
            return
        try:
            if path == "/api/ping":
                return self._send({"ok": True, "service": "naked-k",
                                   "version": "2.4.0",
        "revision": "terminal-4", "ts": int(time.time() * 1000)})
            if path == "/api/metrics":
                return self._send(api_metrics_text(), "text/plain; version=0.0.4; charset=utf-8")
            if path == "/api/health":
                return self._send(api_health())
            if path == "/api/universe":
                return self._send(api_universe())
            if path == "/api/overview":
                return self._send(api_overview(q))
            if path == "/api/symbol":
                return self._send(api_symbol(q))
            if path == "/api/chart":
                return self._send(api_chart(q))
            if path == "/api/chart/history":
                try:
                    return self._send(api_chart_history(q))
                except (TypeError, ValueError, OverflowError):
                    return self._send({"error": "历史查询参数不正确"}, status=400)
                except OSError:
                    return self._send({"error": "历史行情暂不可用"}, status=503)
            if path == "/api/chart/replay":
                try:
                    symbol = (q.get("symbol") or [""])[0].strip().upper()
                    interval = (q.get("interval") or [""])[0]
                    at = (q.get("at") or [""])[0]
                    result = (chart_archive.frame(symbol, interval, int(at)) if at else
                              chart_archive.catalog(symbol, interval))
                except (OSError, ValueError, TypeError, KeyError):
                    return self._send({"error": "回放标的、周期或时点不可用"}, status=400)
                return self._send(result)
            if path == "/api/research/strategy":
                return self._send({"schema":"nka-strategy/v1","features":strategy_lab.FEATURES,
                                   "examples":strategy_lab.EXAMPLES,"symbols":chart_archive.SYMBOLS,
                                   "intervals":chart_archive.INTERVALS})
            if path == "/api/research/decision":
                try:
                    with open(os.path.join(_REPO_ROOT, "research", "results", "decision_events_v1.json"),
                              encoding="utf-8") as file:
                        return self._send(json.load(file))
                except (OSError, ValueError):
                    return self._send({"error": "分钟回放报告不可用"}, status=503)
            if path == "/api/research":
                return self._send(api_research())
            if path == "/api/research/walk-forward":
                return self._send(api_walk_forward())
            if path == "/api/research/walk-forward/ledger":
                return self._send(api_walk_ledger(q))
            if path == "/api/decision/review":
                return self._send(decision.review(DB, decision.clock()))
            if path == "/api/decision":
                symbol = (q.get("symbol") or [""])[0].strip().upper()
                try:
                    after = int((q.get("after") or ["0"])[0])
                    limit = max(1, min(200, int((q.get("limit") or ["40"])[0])))
                    if not 0 <= after < 2**63 or symbol and not SYMBOL.fullmatch(symbol):
                        raise ValueError()
                except (ValueError, OverflowError):
                    return self._send({"error": "invalid event filters"}, status=400)
                return self._send(decision.view(DB, engine.load_settings(), symbol or None, after, limit))
            if path == "/api/price-action":
                return self._send(api_price_action(q))
            if path == "/api/plans":
                return self._send(api_plans(q))
            if path == "/api/events":
                return self._send(api_events(q))
            if path == "/api/settings":
                return self._send(api_settings())
            if path == "/api/symbol-params":
                return self._send(api_symbol_params(q))
            if path == "/api/llm/status":
                return self._send(llm.status())
            if path == "/api/llm/usage":
                from nakedk import llm_usage
                return self._send(llm_usage.summary(
                    (q.get("window") or [llm_usage.DEFAULT_WINDOW])[0]))
            if path == "/api/knowledge":
                return self._send(api_knowledge(q))
            if path == "/api/stream":
                return self._stream(q)
            if path == "/api/params":
                from nakedk.params import load as load_params
                return self._send(load_params())
            if path == "/api/drawings":
                return self._send(self._drawings(q))
            if path.startswith("/api/"):
                return self._send({"error": "not found"}, status=404)
            # static files, then SPA fallback
            if self._static(path):
                return
            return self._send(self._index(), "text/html; charset=utf-8")
        except BrokenPipeError:
            pass
        except Exception as e:
            # Never leak source paths / stack frames to anonymous callers.
            sys.stderr.write("GET %s failed: %s\n%s" %
                             (path, e, traceback.format_exc(limit=4)))
            self._send({"error": "internal error"}, status=500)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._authorized(q):
            return self._send({"error": "unauthorized"}, status=401)
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host") and not self._cors_origin():
            return self._send({"error": "origin not allowed"}, status=403)
        try:
            body = self._body()
        except OverflowError:
            return self._send({"error": "body too large"}, status=413)
        except ValueError:
            return self._send({"error": "JSON object required"}, status=400)
        try:
            if u.path == "/api/settings":
                return self._send(api_settings(body))
            if u.path == "/api/research/strategy":
                if not _strategy_slots.acquire(blocking=False):
                    return self._send({"error": "策略计算繁忙，稍后再试"}, status=429)
                try:
                    symbol, tf = body.get("symbol"), body.get("interval")
                    if symbol not in chart_archive.SYMBOLS or tf not in chart_archive.INTERVALS:
                        return self._send({"error": "策略标的或周期不可用"})
                    return self._send(strategy_lab.run(symbol, tf, body.get("strategy")))
                except ValueError as error:
                    return self._send({"error": str(error)})
                finally:
                    _strategy_slots.release()
            if u.path == "/api/llm/strategy-draft":
                return self._send(api_strategy_draft(body))
            if u.path == "/api/decision/fills":
                try:
                    return self._send(decision.import_fill(DB, body, decision.clock()))
                except FileExistsError:
                    return self._send({"error": "该成交编号已用于不同记录"}, status=409)
                except (ValueError, OverflowError):
                    return self._send({"error": "成交字段、关联事件或时间顺序不正确"}, status=400)
            if u.path == "/api/symbol-params":
                return self._send(api_symbol_params(q, body))
            if u.path == "/api/llm/key":
                if body.get("clear"):
                    res = llm.clear_key()
                else:
                    res = llm.save_key(body.get("api_key") or body.get("key") or "")
                if res.get("ok"):
                    _broadcast("llm", llm.status())
                return self._send(res)
            if u.path == "/api/llm/annotate":
                return self._send(api_llm_annotate(body))
            if u.path == "/api/llm/optimize":
                return self._send(api_llm_optimize(body))
            if u.path == "/api/drawings":
                sym = (body.get("symbol") or "").strip().upper()
                iv = (body.get("interval") or "").strip()
                lines = body.get("lines") if isinstance(body.get("lines"), list) else []
                ok_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
                               "0123456789_.:|-")
                if not sym or len(sym) > 64 or any(c not in ok_chars for c in sym) \
                        or len(iv) > 64 or any(c not in ok_chars for c in iv):
                    return self._send({"error": "bad symbol/interval"})
                # Bound persisted drawing payloads (disk DoS / key pollution).
                lines = [x for x in lines[:2000]
                         if len(json.dumps(x, ensure_ascii=False, default=str)) <= 20480]
                key = sym + "|" + iv if iv else sym
                path = os.path.join(_REPO_ROOT, "drawings.json")
                with _drawings_lock:
                    try:
                        with open(path, encoding="utf-8") as fh:
                            data = json.load(fh)
                    except (OSError, ValueError):
                        data = {}
                    data[key] = lines
                    tmp = path + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as fh:
                        json.dump(data, fh, ensure_ascii=False)
                    os.replace(tmp, path)
                return self._send({"ok": True, "key": key, "lines": lines[:2000]})
            if u.path == "/api/plan/action":
                return self._send(self._plan_action(body))
            if u.path == "/api/analyze":
                sym = (body.get("symbol") or "").strip().upper()
                if not sym:
                    return self._send({"error": "symbol required"})
                if not SYMBOL.fullmatch(sym):
                    return self._send({"error": "invalid symbol"})
                return self._send(_payload(sym, force=True))
            return self._send({"error": "not found"}, status=404)
        except Exception as e:
            sys.stderr.write("POST %s failed: %s\n" % (u.path, type(e).__name__))
            self._send({"error": "internal error"}, status=500)

    def _plan_action(self, body):
        """Manual control: void an armed plan (user override only)."""
        try:
            pid = int(body.get("plan_id") or 0)
        except (TypeError, ValueError):
            return {"error": "bad plan_id"}
        plan = store.get_plan(DB, pid)
        if not plan:
            return {"error": "plan not found"}
        if body.get("action") == "void":
            price = body.get("price")
            if price is not None and (not isinstance(price, (int, float)) or not (0 < price < float("inf"))):
                return {"error": "bad price"}
            plan = engine.void_plan(DB, plan, price)
            _invalidate(plan["symbol"])
            _broadcast("plan", {"symbol": plan["symbol"], "plan_id": pid, "status": plan["status"]})
        return {"plan": plan}

    def _drawings(self, q):
        path = os.path.join(_REPO_ROOT, "drawings.json")
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {}
        sym = (q.get("symbol") or [""])[0].strip().upper()
        iv = (q.get("interval") or [""])[0].strip()
        if sym:
            key = sym + "|" + iv if iv else sym
            return {"lines": data.get(key, data.get(sym, []))}
        return data

    def _static(self, path):
        if path == "/styles.css":
            rel = "styles.css"
        elif path.startswith("/app/") or path.startswith("/vendor/"):
            rel = path.lstrip("/")
        else:
            return False
        base = os.path.abspath(DASH)
        full = os.path.realpath(os.path.join(base, rel))
        allowed = os.path.realpath(os.path.join(base, rel.split("/")[0]))
        if (full != allowed and not full.startswith(allowed + os.sep)) or not full.startswith(base + os.sep) or not os.path.isfile(full):
            self._send({"error": "not found"}, status=404)
            return True
        ctype = STATIC_TYPES.get(os.path.splitext(full)[1], "application/octet-stream")
        try:
            with open(full, "rb") as fh:
                raw = fh.read()
        except Exception:
            self._send({"error": "read error"}, status=500)
            return True
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        return True

    def _index(self):
        try:
            with open(os.path.join(DASH, "index.html"), encoding="utf-8") as fh:
                return fh.read()
        except Exception as e:
            return "<h1>dashboard/index.html missing</h1><pre>%s</pre>" % e

    def _stream(self, q):
        qq = queue.Queue(maxsize=80)
        with _subs_lock:
            busy = len(_subs) >= MAX_STREAMS
            if not busy:
                _subs.append(qq)
        if busy:
            return self._send({"error": "stream capacity reached"}, status=503)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "keep-alive")
        origin = self._cors_origin()
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            self.wfile.write(("event: hello\ndata: %s\n\n" % json.dumps(
                {"as_of": int(time.time() * 1000)})).encode())
            self.wfile.flush()
            while True:
                # _broadcast() evicts a subscriber whose queue overflows;
                # without this check the SSE thread wrote pings forever and
                # leaked one thread per reconnect.
                with _subs_lock:
                    if qq not in _subs:
                        break
                try:
                    ev, data = qq.get(timeout=15)
                    chunk = "event: %s\ndata: %s\n\n" % (
                        ev, json.dumps(data, ensure_ascii=False, default=str))
                    self.wfile.write(chunk.encode())
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with _subs_lock:
                try:
                    _subs.remove(qq)
                except ValueError:
                    pass


# ---------------------------------------------------------------------------
# background automation
# ---------------------------------------------------------------------------

class EngineThread(threading.Thread):
    def __init__(self):
        super().__init__(name="nk-engine", daemon=True)
        self.stop_event = threading.Event()

    def run(self):
        try:
            store.init(DB)
        except Exception:
            pass
        last_analysis = {}
        while not self.stop_event.is_set():
            s = engine.load_settings()
            try:
                now = int(time.time() * 1000)
                if s.get("auto_analyze"):
                    global _LAST_AUTO_AT, _AUTO_RUNS
                    active = s.get("active_symbols") or []
                    ttl = 60_000 * s["analysis_ttl_min"]
                    last_analysis = {sym: ts for sym, ts in last_analysis.items() if sym in active}
                    due = [sym for sym in active if now - last_analysis.get(sym, 0) >= ttl]
                    for sym in due:
                        try:
                            _build(sym, force=True, background=True)
                        except Exception as error:
                            sys.stderr.write(f"scheduled analysis {sym}: {type(error).__name__}\n")
                        finally:
                            last_analysis[sym] = int(time.time() * 1000)
                    if due:
                        _LAST_AUTO_AT = int(time.time() * 1000)
                        _AUTO_RUNS += 1
                if s.get("auto_analyze"):
                    engine.level_watch(s, DB)
                if s.get("auto_trigger"):
                    events = engine.tick(s, DB)
                    for symbol in {ev.get("symbol") for ev in events if ev.get("symbol")}:
                        _invalidate(symbol)
                    for ev in events:
                        _broadcast("plan", ev)
                if s.get("auto_push"):
                    push.push_outbox(DB, s)
            except Exception:
                pass
            self.stop_event.wait(max(5, int(s.get("trigger_seconds") or 20)))


def main():
    if not TOKEN:
        sys.stderr.write(
            "WARNING: NK_DASH_TOKEN is empty - set one before exposing this "
            "service; NK_DASH_HOST currently binds %s\n" % HOST)
    store.init(DB)
    monitor = None
    if os.environ.get("NK_DASH_AUTOMATION", "1") != "0":
        EngineThread().start()
        monitor = decision_worker.Monitor(DB).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    print("price-action terminal on http://%s:%d  db=%s" % (HOST, PORT, DB))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if monitor:
            monitor.stop.set()
        httpd.server_close()


if __name__ == "__main__":
    main()
