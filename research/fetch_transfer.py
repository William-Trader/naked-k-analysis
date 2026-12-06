"""Freeze Binance data for SOL and BNB, which are excluded from selection."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
from urllib.parse import urlencode

from fetch_history import _get

ROOT = Path(__file__).resolve().parent
SOURCE = "https://data-api.binance.vision/api/v3/klines"
OUT = ROOT / "data" / "transfer_pa"


def freeze(start, end, symbol, interval, step):
    filename = f"{symbol}_{interval}.json.gz"
    rows = []
    for cursor in range(start, end, 1000 * step):
        batch_end = min(end, cursor + 1000 * step)
        query = urlencode(dict(symbol=symbol, interval=interval, startTime=cursor,
                               endTime=batch_end - 1, limit=1000))
        batch = _get(f"{SOURCE}?{query}")
        rows.extend([int(row[0]), *map(float, row[1:6])]
                    for row in batch if cursor <= int(row[0]) and int(row[0]) + step <= batch_end)
    actual = [row[0] for row in rows]
    if not rows or actual != sorted(set(actual)):
        raise ValueError(f"missing, duplicate, or out-of-order data: {filename}")
    payload = gzip.compress(json.dumps({"rows": rows}, separators=(",", ":")).encode(), mtime=0)
    (OUT / filename).write_bytes(payload)
    return filename, {"sha256": hashlib.sha256(payload).hexdigest(), "rows": len(rows),
                      "expected_rows": (end - start) // step}


if __name__ == "__main__":
    with gzip.open(ROOT / "data" / "BTCUSDT_4h.json.gz", "rt", encoding="utf-8") as file:
        original = json.load(file)["rows"]
    start = int(original[0][0])
    end = int(original[-1][0]) + 14_400_000
    OUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(freeze, start, end, symbol, interval, step)
                for symbol in ("SOLUSDT", "BNBUSDT")
                for interval, step in (("1h", 3_600_000), ("4h", 14_400_000))]
        files = dict(job.result() for job in jobs)
    (OUT / "manifest.json").write_text(json.dumps(
        {"source": SOURCE, "start_ms": start, "end_ms": end, "files": files},
        sort_keys=True, indent=2) + "\n", encoding="utf-8")
