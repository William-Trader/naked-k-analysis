"""Walk-forward audit of the native trend score and the existing stance output.

Forecast accuracy and simulated after-cost return are separate fields.
Each 4h block can produce one position from its open to its close. The
simulation uses the first 1h candle's opening and the fourth's closing print.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import random
import statistics
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from nakedk.features import features_from_klines
from nakedk.signals import stance
from nakedk.research_gate import check as research_gate
from nakedk.trend import trend_score

HOUR = 3_600_000
STEP = 4 * HOUR
WEEK = 7 * 24 * HOUR
WARMUP = 200
SYMBOLS = ("BTCUSDT", "ETHUSDT")
COSTS = (12, 20, 32)
MODELS = ("persistence", "ema_align", "legacy_trend", "stance", "symmetric_trend",
          "symmetric_55", "symmetric_65", "symmetric_confirmed",
          "stance_v22", "stance_quality", "stance_continuation")
CANDIDATES = MODELS[4:]


def series(symbol, interval, files, directory=ROOT / "data"):
    path = directory / f"{symbol}_{interval}.json.gz"
    blob = path.read_bytes()
    if hashlib.sha256(blob).hexdigest() != files[path.name]["sha256"]:
        raise ValueError(f"SHA-256 mismatch: {path.name}")
    return json.loads(gzip.decompress(blob))["rows"]


def direction(value):
    return (value > 0) - (value < 0)


def side(value):
    return {"long": 1, "short": -1}.get(value, 0)


def calls(features):
    legacy = trend_score(features, legacy=True)
    score = trend_score(features)
    sym = side(score["always_in"])
    val = score["score"]
    momentum = direction(features["ret4h"])
    original = stance(features)
    base = side(original["direction"])
    return {
        "persistence": momentum,
        "ema_align": {"up": 1, "down": -1}.get(features["trend"], 0),
        "legacy_trend": side(legacy["always_in"]),
        "stance": base,
        "symmetric_trend": sym,
        "symmetric_55": 1 if val >= 55 else -1 if val <= 45 else 0,
        "symmetric_65": 1 if val >= 65 else -1 if val <= 35 else 0,
        "symmetric_confirmed": sym if sym == base else 0,
        "stance_v22": base if research_gate({"features": features})[0] else 0,
        "stance_quality": base if original["confidence"] >= 56 else 0,
        "stance_continuation": base if base and base * features["ema_slope"] > 0 else 0,
    }


def observations(symbol, four_hour, hours, counts):
    hourly = {int(row[0]): row for row in hours}
    out = []
    for i in range(WARMUP - 1, len(four_hour) - 1):
        window = four_hour[i - WARMUP + 1:i + 1]
        signal = int(window[-1][0]) + STEP
        if int(window[0][0]) != signal - WARMUP * STEP or int(four_hour[i + 1][0]) != signal:
            counts["skipped"] += 1
            continue
        fills = [hourly.get(signal + j * HOUR) for j in range(4)]
        if not all(fills):
            counts["skipped"] += 1
            continue
        features = features_from_klines(window, "4h")
        opening, close = float(fills[0][1]), float(fills[-1][4])
        if opening <= 0 or close <= 0:
            counts["skipped"] += 1
            continue
        target = direction(close - float(window[-1][4]))
        out.append({"symbol": symbol, "ts": signal, "target": target,
                    "return_pct": 100 * (close / opening - 1), "calls": calls(features)})
    return out


def block_interval(blocks, seed=20261206):
    if len(blocks) < 5:
        return None
    rng = random.Random(seed)
    values = list(blocks)
    sims = []
    for _ in range(500):
        draw = rng.choices(values, k=len(values))
        n = sum(row[1] for row in draw)
        if n:
            sims.append(sum(row[0] for row in draw) / n)
    if not sims:
        return None
    sims.sort()
    return [round(sims[int(q * (len(sims) - 1))], 4) for q in (0.025, 0.975)]


def metrics(rows, name, cost, *, uncertainty=False):
    trades, confusion, hit_blocks, pnl_blocks = [], defaultdict(int), defaultdict(lambda: [0, 0]), defaultdict(lambda: [0.0, 0])
    for row in rows:
        signal = row["calls"][name]
        if not signal:
            continue
        target = row["target"]
        week = row["ts"] // WEEK
        if target:
            confusion[(signal, target)] += 1
            hit_blocks[week][0] += 100 * (signal == target)
            hit_blocks[week][1] += 1
        gross = signal * row["return_pct"]
        net = gross - cost / 100.0
        trades.append({"signed_ret": net, "hit": net > 0,
                       "direction": "long" if signal == 1 else "short",
                       "hit_stop": False, "setup": None})
        pnl_blocks[week][0] += net
        pnl_blocks[week][1] += 1
    matched = sum(confusion.values())
    hits = confusion[(-1, -1)] + confusion[(1, 1)]
    recalls = []
    for sign in (1, -1):
        denom = confusion[(1, sign)] + confusion[(-1, sign)]
        if denom:
            recalls.append(confusion[(sign, sign)] / denom)
    pnl = [row["signed_ret"] for row in trades]
    return {
        "opportunities": len(rows), "trades": len(trades),
        "coverage_pct": round(100 * len(trades) / max(1, len(rows)), 2),
        "direction_n": matched, "flat_exits": len(trades) - matched,
        "direction_accuracy_pct": round(100 * hits / matched, 2) if matched else None,
        "balanced_accuracy_pct": round(100 * statistics.mean(recalls), 2) if len(recalls) == 2 else None,
        "mean_net_pct": round(statistics.mean(pnl), 4) if pnl else None,
        "net_win_rate_pct": round(100 * sum(x > 0 for x in pnl) / len(pnl), 2) if pnl else None,
        "accuracy_weekly_ci": block_interval(hit_blocks.values()) if uncertainty else None,
        "net_weekly_ci": block_interval(pnl_blocks.values()) if uncertainty else None,
        "call_coverage": {"long": sum(t["direction"] == "long" for t in trades),
                          "short": sum(t["direction"] == "short" for t in trades)},
    }


def evaluate(output, forward_dir=None):
    manifest = json.loads((ROOT / "data/manifest.json").read_text())
    all_rows, counts = [], {"skipped": 0}
    for symbol in SYMBOLS:
        all_rows.extend(observations(symbol, series(symbol, "4h", manifest["files"]),
                                     series(symbol, "1h", manifest["files"]), counts))
    stamps = sorted({row["ts"] for row in all_rows})
    first, second = stamps[len(stamps) // 2], stamps[3 * len(stamps) // 4]
    train = [row for row in all_rows if row["ts"] < first]
    validation = [row for row in all_rows if first <= row["ts"] < second]
    test = [row for row in all_rows if row["ts"] >= second]
    train_stats = {name: metrics(train, name, 12) for name in CANDIDATES}
    val_stats = {name: metrics(validation, name, 12) for name in CANDIDATES}
    eligible = [name for name in CANDIDATES if (
        train_stats[name]["trades"] >= 100 and val_stats[name]["trades"] >= 60
        and val_stats[name]["coverage_pct"] >= 3
        and min(val_stats[name]["call_coverage"].values()) >= 12)]
    selected = max(eligible, key=lambda name: (val_stats[name]["mean_net_pct"],
                    val_stats[name]["balanced_accuracy_pct"] or 0), default=None)
    names = (*MODELS[:4], selected) if selected else MODELS[:4]
    scores = {name: metrics(test, name, 12, uncertainty=True) for name in names}
    stress = {name: {str(cost): metrics(test, name, cost)["mean_net_pct"] for cost in COSTS}
              for name in names}
    split = {symbol: {name: metrics([row for row in test if row["symbol"] == symbol], name, 12)
                     for name in names} for symbol in SYMBOLS}
    approved = bool(selected and all(
        split[symbol][selected]["trades"] >= 40 and split[symbol][selected]["mean_net_pct"] > 0
        for symbol in SYMBOLS) and (scores[selected]["net_weekly_ci"] or [-1])[0] > 0
        and stress[selected]["20"] > 0)
    result = {
        "version": "trend-audit-v1", "horizon": "4h", "cost_bps": 12,
        "source_sha256": {file: info["sha256"] for file, info in manifest["files"].items()},
        "split": {"first_signal_ms": stamps[0], "validation_start_ms": first,
                  "test_start_ms": second, "last_exit_ms": stamps[-1] + STEP,
                  "denominator": len(all_rows), "skipped": counts["skipped"]},
        "selection": {"train": train_stats, "validation": val_stats, "eligible": eligible,
                      "candidate": selected, "passes_promotion": approved},
        "test": scores, "cost_stress_mean_net_pct": stress, "test_by_symbol": split,
    }
    if forward_dir:
        later = json.loads((forward_dir / "manifest.json").read_text())
        forward_rows, missing = [], {"skipped": 0}
        for symbol in SYMBOLS:
            new4 = series(symbol, "4h", later["files"], forward_dir)
            new1 = series(symbol, "1h", later["files"], forward_dir)
            old4 = series(symbol, "4h", manifest["files"])[-WARMUP:]
            samples = observations(symbol, [*old4, *new4], new1, missing)
            forward_rows.extend(row for row in samples if row["ts"] >= later["starts"][symbol])
        result["forward"] = {"manifest": later, "opportunities": len(forward_rows),
            "scores": {name: metrics(forward_rows, name, 12, uncertainty=True) for name in names},
            "note": "Post-snapshot data. Fixed candidate; small sample, no promotion."}
    output.write_text(json.dumps(result, indent=2, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"selected": selected, "promote": approved, "test": scores, "stress": stress}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "results/trend_audit_v1.json")
    parser.add_argument("--forward-dir", type=Path, default=ROOT / "data" / "forward_audit")
    args = parser.parse_args()
    evaluate(args.output, args.forward_dir)
