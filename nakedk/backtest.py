# -----------------------------------------------------------------
# nakedk/backtest.py - naked-k-analysis core price-action engine
# (c) 2026 William-Trader (https://github.com/William-Trader)
# WM: NKA-45E4B101
# SPDX-License-Identifier: LicenseRef-NKA-Personal-1.0
# Removing this mark violates the license.
# -----------------------------------------------------------------
"""Walk-forward backtest with intrabar path and realistic costs."""
from __future__ import annotations

import math
import time

import json

from .features import features_from_klines
from .fetch import get_json
from .signals import stance

BAR_MS = {"1h": 3600_000, "4h": 4 * 3600_000}
DEFAULT_COST_BPS = 12.0


def _binance_history(symbol: str, interval: str = "4h", days: int = 365):
    end = int(time.time() * 1000)
    start = end - days * 86_400_000
    out, cursor, seen = [], start, set()
    step = BAR_MS[interval]
    max_bars = days * (86_400_000 // step) + 10
    while cursor < end:
        rows = get_json(
            f"/api/v3/klines?symbol={symbol}&interval={interval}"
            f"&startTime={cursor}&limit=1000"
        )
        if not rows:
            break
        fresh = 0
        for r in rows:
            t = int(r[0])
            if t in seen:
                continue
            seen.add(t)
            out.append(r)
            fresh += 1
        nxt = int(rows[-1][0]) + step
        # Guard against a provider that ignores startTime and always returns
        # the same page: previously this looped forever with unbounded memory.
        if nxt <= cursor or fresh == 0 or len(rows) < 1000 or len(out) > max_bars:
            break
        cursor = nxt
    out.sort(key=lambda r: int(r[0]))
    return out


def fetch_history(symbol: str, interval: str = "4h", days: int = 365):
    """Market-aware history: Binance for crypto, Yahoo for XAU/indices/futures."""
    from .markets import resolve, yahoo_klines, _BARS_PER_DAY
    provider, tkr, _kind = resolve(symbol)
    if provider == "yahoo":
        bpd = _BARS_PER_DAY.get(interval, 24)
        return yahoo_klines(tkr, interval, limit=int(days * bpd))
    return _binance_history(symbol, interval, days)


def _max_drawdown(equity: list) -> float:
    peak, mdd = equity[0] if equity else 1.0, 0.0
    for v in equity:
        peak = max(peak, v)
        if peak:
            mdd = min(mdd, v / peak - 1.0)
    return mdd * 100.0


def _sharpe(returns: list):
    if len(returns) < 3:
        return None
    mu = sum(returns) / len(returns)
    sd = math.sqrt(sum((r - mu) ** 2 for r in returns) / len(returns))
    return None if sd == 0 else mu / sd


_PATH_TS_CACHE = (None, ())
_HOUR = 3_600_000
_SIGNAL_BAR = 4 * _HOUR


def _path_slice(path_ks, start_ts: int, end_ts: int):
    """Bisect the (sorted) intrabar path instead of scanning it per trade.

    The old linear scan dominated parameter-grid searches: one full 1h array
    scan for every simulated trade. Semantics are identical.
    """
    import bisect
    global _PATH_TS_CACHE
    cached, ts = _PATH_TS_CACHE
    if cached is not path_ks or len(ts) != len(path_ks):
        ts = tuple(int(k[0]) for k in path_ks)
        _PATH_TS_CACHE = (path_ks, ts)
    lo = bisect.bisect_right(ts, start_ts)
    hi = bisect.bisect_right(ts, end_ts)
    return path_ks[lo:hi]


def _passes_gate(f, s, gate):
    if not gate:
        return True
    if gate == "quality":
        adx = f.get("adx14") or 0.0
        slope = f.get("adx_slope") or 0.0
        overlap = f.get("overlap") or 0.0
        return adx >= 25 and slope >= 0 and overlap < 0.5
    if gate == "quality_soft":
        adx = f.get("adx14") or 0.0
        slope = f.get("adx_slope") or 0.0
        overlap = f.get("overlap") or 0.0
        return adx >= 20 and slope >= -1.0 and overlap < 0.65
    # Gates below mirror the live 2.2.0 confirmation rules so research and
    # production evaluate the same hypotheses (no backtest/production drift).
    if gate == "v22":
        adx = f.get("adx14") or 0.0
        slope = f.get("adx_slope") or 0.0
        overlap = f.get("overlap") or 0.0
        vol_z = f.get("vol_z") or 0.0
        return (adx >= 20 and slope >= -1.0 and overlap < 0.65
                and vol_z >= -0.5)
    if gate == "v22_strict":
        adx = f.get("adx14") or 0.0
        slope = f.get("adx_slope") or 0.0
        overlap = f.get("overlap") or 0.0
        vol_z = f.get("vol_z") or 0.0
        return (adx >= 25 and slope >= 0 and overlap < 0.55
                and vol_z >= 0.0)
    if gate == "policy":
        from .policy import allow
        return allow(_regime_of(f), s.get("direction"))
    if gate == "v22_policy":
        from .policy import allow
        return _passes_gate(f, s, "v22") and allow(_regime_of(f), s.get("direction"))
    return True


def _regime_of(f: dict) -> str:
    """Lightweight regime label from the same features the live engine sees."""
    adx = f.get("adx14") or 0.0
    slope = f.get("ema_slope") or 0.0
    if adx < 20:
        return "range"
    if slope > 0.3:
        return "up"
    if slope < -0.3:
        return "down"
    return "transition"


def _simulate(ks, lo: int, hi: int, horizon: int, cost_bps: float, path_ks=None,
              gate=None, tag_setups: bool = False, params=None, feats=None,
              slippage_bps: float = 0.0, funding_bps: float = 0.0,
              mask: dict | None = None, *, legacy_path=False) -> list:
    """Simulate the deterministic stance over a bar range.

    Cost model (all in basis points, 1 bp = 0.01%):
      cost_bps     — round-trip fee (default 12, i.e. 6 bp per side)
      slippage_bps — round-trip market-impact estimate (entry + exit)
      funding_bps  — per-bar funding cost for perpetuals, charged for the
                      full hold (horizon bars). 0 for spot / indices / metals.
    """
    trades = []
    for i in range(lo, hi):
        window = ks[: i + 1][-200:]
        if feats is not None:
            f = feats.get(i)
            if not f:
                continue
        else:
            try:
                f = features_from_klines(window)
            except ValueError:
                continue
        s = stance(f)
        if s["direction"] not in ("long", "short"):
            continue
        if not _passes_gate(f, s, gate):
            continue
        if mask is not None:
            # Adaptive multi-scale time/price-state engine (2.3.0). Purely
            # subtractive and computed with data available at bar i only.
            from . import spacetime
            ok, _why = spacetime.admit(mask.get(int(ks[i][0])),
                                       s["direction"],
                                       horizon_h=4 * horizon)
            if not ok:
                continue
        entry = float(ks[i][4])
        if params:
            atr = f.get("atr14") or 0.0
            if (f.get("adx14") or 0.0) < params.get("adx_min", 0):
                continue
            if atr:
                if s["direction"] == "long":
                    s["stop"] = entry - params.get("stop_atr", 1.5) * atr
                    s["target"] = entry + params.get("target_atr", 3.0) * atr
                else:
                    s["stop"] = entry + params.get("stop_atr", 1.5) * atr
                    s["target"] = entry - params.get("target_atr", 3.0) * atr
        setup = None
        if tag_setups:
            try:
                from .patterns import arbitrate, detect as detect_patterns
                arb = arbitrate(detect_patterns(window, f), f)
                setup = (arb.get("primary") or {}).get("type")
            except Exception:
                setup = None
        entry = float(ks[i][4])
        exit_ = float(ks[i + horizon][4])
        stop, target = s.get("stop"), s.get("target")
        hit_stop = hit_target = False
        fill = None
        path_coverage = None
        if path_ks is not None and stop and target:
            start = int(ks[i][0])
            end = int(ks[i + horizon][0])
            if legacy_path:
                bars = _path_slice(path_ks, start, end)
            else:
                # Open timestamps: start at the signal's close. The final
                # admissible hourly bar must itself close by the exit.
                start += _SIGNAL_BAR
                end += _SIGNAL_BAR
                bars = _path_slice(path_ks, start - 1, end - _HOUR)
                expected = max(1, (end - start) // _HOUR)
                present = {int(row[0]) for row in bars if (int(row[0]) - start) % _HOUR == 0}
                path_coverage = round(len(present) / expected, 3)
            for k in bars:
                opening, high, low = map(float, k[1:4])
                long = s["direction"] == "long"
                stop_gap = opening <= stop if long else opening >= stop
                stop_hit = low <= stop if long else high >= stop
                target_hit = high >= target if long else low <= target
                # Stop wins an ambiguous range. A stop through a gap cannot
                # assume the signal price was available at the next open.
                if stop_hit:
                    fill, hit_stop = (opening if stop_gap and not legacy_path else stop), True
                    break
                if target_hit:
                    fill, hit_target = target, True
                    break
        exit_ = exit_ if fill is None else fill
        if legacy_path and fill is not None:
            gross = ((exit_ - entry) if s["direction"] == "long" else (entry - exit_)) / entry * 100.0
        else:
            raw = (exit_ / entry - 1.0) * 100.0
            gross = raw if s["direction"] == "long" else -raw
        total_bps = cost_bps + slippage_bps + funding_bps * horizon
        net = gross - total_bps / 100.0
        trades.append({
            "ts": ks[i][0], "direction": s["direction"],
            "confidence": s["confidence"], "gross_ret": round(gross, 3),
            "signed_ret": round(net, 3), "hit": net > 0,
            "hit_stop": hit_stop, "hit_target": hit_target,
            "setup": setup,
            **({} if legacy_path else {"path_coverage": path_coverage,
                                       "entry_ts": int(ks[i][0]) + _SIGNAL_BAR,
                                       "exit_price": exit_}),
        })
    return trades


def _group_by(trades, key):
    out = {}
    for t in trades:
        out.setdefault(t.get(key) or "NONE", []).append(t)
    return out


DEFAULT_GRID = [{"stop_atr": s, "target_atr": t, "adx_min": a}
                for s in (1.0, 1.5, 2.0)
                for t in (2.0, 3.0, 4.0)
                for a in (18, 20, 22)]


def _precompute(ks, lo: int, hi: int) -> dict:
    out = {}
    for i in range(lo, hi):
        try:
            out[i] = features_from_klines(ks[: i + 1][-200:])
        except ValueError:
            continue
    return out


def optimize(symbols, days: int = 365, folds: int = 8,
             cost_bps: float = DEFAULT_COST_BPS, grid=None,
             horizon: int = 1, log_path: str = None) -> list:
    """Walk-forward parameter search with cached features and incremental log."""
    grid = grid or DEFAULT_GRID
    data = {}
    for s in symbols:
        ks = fetch_history(s, "4h", days)
        path_ks = fetch_history(s, "1h", days)
        lo = min(60, max(0, len(ks) // 4))
        hi = max(lo, len(ks) - horizon)
        data[s] = (ks, path_ks, lo, hi, _precompute(ks, lo, hi))
    out = []
    for params in grid:
        rows = []
        for sym, (ks, path_ks, lo, hi, feats) in data.items():
            span = hi - lo
            nf = max(2, min(int(folds), 12))
            for k in range(nf):
                a = lo + span * k // nf
                b = lo + span * (k + 1) // nf
                trades = _simulate(ks, a, b, horizon, cost_bps, path_ks,
                                   None, False, params, feats)
                rows.append(_stats(trades))
        hits = [r["hit_rate"] for r in rows if r["hit_rate"] is not None]
        avgs = [r["avg_ret"] for r in rows if r["avg_ret"] is not None]
        mean_avg = sum(avgs) / len(avgs) if avgs else None
        sd = ((sum((x - mean_avg) ** 2 for x in avgs) / len(avgs)) ** 0.5
              if avgs and len(avgs) > 1 else 0.0)
        t_stat = (mean_avg / (sd / len(avgs) ** 0.5)) if sd and avgs else 0.0
        positive = sum(1 for x in avgs if x > 0)
        row = {
            "params": params,
            "mean_hit": round(sum(hits) / len(hits), 1) if hits else None,
            "mean_avg": round(mean_avg, 3) if mean_avg is not None else None,
            "positive_folds": positive,
            "total_folds": len(avgs),
            "t_stat": round(t_stat, 2),
        }
        out.append(row)
        if log_path:
            try:
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            except Exception:
                pass
    out.sort(key=lambda r: (r["positive_folds"], r["mean_avg"] or -9), reverse=True)
    return out


def _stats(trades: list, *, legacy_path=False) -> dict:
    equity, value = [], 1.0
    for t in trades:
        value *= 1.0 + t["signed_ret"] / 100.0
        equity.append(value)

    def sub_stats(sub):
        if not sub:
            return {"n": 0, "hit_rate": None, "avg_ret": None}
        return {
            "n": len(sub),
            "hit_rate": round(100.0 * sum(1 for t in sub if t["hit"]) / len(sub), 1),
            "avg_ret": round(sum(t["signed_ret"] for t in sub) / len(sub), 3),
        }

    sharpe = _sharpe([t["signed_ret"] for t in trades]) if trades else None
    coverage = [trade["path_coverage"] for trade in trades if trade.get("path_coverage") is not None]
    return {
        "trades": len(trades),
        "hit_rate": (round(100.0 * sum(1 for t in trades if t["hit"]) / len(trades), 1)
                     if trades else None),
        "avg_ret": (round(sum(t["signed_ret"] for t in trades) / len(trades), 3)
                    if trades else None),
        "cum_return": round((equity[-1] - 1.0) * 100.0, 2) if equity else None,
        "max_drawdown": round(_max_drawdown(equity if legacy_path else [1.0, *equity]), 2) if equity else None,
        **({"intrabar_complete_pct": round(100 * sum(x == 1 for x in coverage) / len(coverage), 1)
            if coverage else None} if not legacy_path else {}),
        "sharpe_per_trade": round(sharpe, 3) if sharpe is not None else None,
        "stop_rate": (round(100.0 * sum(1 for t in trades if t["hit_stop"]) / len(trades), 1)
                      if trades else None),
        "long": sub_stats([t for t in trades if t["direction"] == "long"]),
        "short": sub_stats([t for t in trades if t["direction"] == "short"]),
        "by_setup": {k: sub_stats(v) for k, v in sorted(
            _group_by(trades, "setup").items()) if v},
    }


def run(symbol: str, days: int = 365, horizon: int = 1, warmup: int = 60,
        cost_bps: float = DEFAULT_COST_BPS, intrabar: bool = True, gate=None,
        tag_setups: bool = False, slippage_bps: float = 0.0,
        funding_bps: float = 0.0) -> dict:
    ks = fetch_history(symbol, "4h", days)
    path_ks = fetch_history(symbol, "1h", days) if intrabar else None
    lo = min(warmup, max(0, len(ks) // 4))
    hi = max(lo, len(ks) - horizon)
    trades = _simulate(ks, lo, hi, horizon, cost_bps, path_ks, gate,
                       tag_setups, slippage_bps=slippage_bps,
                       funding_bps=funding_bps)
    out = {
        "symbol": symbol, "days": days, "bars": len(ks),
        "cost_bps": cost_bps, "slippage_bps": slippage_bps,
        "funding_bps": funding_bps, "intrabar": intrabar, "gate": gate,
        "trade_fraction": round(100.0 * len(trades) / max(1, hi - lo), 1),
    }
    out.update(_stats(trades))
    return out


def walk_forward(symbol: str, days: int = 365, folds: int = 4, horizon: int = 1,
                 warmup: int = 60, cost_bps: float = DEFAULT_COST_BPS,
                 intrabar: bool = True, gate=None, tag_setups: bool = False,
                 params=None, slippage_bps: float = 0.0,
                 funding_bps: float = 0.0) -> dict:
    ks = fetch_history(symbol, "4h", days)
    path_ks = fetch_history(symbol, "1h", days) if intrabar else None
    lo = min(warmup, max(0, len(ks) // 4))
    hi = max(lo, len(ks) - horizon)
    span = hi - lo
    folds = max(2, min(int(folds), 8))
    results = []
    for k in range(folds):
        a = lo + span * k // folds
        b = lo + span * (k + 1) // folds
        trades = _simulate(ks, a, b, horizon, cost_bps, path_ks, gate,
                           tag_setups, params, slippage_bps=slippage_bps,
                           funding_bps=funding_bps)
        row = {"fold": k + 1, "bars": b - a}
        row.update(_stats(trades))
        results.append(row)
    positive = sum(1 for r in results if (r["avg_ret"] or 0) > 0)
    scored = [r["hit_rate"] for r in results if r["hit_rate"] is not None]
    return {
        "symbol": symbol, "days": days, "folds": folds, "horizon": horizon,
        "cost_bps": cost_bps, "slippage_bps": slippage_bps,
        "funding_bps": funding_bps, "intrabar": intrabar, "gate": gate,
        "bars": len(ks),
        "fold_results": results, "positive_folds": positive,
        "fold_stability": round(positive / len(results) * 100.0, 1),
        "hit_rate_spread": (round(max(scored) - min(scored), 1) if len(scored) > 1 else None),
        "mean_hit_rate": round(sum(scored) / len(scored), 1) if scored else None,
    }
