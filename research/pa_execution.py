"""Hourly research execution, using 4h proposals strictly after their close."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
import statistics

from nakedk.price_action import HOUR, Profile, select


@dataclass
class Market:
    hours: list
    evidence: dict
    times: list

    @classmethod
    def build(cls, hours, evidence):
        return cls(hours, evidence, [row[0] for row in hours])


def _exit(side, stop, target, row):
    """Return fill price, reason, clock. An in-range double touch is stop-first."""
    ts, opening, high, low, *_ = row
    if side * (opening - stop) <= 0:
        return opening, "stop_gap", ts
    if side * (opening - target) >= 0:
        return target, "target_gap", ts
    stopped = low <= stop if side == 1 else high >= stop
    reached = high >= target if side == 1 else low <= target
    if stopped:
        return stop, "double_touch" if reached else "stop", ts + HOUR
    if reached:
        return target, "target", ts + HOUR
    return None


def run_book(market: Market, profile: Profile | None, start: int, end: int, *,
             risk_pct: float, commission_bps: float, slip_bps: float,
             embargo_hours: int, capital=10_000) -> dict:
    """One capped position per symbol; stops and fees are simulated per fill."""
    cash = capital
    commission, slip = commission_bps / 10_000, slip_bps / 10_000
    low = bisect_left(market.times, start)
    high = bisect_left(market.times, end)
    hours = market.hours[low:high]
    last = start - HOUR
    live = None
    ledger = []
    curve = [(start, float(capital))]
    events = Counter()

    def value_at(price, position):
        actual = price * (1 - position["side"] * slip)
        gross = position["side"] * (actual - position["entry"]) * position["qty"]
        charges = (position["entry"] + actual) * position["qty"] * commission
        return actual, gross, charges

    def finalize(exit_at, why, mark):
        nonlocal live, cash
        actual, gross, charges = value_at(mark, live)
        net = gross - charges
        cash += net
        events[why] += 1
        ledger.append({
            "signal_at": live["entry_at"], "entry_at": live["entry_at"],
            "exit_at": exit_at, "setup": live["setup"],
            "quality": live["quality"], "side": live["side"], "entry": live["entry"],
            "stop": live["stop"], "target": live["target"], "exit": actual, "reason": why,
            "qty": live["qty"], "net": net, "commission": charges,
            "slippage": live["qty"] * (abs(live["entry"] - live["opening"]) + abs(actual - mark)),
            "risk": live["risk"], "r": net / live["risk"],
        })
        live = None

    ready_before = end - embargo_hours * HOUR
    for i, row in enumerate(hours):
        ts, opening, _, _, close, *_ = row
        gap = ts > last + HOUR
        occupied = live is not None
        if gap:
            events["missing_hours"] += (ts - last) // HOUR - 1
            if occupied:
                finalize(ts, "data_gap", opening)
        evidence = market.evidence.get(ts)
        if evidence is not None and ts < ready_before:
            events["opportunities"] += 1
            if profile:
                decision = select(evidence, profile)
                name = decision.get("setup")
                if not name:
                    events[decision["reason"]] += 1
                elif occupied:
                    events["occupied"] += 1
                else:
                    sign = 1 if decision["side"] == "long" else -1
                    prices = (decision["reference_price"], decision["indicative_stop"],
                              decision["indicative_target"])
                    ref, stop, target = prices
                    entry = opening * (1 + sign * slip)
                    stop_fill = stop * (1 - sign * slip)
                    cost_to_stop = sign * (entry - stop_fill) + (entry + stop_fill) * commission
                    if (abs(opening - ref) > evidence["atr"] * profile.max_gap_atr
                            or min(entry, stop, target) <= 0 or sign * (opening - stop) <= 0
                            or sign * (target - entry) <= 0):
                        events["opening_gap"] += 1
                    elif cash <= 0 or cost_to_stop <= 0:
                        events["risk_rejected"] += 1
                    else:
                        size = min(cash * risk_pct / (100 * cost_to_stop),
                                   cash / (entry * (1 + commission)))
                        live = {"entry_at": ts, "opening": opening, "entry": entry, "side": sign,
                                "qty": size, "risk": size * cost_to_stop, "stop": stop,
                                "target": target, "setup": name, "quality": decision["quality"]}
                        events["opened"] += 1
        if live:
            match = _exit(live["side"], live["stop"], live["target"], row)
            if match:
                mark, why, at = match
                finalize(at, why, mark)
            elif ts + HOUR - live["entry_at"] >= profile.hold_hours * HOUR:
                finalize(ts + HOUR, "timeout", close)
            elif i == len(hours) - 1:
                finalize(ts + HOUR, "last_observed_close", close)
        if live:
            _, gross, charges = value_at(close, live)
            equity = cash + gross - charges
        else:
            equity = cash
        curve.append((ts + HOUR, equity))
        last = ts

    events["missing_hours"] += max(0, (end - last - HOUR) // HOUR)
    if curve[-1][0] < end:
        curve.append((end, cash))
    return {"events": dict(events), "ledger": ledger, "curve": curve, "capital": capital}


def max_drawdown(values):
    peak = values[0]
    deepest = 0
    for value in values:
        peak = max(peak, value)
        deepest = max(deepest, 1 - value / peak if peak else 0)
    return round(100 * deepest, 4)


def summarize(books):
    """Account return based on hourly mark-to-market across equal cash sleeves."""
    net = []
    gain, loss = 0.0, 0.0
    cash = 0.0
    counts = Counter()
    changes = Counter()
    for book in books.values():
        cash += book["capital"]
        counts.update(book["events"])
        for trade in book["ledger"]:
            net.append(trade["r"])
            gain += max(0, trade["net"])
            loss -= min(0, trade["net"])
        positions = iter(book["curve"])
        _, prev = next(positions)
        for ts, value in positions:
            changes[ts] += value - prev
            prev = value
    timeline = [(min(book["curve"][0][0] for book in books.values()), 1.0)]
    value = cash
    for ts, change in sorted(changes.items()):
        value += change
        timeline.append((ts, value / cash))
    return {"trades": len(net), "mean_r": round(statistics.mean(net), 4) if net else None,
            "win_pct": round(100 * sum(x > 0 for x in net) / len(net), 2) if net else None,
            "return_pct": round(100 * (timeline[-1][1] - 1), 4),
            "drawdown_pct": max_drawdown([item[1] for item in timeline]),
            "profit_factor": round(gain / loss, 4) if loss else None,
            "counts": dict(counts)}, timeline
