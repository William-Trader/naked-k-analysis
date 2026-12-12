# -----------------------------------------------------------------
# nakedk/llm_usage.py - per-caller token ledger (stdlib only)
# (c) 2026 William-Trader (https://github.com/William-Trader)
# SPDX-License-Identifier: LicenseRef-NKA-Personal-1.0
# -----------------------------------------------------------------
# -*- coding: utf-8 -*-
"""Append-only token ledger for the optional LLM layer.

Every :func:`nakedk.llm.chat` call appends one JSON line:

    {"ts": 1797074704000, "caller": "annotate", "model": "deepseek-flash",
     "ok": true, "prompt": 812, "completion": 233, "total": 1045,
     "cached": 0, "ms": 1420}

Design rules
------------
* Accounting must never break an LLM call: every failure is swallowed.
* Only counters and the caller label are stored - never prompt or response
  text, never the API key.
* Append-only JSONL, rotated at 4 MiB into a single ``.1`` generation.
* Windows are resolved from ``ts`` so the ledger needs no database.
"""
from __future__ import annotations

import json
import os
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join(ROOT, "state", "llm_usage.jsonl")
MAX_BYTES = 4 * 1024 * 1024
WINDOWS = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400, "all": None}
DEFAULT_WINDOW = "7d"
_LOCK = threading.RLock()


def path() -> str:
    return os.environ.get("NK_LLM_USAGE") or DEFAULT_PATH


def _off() -> bool:
    return (os.environ.get("NK_LLM_USAGE") or "").strip().lower() in ("off", "0", "none")


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _cached_tokens(usage: dict) -> int:
    """DeepSeek reports prompt_cache_hit_tokens, OpenAI nests cached_tokens."""
    hit = usage.get("prompt_cache_hit_tokens")
    if hit is None:
        details = usage.get("prompt_tokens_details")
        hit = details.get("cached_tokens") if isinstance(details, dict) else 0
    return _int(hit)


def record(caller, model=None, usage=None, ok=True, latency_ms=None, error=None):
    """Append one accounting row. Returns the row (or None when disabled)."""
    if _off():
        return None
    usage = usage if isinstance(usage, dict) else {}
    prompt = _int(usage.get("prompt_tokens"))
    completion = _int(usage.get("completion_tokens"))
    row = {
        "ts": int(time.time() * 1000),
        "caller": (str(caller or "chat"))[:32],
        "model": str(model or "")[:48],
        "ok": bool(ok),
        "prompt": prompt,
        "completion": completion,
        "total": _int(usage.get("total_tokens")) or (prompt + completion),
        "cached": _cached_tokens(usage),
        "ms": _int(latency_ms) if latency_ms is not None else None,
    }
    if error:
        row["error"] = str(error)[:120]
    p = path()
    try:
        with _LOCK:
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            try:
                if os.path.exists(p) and os.path.getsize(p) > MAX_BYTES:
                    os.replace(p, p + ".1")
            except OSError:
                pass
            with open(p, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return row
    return row


def rows(since_ms=0):
    """Yield ledger rows newer than ``since_ms`` (bad lines skipped)."""
    p = path()
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if _int(row.get("ts")) < since_ms:
                    continue
                yield row
    except OSError:
        return


def _bucket() -> dict:
    return {"requests": 0, "ok": 0, "failed": 0, "prompt_tokens": 0,
            "completion_tokens": 0, "total_tokens": 0, "cached_tokens": 0,
            "_ms": 0}


def _add(bucket, row):
    bucket["requests"] += 1
    if row.get("ok"):
        bucket["ok"] += 1
    else:
        bucket["failed"] += 1
    bucket["prompt_tokens"] += _int(row.get("prompt"))
    bucket["completion_tokens"] += _int(row.get("completion"))
    bucket["total_tokens"] += _int(row.get("total"))
    bucket["cached_tokens"] += _int(row.get("cached"))
    bucket["_ms"] += _int(row.get("ms"))


def _finish(bucket, total_tokens):
    bucket["avg_latency_ms"] = (round(bucket.pop("_ms") / bucket["requests"])
                               if bucket["requests"] else 0)
    bucket["share"] = (round(bucket["total_tokens"] * 100.0 / total_tokens, 1)
                       if total_tokens else 0.0)
    bucket["cache_hit_rate"] = (round(bucket["cached_tokens"] * 100.0
                                      / bucket["prompt_tokens"], 1)
                               if bucket["prompt_tokens"] else 0.0)
    return bucket


def summary(window=DEFAULT_WINDOW) -> dict:
    """Aggregate the ledger into totals, per-caller, per-model and per-day."""
    window = window if window in WINDOWS else DEFAULT_WINDOW
    span = WINDOWS[window]
    now = int(time.time() * 1000)
    since = now - span * 1000 if span else 0
    totals = _bucket()
    callers, models, days = {}, {}, {}
    for row in rows(since):
        _add(totals, row)
        _add(callers.setdefault(row.get("caller") or "chat", _bucket()), row)
        _add(models.setdefault(row.get("model") or "unknown", _bucket()), row)
        stamp = time.strftime("%Y-%m-%d", time.localtime(_int(row.get("ts")) / 1000))
        _add(days.setdefault(stamp, _bucket()), row)
    total_tokens = totals["total_tokens"]
    _finish(totals, total_tokens)
    for group in (callers, models, days):
        for value in group.values():
            _finish(value, total_tokens)
    p = path()
    ledger = {"file": os.path.basename(p), "exists": os.path.exists(p),
              "rows": totals["requests"]}
    try:
        ledger["bytes"] = os.path.getsize(p)
    except OSError:
        ledger["bytes"] = 0
    return {
        "window": window,
        "since": since,
        "now": now,
        "ledger": ledger,
        "totals": totals,
        "by_caller": [{"caller": k, **v} for k, v in
                      sorted(callers.items(), key=lambda kv: -kv[1]["total_tokens"])],
        "by_model": [{"model": k, **v} for k, v in
                     sorted(models.items(), key=lambda kv: -kv[1]["total_tokens"])],
        "daily": [{"date": k, **v} for k, v in sorted(days.items())],
    }
