"""Causal closed-candle rules shared by the live decision worker and replay."""
from __future__ import annotations

import math
from bisect import bisect_right
from statistics import median

MINUTE = 60_000
WINDOW = 480
VERSION = "pa-decision/1"
COOLDOWN = {"shock": 5, "failed_breakout": 15, "breakout": 15, "regime": 45}
HORIZON = 30


def market_bars(raw, step, end):
    """Return validated OHLCV rows strictly closed at or before end."""
    bars = {}
    for row in raw:
        if len(row) < 6:
            continue
        try:
            ts = int(row[0])
            o, h, l, c, v = map(float, row[1:6])
        except (TypeError, ValueError, OverflowError):
            continue
        if (ts < 0 or ts % step or ts + step > end
                or not all(math.isfinite(x) for x in (o, h, l, c, v))
                or not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0):
            continue
        parsed = (ts, o, h, l, c, v)
        if ts in bars and bars[ts] != parsed:
            raise ValueError("conflicting closed candles")
        bars[ts] = parsed
    return [bars[t] for t in sorted(bars)]


def contiguous(rows, step):
    return all(b[0] - a[0] == step for a, b in zip(rows, rows[1:]))


def aggregate(rows, minutes):
    """UTC bins, requiring every constituent bar; gaps cannot make a signal."""
    step = minutes * MINUTE
    result = []
    i = 0
    while i + minutes <= len(rows):
        if rows[i][0] % step:
            i += 1
            continue
        chunk = rows[i:i + minutes]
        if chunk[-1][0] == chunk[0][0] + step - MINUTE and contiguous(chunk, MINUTE):
            result.append((chunk[0][0], chunk[0][1], max(k[2] for k in chunk),
                           min(k[3] for k in chunk), chunk[-1][4], sum(k[5] for k in chunk)))
        i += minutes
    return result


def _regime(bars):
    closes = [bar[4] for bar in bars[-13:]]
    change = closes[-1] - closes[0]
    travelled = sum(abs(b - a) for a, b in zip(closes, closes[1:]))
    scale = median(k[2] - k[3] for k in bars[-13:-1])
    efficiency = abs(change) / travelled if travelled else 0.0
    if efficiency < .46 or abs(change) < 1.5 * scale:
        return "range", efficiency
    return ("up" if change > 0 else "down"), efficiency


def _event(kind, side, minutes, facts):
    return {"kind": kind, "side": side, "minutes": minutes, "facts": facts}


def observe(rows, end, higher=()):
    """Evaluate the current 1m close, completed 5m structure and 15m regime."""
    idx = bisect_right(rows, end - MINUTE, key=lambda r: r[0])
    samples = rows[max(0, idx - WINDOW):idx]
    if len(samples) < 240 or samples[-1][0] + MINUTE != end or not contiguous(samples, MINUTE):
        return None
    events = []
    bar = samples[-1]
    reference = samples[-61:-1]
    baseline = median((b[2] - b[3]) / b[4] for b in reference)
    previous = samples[-2][4]
    move = bar[4] / previous - 1
    volume_ref = median(k[5] for k in reference)
    volume_ratio = bar[5] / volume_ref if volume_ref else 0
    shock_limit = max(.003, 4 * baseline)
    if abs(move) >= shock_limit and (volume_ratio >= 1.5 or abs(move) >= 1.5 * shock_limit):
        events.append(_event("shock", 1 if move > 0 else -1, 1,
                             {"change_bps": round(move * 10_000, 2),
                              "threshold_bps": round(shock_limit * 10_000, 2),
                              "volume_ratio": round(volume_ratio, 2)}))
    if end % (5 * MINUTE) == 0:
        five = aggregate(samples[-65:], 5)
        prev, signal = five[:-1], five[-1]
        high, low = max(k[2] for k in prev), min(k[3] for k in prev)
        threshold = max(.00025 * signal[4], .12 * median(k[2]-k[3] for k in prev))
        close = signal[4]
        sweep_low, sweep_high = signal[3] < low - threshold, signal[2] > high + threshold
        if close > high + threshold or close < low - threshold:
            side = 1 if close > high else -1
            events.append(_event("breakout", side, 5,
                                 {"level": high if side > 0 else low, "buffer": threshold}))
        elif sweep_low != sweep_high:
            side = 1 if sweep_low else -1
            level = low if sweep_low else high
            if side * (close - level) >= threshold:
                events.append(_event("failed_breakout", side, 5,
                                     {"level": level, "buffer": threshold}))
    fifteen = aggregate(samples[-240:], 15)
    regime, efficiency = _regime(fifteen)
    if end % (15 * MINUTE) == 0 and regime != "range":
        before, _ = _regime(fifteen[:-1])
        earlier, _ = _regime(fifteen[:-2])
        if before == regime and earlier != regime:
            events.append(_event("regime", 1 if regime == "up" else -1, 15,
                                 {"from": earlier, "to": regime, "efficiency": round(efficiency, 3)}))
    higher_closed = [k for k in higher if k[0] + 240 * MINUTE <= end][-13:]
    context = None
    if (len(higher_closed) == 13 and contiguous(higher_closed, 240 * MINUTE)
            and end - higher_closed[-1][0] - 240 * MINUTE < 240 * MINUTE):
        label, strength = _regime(higher_closed)
        context = {"regime": label, "efficiency": round(strength, 3),
                   "closed_at": higher_closed[-1][0] + 240 * MINUTE}
    return {"version": VERSION, "closed_at": end, "price": bar[4],
            "risk_distance": max(6 * median(k[2]-k[3] for k in reference), .0025 * bar[4]),
            "regime_15m": regime, "context_4h": context, "events": events}


def select_events(events, last_by_kind, at):
    return [event for event in events
            if at - last_by_kind.get((event["kind"], event["side"]), -10**15)
            >= COOLDOWN[event["kind"]] * MINUTE]


def evaluate(snapshot, observed_at, rows, end, cost_bps=12):
    """Next available full-minute open, bracket exits, pessimistic double touch."""
    sides = {event["side"] for event in snapshot["events"]}
    if len(sides) != 1:
        return {"status": "conflict"}
    side, = sides
    # Wait for the first opening strictly after the information was available.
    start = (max(observed_at, snapshot["closed_at"]) // MINUTE + 1) * MINUTE
    stop_at = start + HORIZON * MINUTE
    if end < stop_at:
        return {"status": "pending"}
    future = [row for row in rows if start <= row[0] < stop_at]
    if (len(future) != HORIZON or future[0][0] != start
            or not contiguous(future, MINUTE)):
        return {"status": "data_gap", "entry_at": start}
    result = bracket(future, side, snapshot["risk_distance"], 1.5, cost_bps)
    return {"status": "settled", **result} if result else {"status": "invalid_geometry", "entry_at": start}


def bracket(execution, side, risk, target_r, cost_bps):
    """Execute a closed minute-bar bracket with cost and adverse-first ordering."""
    start, entry = execution[0][:2]
    stop = entry - side * risk
    target = entry + side * risk * target_r
    if min(stop, target) <= 0:
        return None
    reason, price, done = "time", execution[-1][4], execution[-1][0] + MINUTE
    for at, op, high, low, _, _ in execution:
        favorable, adverse = (high, low) if side > 0 else (low, high)
        if side * (op - stop) <= 0:
            reason, price, done = "gap_stop", op, at
            break
        if side * (op - target) >= 0:
            reason, price, done = "gap_target", target, at
            break
        if side * (adverse - stop) <= 0:
            reason = "double_touch_stop" if side * (favorable - target) >= 0 else "stop"
            price, done = stop, at + MINUTE
            break
        if side * (favorable - target) >= 0:
            reason, price, done = "target", target, at + MINUTE
            break
    fee = (entry + price) * cost_bps / 20_000
    net = side * (price - entry) - fee
    return {"entry_at":start, "exit_at":done, "side":side, "entry":entry, "risk":risk,
            "stop":stop, "target":target, "exit":price, "reason":reason,
            "net_r":round(net/risk, 6), "net_bps":round(net/entry*10_000, 4)}
