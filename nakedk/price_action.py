"""Point-in-time price-action evidence shared by the terminal and research.

Only the last completed bar and a bounded prefix can affect a decision.
The caller controls whether to inspect or record research observations.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import re

from .features import features_from_klines
from .signals import stance


ROOT = Path(__file__).resolve().parents[1]
PROFILE_PATH = ROOT / "config" / "price_action_research.json"
STEP = 14_400_000
HOUR = 3_600_000
WARMUP = 160
SETUPS = ("legacy", "pullback", "breakout", "failed_breakout")


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    setups: tuple[str, ...]
    min_quality: int
    stop_atr: float
    reward_r: float
    hold_hours: int
    max_gap_atr: float


def load_protocol(path=None) -> tuple[dict, dict[str, Profile], str]:
    """Read a versioned research protocol with hard bounds on every input."""
    content = Path(path or PROFILE_PATH).read_bytes()
    spec = json.loads(content)
    if spec.get("version") != "price-action-v1":
        raise ValueError("unsupported price-action research version")
    profiles = {}
    for row in spec["profiles"]:
        item = Profile(**{**row, "setups": tuple(row["setups"])})
        if (not re.fullmatch(r"[a-z0-9_]{1,24}", item.id)
                or item.id in profiles or not item.label
                or not item.setups or set(item.setups) - set(SETUPS)
                or type(item.min_quality) is not int or not 0 <= item.min_quality <= 5
                or not .25 <= item.stop_atr <= 4
                or not .8 <= item.reward_r <= 5
                or type(item.hold_hours) is not int or not 1 <= item.hold_hours <= 48
                or not .05 <= item.max_gap_atr <= 2):
            raise ValueError(f"bad profile {item.id}")
        profiles[item.id] = item
    if "legacy" not in profiles or len(profiles) < 2 or len(profiles) > 24:
        raise ValueError("need legacy benchmark and up to 23 candidates")
    for key in ("risk_pct", "fee_bps_each_side", "slippage_bps_each_side"):
        limit = 2 if key == "risk_pct" else 100
        if type(spec[key]) not in (int, float) or not 0 <= spec[key] <= limit:
            raise ValueError(f"out of range: {key}")
    if not spec["risk_pct"] or not spec["stress_slippage_each_side"] or any(
            type(x) not in (int, float) or not spec["slippage_bps_each_side"] < x <= 100
            for x in spec["stress_slippage_each_side"]):
        raise ValueError("invalid stress or risk settings")
    walk = spec["walk_forward"]
    for key in ("training_days", "validation_days", "test_days", "minimum_training_trades",
                "minimum_validation_trades", "minimum_validation_each_symbol"):
        if type(walk[key]) is not int or not 1 <= walk[key] <= 730:
            raise ValueError(f"out of range: {key}")
    if min(walk["training_days"], walk["validation_days"], walk["test_days"]) < 14:
        raise ValueError("each time window must span at least 14 days")
    return spec, profiles, hashlib.sha256(content).hexdigest()


def _candidate(side, level, tests):
    return {"side": side, "level": level, "quality": sum(tests.values()), "checks": tests}


def context(rows, params=None):
    """Scan the native 4h candles for pullback, acceptance and rejection."""
    rows = rows[-WARMUP:]
    if len(rows) < WARMUP:
        return {"ready": False, "reason": "warmup"}
    if any(int(b[0]) - int(a[0]) != STEP for a, b in zip(rows, rows[1:])):
        return {"ready": False, "reason": "gap"}
    features = features_from_klines(rows, "4h")
    atr = float(features.get("atr14") or 0)
    o, high, low, close = map(float, rows[-1][1:5])
    if not math.isfinite(atr) or atr <= 0 or not low > 0 or not high > low:
        return {"ready": False, "reason": "bad_range"}
    top = max(float(row[2]) for row in rows[-21:-1])
    floor = min(float(row[3]) for row in rows[-21:-1])
    prev = rows[-2]
    body = abs(close - o) / (high - low)
    settlement = (close - low) / (high - low)
    up = features.get("trend") == "up"
    down = features.get("trend") == "down"
    adx = float(features.get("adx14") or 0)
    e20 = features["ema20"]
    ema_slope = features["ema_slope"]
    volume_z = features["vol_z"]
    overlap = features["overlap"]
    setups = {}
    blocked = {}

    call = stance(features, params)
    if call["direction"] in ("long", "short"):
        setups["legacy"] = _candidate(call["direction"], close, {"original_stance": True})
    else:
        blocked["legacy"] = "neutral"

    touch_long = min(low, float(prev[3])) <= e20 + .22 * atr
    touch_short = max(high, float(prev[2])) >= e20 - .22 * atr
    long = up and ema_slope >= .14 and adx >= 18 and touch_long and close > o and settlement >= .55
    short = down and ema_slope <= -.14 and adx >= 18 and touch_short and close < o and settlement <= .45
    if long or short:
        side = 1 if long else -1
        setups["pullback"] = _candidate("long" if long else "short", e20, {
            "strong_adx": adx >= 24, "steep_slope": side * ema_slope >= .35,
            "volume_confirmation": volume_z >= 0, "clean_overlap": overlap <= .60,
            "body_followthrough": body >= .55,
        })
    else:
        blocked["pullback"] = ("weak_trend" if not (up or down) or adx < 18 else
                               "no_ema_touch" if not (touch_long if up else touch_short) else
                               "no_followthrough")

    long = close > top + .06 * atr and close > o and settlement >= .68
    short = close < floor - .06 * atr and close < o and settlement <= .32
    if long or short:
        setups["breakout"] = _candidate("long" if long else "short", top if long else floor, {
            "direction_alignment": up if long else down, "strong_body": body >= .55,
            "volume_confirmation": volume_z >= 0, "volume_expansion": volume_z >= .5,
            "controlled_range": high - low <= 2.5 * atr,
        })
    else:
        blocked["breakout"] = "no_close_outside_range"

    reclaim = low < floor - .14 * atr and close >= floor and close < top and settlement >= .56
    reject = high > top + .14 * atr and close <= top and close > floor and settlement <= .44
    if reclaim or reject:
        wick = min(o, close) - low if reclaim else high - max(o, close)
        setups["failed_breakout"] = _candidate("long" if reclaim else "short", floor if reclaim else top, {
            "rejection_wick": wick >= .35 * atr, "rejection_strength": settlement >= .7 if reclaim else settlement <= .3,
            "volume_confirmation": volume_z >= 0, "no_strong_countertrend": adx < 30 or (up if reclaim else down),
            "back_inside": (close - floor if reclaim else top - close) >= .20 * atr,
        })
    else:
        blocked["failed_breakout"] = "no_sweep_and_reclaim"

    return {"ready": True, "as_of": int(rows[-1][0]) + STEP, "price": close, "atr": atr,
            "range": [floor, top], "setups": setups, "blocked": blocked}


def select(evidence, profile: Profile) -> dict:
    if not evidence.get("ready"):
        return {"ready": False, "reason": evidence.get("reason", "unavailable")}
    setups = evidence["setups"]
    candidates = [(name, setups[name]) for name in profile.setups if name in setups]
    eligible = [(name, proposal) for name, proposal in candidates
                if proposal["quality"] >= profile.min_quality]
    if not eligible:
        return {"ready": True, "reason": "quality" if candidates else "no_setup",
                "available_setups": [name for name, _ in candidates]}
    if len({proposal["side"] for _, proposal in eligible}) > 1:
        return {"ready": True, "reason": "conflict",
                "available_setups": [name for name, _ in eligible]}
    name, winner = max(eligible, key=lambda item: item[1]["quality"])
    side = 1 if winner["side"] == "long" else -1
    price, atr = evidence["price"], evidence["atr"]
    return {"ready": True, "setup": name, **winner, "reference_price": price,
            "indicative_stop": round(price - side * atr * profile.stop_atr, 8),
            "indicative_target": round(price + side * atr * profile.stop_atr * profile.reward_r, 8),
            "hold_hours": profile.hold_hours, "as_of": evidence["as_of"]}


@lru_cache(maxsize=16)
def _server_protocol(path, modified_at, size):
    return load_protocol(path)


def server_protocol():
    """Reload a locally edited protocol whenever its file metadata changes."""
    meta = PROFILE_PATH.stat()
    return _server_protocol(PROFILE_PATH, meta.st_mtime_ns, meta.st_size)


def inspect(rows, params=None):
    """Return the same rule decisions that the rolling simulation consumes."""
    try:
        _, profiles, digest = server_protocol()
    except (OSError, KeyError, TypeError, ValueError):
        return {"ready": False, "reason": "configuration"}
    data = context(rows, params)
    if not data["ready"]:
        return data
    return {"ready": True, "as_of": data["as_of"], "range": data["range"],
            "protocol_hash": digest, "blocked": data["blocked"],
            "profile_labels": {name: profile.label for name, profile in profiles.items()},
            "profiles": {name: select(data, profile) for name, profile in profiles.items()}}
