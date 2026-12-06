"""Freeze a disjoint post-snapshot audit sample using Binance public OHLCV."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import urllib.parse
import urllib.request

# Fixed before inspecting forward returns. Every included bar must close here.
END = 1796486400000  # 2026-12-05 16:00 UTC, last admissible close
BASE = "https://data-api.binance.vision/api/v3/klines"
ROOT = Path(__file__).resolve().parent
STEPS = {"1h": 3_600_000, "4h": 14_400_000}


def fetch(symbol, interval, start):
    step = STEPS[interval]
    rows = []
    while start < END:
        query = urllib.parse.urlencode(dict(symbol=symbol, interval=interval, startTime=start,
                                            endTime=END - 1, limit=1000))
        with urllib.request.urlopen(BASE + "?" + query, timeout=12) as reply:
            chunk = json.load(reply)
        valid = [row for row in chunk if start <= int(row[0]) and int(row[0]) + step <= END]
        if not valid:
            break
        rows += valid
        start = int(valid[-1][0]) + step
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "forward_audit")
    args = parser.parse_args()
    directory = args.output
    directory.mkdir(parents=True, exist_ok=True)
    files = {}
    starts = {}
    for symbol in ("BTCUSDT", "ETHUSDT"):
        for interval, step in STEPS.items():
            name = f"{symbol}_{interval}.json.gz"
            with gzip.open(ROOT / "data" / name, "rt", encoding="utf-8") as file:
                old = json.load(file)["rows"]
            start = int(old[-1][0]) + step
            extension = fetch(symbol, interval, start)
            if not extension or int(extension[0][0]) != start or int(extension[-1][0]) + step != END:
                raise RuntimeError(f"incomplete public data: {name}")
            compressed = gzip.compress(json.dumps({"rows": extension}, separators=(",", ":")).encode(), mtime=0)
            (directory / name).write_bytes(compressed)
            files[name] = {"sha256": hashlib.sha256(compressed).hexdigest(), "rows": len(extension)}
            if interval == "4h":
                starts[symbol] = start
    (directory / "manifest.json").write_text(json.dumps(
        {"source": BASE, "ends_before_ms": END, "starts": starts, "files": files},
        sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
