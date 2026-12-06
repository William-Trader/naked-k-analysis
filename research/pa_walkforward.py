"""Freeze evidence, compare profiles on rolling OOS folds, and export ledgers."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import random
import statistics
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from nakedk.price_action import HOUR, STEP, WARMUP, context, load_protocol
from research.pa_execution import Market, max_drawdown, run_book, summarize

DAY = 24 * HOUR
WEEK = 7 * DAY
PRIMARY = ("BTCUSDT", "ETHUSDT")
TRANSFER = ("SOLUSDT", "BNBUSDT")
CASH = "cash"


def load(directory, symbol, interval, manifest):
    name = f"{symbol}_{interval}.json.gz"
    data = (directory / name).read_bytes()
    info = manifest["files"][name]
    if hashlib.sha256(data).hexdigest() != info["sha256"]:
        raise ValueError(f"hash mismatch: {name}")
    rows = json.loads(gzip.decompress(data))["rows"]
    if len(rows) != info["rows"]:
        raise ValueError(f"row count mismatch: {name}")
    out = []
    unit = STEP if interval == "4h" else HOUR
    for row in rows:
        event = [int(row[0]), *map(float, row[1:6])]
        ts, o, h, low, close, vol = event
        if (ts % unit or (out and ts <= out[-1][0])
                or not all(math.isfinite(v) for v in event[1:])
                or not 0 < low <= min(o, close) <= max(o, close) <= h or vol < 0):
            raise ValueError(f"invalid candle: {name} {ts}")
        out.append(event)
    return out


def evidence(rows):
    out = {}
    for end in range(WARMUP, len(rows) + 1):
        observed = context(rows[end - WARMUP:end])
        out[rows[end - 1][0] + STEP] = observed
    return out


def stage(directory, symbols, warmup=None):
    manifest = json.loads((directory / "manifest.json").read_text())
    markets = {}
    for symbol in symbols:
        rows4 = load(directory, symbol, "4h", manifest)
        rows1 = load(directory, symbol, "1h", manifest)
        if warmup:
            previous = warmup[symbol]
            rows4 = [*previous[-WARMUP:], *rows4]
        markets[symbol] = Market.build(rows1, evidence(rows4))
    return markets, manifest


def windows(start, end, walk):
    """Only complete and non-overlapping test periods are emitted."""
    train, val, test = (walk[key] * DAY for key in
                         ("training_days", "validation_days", "test_days"))
    while start + train + val + test <= end:
        a = start + train
        b = a + val
        yield (start, a, b, b + test)
        start += test


def simulate(markets, profile, start, end, spec, embargo, slip=None):
    if slip is None:
        slip = spec["slippage_bps_each_side"]
    books = {symbol: run_book(market, profile, start, end, risk_pct=spec["risk_pct"],
                              commission_bps=spec["fee_bps_each_side"], slip_bps=slip,
                              embargo_hours=embargo)
             for symbol, market in markets.items()}
    totals, timeline = summarize(books)
    totals["by_symbol"] = {
        symbol: summarize({symbol: book})[0] for symbol, book in books.items()
    }
    return totals, timeline, books


def choose(markets, profiles, train, valid, spec, embargo):
    """Training and validation only. Return cash when a gate is not satisfied."""
    rules = spec["walk_forward"]
    attempts = {}
    winners = []
    base_slip = spec["slippage_bps_each_side"]
    stress_slip = min(spec["stress_slippage_each_side"])
    for name, profile in profiles.items():
        t, _, _ = simulate(markets, profile, *train, spec, embargo)
        v, _, _ = simulate(markets, profile, *valid, spec, embargo)
        stress, _, _ = simulate(markets, profile, *valid, spec, embargo, stress_slip)
        reasons = []
        if t["trades"] < rules["minimum_training_trades"] or v["trades"] < rules["minimum_validation_trades"]:
            reasons.append("sample")
        if min(row["trades"] for row in v["by_symbol"].values()) < rules["minimum_validation_each_symbol"]:
            reasons.append("asset_coverage")
        if t["return_pct"] <= 0 or v["return_pct"] <= 0:
            reasons.append("non_positive")
        if stress["return_pct"] <= 0:
            reasons.append("cost")
        attempts[name] = {
            "train_n": t["trades"], "validation_n": v["trades"],
            "train_return_pct": t["return_pct"], "validation_return_pct": v["return_pct"],
            "validation_drawdown_pct": v["drawdown_pct"],
            "validation_stress_pct": stress["return_pct"], "rejected": reasons,
            "validation_base_cost_bps": 2 * (spec["fee_bps_each_side"] + base_slip),
        }
        if not reasons:
            # Prefer net validation return after stressed costs, with a
            # drawdown penalty and deterministic tie-breaking.
            winners.append((stress["return_pct"] - .35 * stress["drawdown_pct"],
                            v["trades"], name))
    return max(winners)[2] if winners else CASH, attempts


def stitched(curves):
    level = 1.0
    combined = []
    for curve in curves:
        combined.extend((ts, level * value) for ts, value in (curve if not combined else curve[1:]))
        level *= curve[-1][1]
    return combined


def weekly_delta(left, right):
    """Paired UTC-week block bootstrap over contemporaneous book increments."""
    blocks = defaultdict(float)
    for sign, curve in ((1, left), (-1, right)):
        for (prev, value), (now, new) in zip(curve, curve[1:]):
            if value and now > prev:
                blocks[(now - 1) // WEEK] += sign * 100 * (new / value - 1)
    if len(blocks) < 8:
        return None
    rng = random.Random(9134)
    values = list(blocks.values())
    samples = sorted(statistics.mean(rng.choices(values, k=len(values))) for _ in range(600))
    return {"weeks": len(values), "weekly_mean_pp": round(statistics.mean(values), 4),
            "ci95": [round(samples[int(q * (len(samples) - 1))], 4) for q in (.025, .975)]}


def compact_curve(curve):
    """Daily points plus every fold's terminal value; reported drawdown uses all hours."""
    return [[ts, round(value, 6)] for i, (ts, value) in enumerate(curve)
            if i in (0, len(curve) - 1) or ts % DAY == 0]


def run(config, output, ledger_path=None):
    spec, profiles, config_hash = load_protocol(config)
    original_dir = ROOT / "data"
    forward_dir = original_dir / "forward_audit"
    markets, original = stage(original_dir, PRIMARY)
    external, other = stage(original_dir / "transfer_pa", TRANSFER)
    warmup = {symbol: load(original_dir, symbol, "4h", original) for symbol in PRIMARY}
    future, forward = stage(forward_dir, PRIMARY, warmup)
    earliest = max(max(m.hours[0][0], min(ts for ts, row in m.evidence.items() if row["ready"]))
                   for m in markets.values())
    end = min(m.hours[-1][0] + HOUR for m in markets.values())
    last_hour = 48  # common embargo covers every permitted holding period
    costs = [spec["slippage_bps_each_side"], *spec["stress_slippage_each_side"]]
    fee = spec["fee_bps_each_side"]
    spend = lambda slip: str(2 * (fee + slip))
    labels = {name: profile.label for name, profile in profiles.items()}
    all_curves = defaultdict(list)
    totals = defaultdict(Counter)
    folds = []
    ledger = []

    for fold, (start, split, test_start, test_end) in enumerate(windows(earliest, end, spec["walk_forward"]), 1):
        chosen, decision = choose(markets, profiles, (start, split), (split, test_start), spec, last_hour)
        comparisons = {}
        for slip in costs:
            reports = {}
            for family, profile in (("selected", profiles.get(chosen)), ("legacy", profiles["legacy"])):
                metrics, curve, books = simulate(markets, profile, test_start, test_end, spec, last_hour, slip)
                key = (family, spend(slip))
                all_curves[key].append(curve)
                totals[key].update({"trades": metrics["trades"], "positive_folds": int(metrics["return_pct"] > 0)})
                reports[family] = metrics
                if slip == costs[0]:
                    ledger.extend({"fold": fold, "book": family, "profile": chosen if family == "selected" else "legacy",
                                   "symbol": symbol, **trade}
                                  for symbol, book in books.items() for trade in book["ledger"])
            comparisons[spend(slip)] = reports
        folds.append({"fold": fold, "train_start": start, "validation_start": split,
                      "test_start": test_start, "test_end": test_end, "profile": chosen,
                      "selection": decision, "tests": comparisons})

    if not folds:
        raise ValueError("settings leave no complete test fold")
    summary = {}
    for slip in costs:
        key = spend(slip)
        curves = {name: stitched(all_curves[(name, key)]) for name in ("selected", "legacy")}
        summary[key] = {
            **{name: {**dict(totals[(name, key)]),
                      "return_pct": round(100 * (curve[-1][1] - 1), 4),
                      "drawdown_pct": max_drawdown([point[1] for point in curve]),
                      "daily_equity": compact_curve(curve)}
               for name, curve in curves.items()},
            "paired": weekly_delta(curves["selected"], curves["legacy"]),
        }

    walk = spec["walk_forward"]
    final_start = end - (walk["training_days"] + walk["validation_days"]) * DAY
    final_split = end - walk["validation_days"] * DAY
    frozen, selected_by = choose(markets, profiles, (final_start, final_split), (final_split, end), spec, last_hour)
    final_tests = {}
    comparisons = {}
    for cohort, group in (("transfer_assets", external), ("later_dates", future)):
        begin = max(m.hours[0][0] for m in group.values())
        until = min(m.hours[-1][0] + HOUR for m in group.values())
        activity = {}
        for slip in costs:
            activity[spend(slip)] = {}
            for label, fixed in (("selected", frozen), ("legacy", "legacy")):
                metrics, _, books = simulate(group, profiles.get(fixed), begin, until, spec, last_hour, slip)
                activity[spend(slip)][label] = metrics
                if slip == costs[0]:
                    ledger.extend({"fold": cohort, "book": label, "profile": fixed,
                                   "symbol": symbol, **trade}
                                  for symbol, book in books.items() for trade in book["ledger"])
        final_tests[cohort] = {"start": begin, "end": until, "results": activity}
        comparisons[cohort] = {
            name: {spend(slip): simulate(group, profile, begin, until, spec, last_hour, slip)[0]
                   for slip in costs}
            for name, profile in profiles.items()
        }

    base = spend(costs[0])
    stressed = spend(costs[1])
    checks = {
        "selected_profile": frozen != CASH,
        "rolling_trade_count": summary[base]["selected"]["trades"] >= 100,
        "rolling_cost_stress": summary[stressed]["selected"]["return_pct"] > 0,
        "paired_week_interval": (summary[base]["paired"] or {"ci95": [-1]})["ci95"][0] > 0,
        "transfer_and_forward": all(
            report["results"][base]["selected"]["trades"] >= 20
            and report["results"][stressed]["selected"]["return_pct"] > 0
            for report in final_tests.values()),
    }
    ledger_bytes = (json.dumps(ledger, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    ledger_meta = {"rows": len(ledger), "cost_bps": base,
                   "sha256": hashlib.sha256(ledger_bytes).hexdigest()}
    report = {"schema": "pa-walk-forward/v1", "protocol": spec, "protocol_sha256": config_hash,
              "study": {"primary": original, "transfer": other, "later": forward,
                        "base_cost_bps": base, "stress_cost_bps": [spend(s) for s in costs[1:]],
                        "embargo_hours": last_hour},
              "labels": labels, "folds": folds, "summary": summary, "ledger": ledger_meta,
              "frozen": {"profile": frozen, "train_start": final_start, "validation_start": final_split,
                         "frozen_at": end, "selection": selected_by, "external": final_tests},
              "profile_comparisons": comparisons,
              "promotion": {"eligible": all(checks.values()), "checks": checks}}
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n",
                      encoding="utf-8")
    if ledger_path:
        ledger_path.write_bytes(ledger_bytes)
    print(f"folds={len(folds)}, frozen={frozen}, eligible={report['promotion']['eligible']}")
    for cost, results in summary.items():
        print(cost, {name: (results[name]["trades"], results[name]["return_pct"]) for name in ("selected", "legacy")})
    print("external", {name: {profile: (row["trades"], row["return_pct"]) for profile, row in value["results"][base].items()}
                       for name, value in final_tests.items()})
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "results" / "pa_walk_forward_v1.json")
    parser.add_argument("--ledger", type=Path, help="write reproduced research trades as JSON")
    args = parser.parse_args()
    run(args.config, args.output, args.ledger)
