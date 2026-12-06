"""Verified local market history and point-in-time chart replay."""
from __future__ import annotations

from bisect import bisect_right
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path

from . import analysis, decision_rules as rules, symbol_params
from .bars import INTERVAL_MS

ROOT = Path(__file__).resolve().parents[1] / "research" / "data" / "decision"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
INTERVALS = ("1m", "5m", "15m", "30m", "1h", "4h")


@lru_cache(maxsize=2)
def minute_archive(symbol):
    if symbol not in SYMBOLS:
        raise ValueError("unsupported archive symbol")
    filename = f"{symbol}_1m.json.gz"
    manifest = json.loads((ROOT / "manifest.json").read_text())
    content = (ROOT / filename).read_bytes()
    if hashlib.sha256(content).hexdigest() != manifest["files"][filename]["sha256"]:
        raise ValueError("archive checksum mismatch")
    rows = rules.market_bars(json.loads(gzip.decompress(content)), rules.MINUTE, manifest["end"])
    if not rows or len(rows) != manifest["files"][filename]["rows"] or not rules.contiguous(rows, rules.MINUTE):
        raise ValueError("archive bars are missing")
    return rows


@lru_cache(maxsize=12)
def archive(symbol, interval):
    if interval not in INTERVALS:
        raise ValueError("unsupported archive interval")
    source = minute_archive(symbol)
    return source if interval == "1m" else rules.aggregate(source, INTERVAL_MS[interval] // rules.MINUTE)


def catalog(symbol, interval):
    rows = archive(symbol, interval)
    step = INTERVAL_MS[interval]
    return {"symbol": symbol, "interval": interval, "step": step, "first": rows[59][0] + step,
            "last": rows[-1][0] + step, "source": "Binance Spot · SHA-256 冻结数据"}


def frame(symbol, interval, at):
    bounds = catalog(symbol, interval)
    step = bounds["step"]
    if not bounds["first"] <= at <= bounds["last"] or at % step:
        raise ValueError("cursor outside archive")
    rows = archive(symbol, interval)
    index = bisect_right(rows, at - step, key=lambda x: x[0])
    params = symbol_params.get(symbol)
    values = analysis.analyze_interval(symbol, interval, rows[max(0, index - 300):index],
                                       params, now_ms=at, track_history=False)
    one = minute_archive(symbol)
    there = bisect_right(one, at - rules.MINUTE, key=lambda x: x[0])
    event = rules.observe(one[max(0, there - rules.WINDOW):there], at, archive(symbol, "4h"))
    return {**bounds, "at": at, "data": values, "decision": event}
