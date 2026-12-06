"""Fetch the fixed Binance 1m research interval and emit content hashes."""
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

BASE = "https://data-api.binance.vision/api/v3/klines"
STEP = 60_000
START = int(datetime(2026, 10, 5, tzinfo=timezone.utc).timestamp() * 1000)
END = int(datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp() * 1000)
ROOT = Path(__file__).resolve().parent / "data" / "decision"


def fetch(symbol):
    rows = []
    for start in range(START, END, 1000 * STEP):
        query = urlencode({"symbol": symbol, "interval": "1m", "startTime": start,
                           "endTime": END - 1, "limit": 1000})
        with urlopen(f"{BASE}?{query}", timeout=15) as reply:
            rows.extend(row[:6] for row in json.load(reply))
    if [row[0] for row in rows] != list(range(START, END, STEP)):
        raise ValueError(f"incomplete {symbol} history")
    content = gzip.compress(json.dumps(rows, separators=(",", ":")).encode(), mtime=0)
    name = f"{symbol}_1m.json.gz"
    (ROOT / name).write_bytes(content)
    return name, {"rows": len(rows), "sha256": hashlib.sha256(content).hexdigest()}


if __name__ == "__main__":
    ROOT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        files = dict(pool.map(fetch, ("BTCUSDT", "ETHUSDT")))
    (ROOT / "manifest.json").write_text(json.dumps(
        {"base": BASE, "start": START, "end": END, "files": files}, indent=2) + "\n")
