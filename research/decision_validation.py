"""Fixed-rule event replay on BTC/ETH, separate from the 4H walk-forward."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import mean
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nakedk import chart_archive as source, decision_rules as rules


def collect(symbol):
    rows = source.minute_archive(symbol)
    higher = source.archive(symbol, "4h")
    last = {}
    for idx in range(239, len(rows) - 32):
        at = rows[idx][0] + rules.MINUTE
        snapshot = rules.observe(rows[max(0, idx - rules.WINDOW + 1):idx + 1], at, higher)
        events = rules.select_events(snapshot["events"], last, at)
        if not events:
            continue
        for event in events:
            last[event["kind"], event["side"]] = at
        snapshot["events"] = events
        record = {"symbol": symbol, "at": at, "kinds": [event["kind"] for event in events],
                  "direction_conflict": len({event["side"] for event in events}) > 1}
        # Production waits three seconds after close before querying, plus provider latency.
        record["costs"] = {str(cost): rules.evaluate(snapshot, at + 5_000,
                           rows[idx + 1:idx + 33], at + 32 * rules.MINUTE, cost)
                           for cost in (12, 20)}
        yield record


def aggregate(rows, cost):
    fills = [row["costs"][cost] for row in rows if row["costs"][cost]["status"] == "settled"]
    exits = Counter(fill["reason"] for fill in fills)
    outcomes = Counter(row["costs"][cost]["status"] for row in rows)
    return {"events": len(rows), "trades": len(fills), "outcomes": dict(outcomes),
            "win_pct": round(100 * mean(fill["net_r"] > 0 for fill in fills), 2) if fills else None,
            "mean_net_r": round(mean(fill["net_r"] for fill in fills), 4) if fills else None,
            "mean_net_bps": round(mean(fill["net_bps"] for fill in fills), 3) if fills else None,
            "exit_reasons": dict(exits)}


def report():
    rows = sorted((r for symbol in source.SYMBOLS for r in collect(symbol)),
                  key=lambda row: (row["at"], row["symbol"]))
    manifest = json.loads((source.ROOT / "manifest.json").read_text())
    middle = (manifest["start"] + manifest["end"]) // 2
    groups = defaultdict(list)
    daily = defaultdict(list)
    for row in rows:
        segment = "first_14d" if row["at"] < middle else "later_14d"
        groups["all"].append(row)
        groups[segment].append(row)
        groups[segment + "/" + row["symbol"]].append(row)
        for kind in row["kinds"]:
            groups["event/" + kind].append(row)
        daily[datetime.fromtimestamp(row["at"]/1000, timezone.utc).strftime("%Y-%m-%d")].append(row)
    return {"schema": "pa-decision-report/1", "version": rules.VERSION, "manifest": manifest,
            "split_at": middle, "limits": {"horizon_minutes": rules.HORIZON,
            "simulated_observation_delay_ms": 5000, "target_r": 1.5, "costs_bps": [12, 20]},
            "groups": {name: {str(c): aggregate(group, str(c)) for c in (12, 20)}
                       for name, group in sorted(groups.items())},
            "utc_days": {day: aggregate(group, "12") for day, group in sorted(daily.items())}}


if __name__ == "__main__":
    path = Path(__file__).parent / "results" / "decision_events_v1.json"
    path.write_text(json.dumps(report(), indent=2, ensure_ascii=False) + "\n")
