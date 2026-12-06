"""Declarative strategy research and confirmed price-action chart features."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
import operator
from statistics import mean, median

from .bars import INTERVAL_MS
from .decision_rules import MINUTE, bracket, contiguous

OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt,
       "<=": operator.le, "==": operator.eq}
FEATURES = {
    "breakout": "突破过去 12 根区间，方向为 -1 / 0 / 1",
    "reclaim": "假突破后收回，方向为 -1 / 0 / 1",
    "bos": "收盘突破最近已确认摆点，方向为 -1 / 0 / 1",
    "shift": "最近摆点突破方向反转，方向为 -1 / 0 / 1",
    "trend": "当前结构方向，-1 / 0 / 1",
    "ema_gap_bps": "EMA20 相对 EMA50 的差值，基点",
    "rsi": "Wilder RSI14，0 至 100",
    "ret_bps": "当前收盘相对上一根收盘涨跌，基点",
    "volume_ratio": "当前成交量除以前 20 根成交量中位数",
    "body_pct": "当前实体占振幅百分比",
    "atr_bps": "ATR14 占收盘价，基点",
}
_MARKERS = {"shift": ("反转确认", 0), "bos": ("结构突破", 1),
            "reclaim": ("假突破收回", 2), "breakout": ("区间突破", 3)}
EXAMPLES = {
    "structure": {"name":"结构突破与均线同向",
                  "long":[["bos","==",1],["ema_gap_bps",">",0],["volume_ratio",">=",1.15]],
                  "short":[["bos","==",-1],["ema_gap_bps","<",0],["volume_ratio",">=",1.15]],
                  "exit":{"atr_stop":1.5,"target_r":2,"hold_minutes":60,"cost_bps":12}},
    "reclaim": {"name":"假突破收回",
                "long":[["reclaim","==",1],["rsi","<=",62]],
                "short":[["reclaim","==",-1],["rsi",">=",38]],
                "exit":{"atr_stop":1.25,"target_r":1.8,"hold_minutes":45,"cost_bps":12}},
    "momentum": {"name":"均线动量过滤",
                 "long":[["ema_gap_bps",">=",8],["rsi",">=",55],["ret_bps",">=",12]],
                 "short":[["ema_gap_bps","<=",-8],["rsi","<=",45],["ret_bps","<=",-12]],
                 "exit":{"atr_stop":1.8,"target_r":1.5,"hold_minutes":90,"cost_bps":12}},
}


def series(rows):
    """Return only confirmed structure, with value timestamps on signal candles."""
    e20 = e50 = rows[0][4] if rows else 0.0
    gain = loss = atr = 0.0
    last_high = last_low = None
    direction = 0
    for i, (t, o, h, low, c, v, *_) in enumerate(rows):
        e20 += (c - e20) * 2 / 21
        e50 += (c - e50) * 2 / 51
        if not i:
            continue
        p = rows[i - 1][4]
        diff = c - p
        g, l = max(diff, 0.0), max(-diff, 0.0)
        distance = max(h - low, abs(h - p), abs(low - p))
        if i <= 14:
            gain += g / 14
            loss += l / 14
            atr += distance / 14
        else:
            gain += (g - gain) / 14
            loss += (l - loss) / 14
            atr += (distance - atr) / 14
        if i >= 6:
            pivot = rows[i - 3]
            peers = rows[i - 6:i - 3] + rows[i - 2:i + 1]
            if pivot[2] > max(row[2] for row in peers):
                last_high = pivot[2]
            if pivot[3] < min(row[3] for row in peers):
                last_low = pivot[3]
        bos = 1 if last_high and c > last_high and p <= last_high else (
             -1 if last_low and c < last_low and p >= last_low else 0)
        bos_price = last_high if bos > 0 else last_low
        shift = 0
        if bos:
            shift = bos if direction == -bos else 0
            direction = bos
            if bos > 0:
                last_high = None
            else:
                last_low = None
        if i < 20:
            continue
        prev = rows[i - 12:i]
        ceiling, floor = max(row[2] for row in prev), min(row[3] for row in prev)
        tick = max(c * .0002, atr * .08)
        br = 1 if c > ceiling + tick and p <= ceiling else (
            -1 if c < floor - tick and p >= floor else 0)
        sweeping_up, sweeping_down = h > ceiling + tick, low < floor - tick
        re = 0
        if sweeping_up != sweeping_down and floor + tick <= c <= ceiling - tick:
            re = 1 if sweeping_down else -1
        vol = median(row[5] for row in rows[i - 20:i])
        yield {"t": t, "close": c, "atr": atr, "breakout": br, "reclaim": re, "bos": bos,
               "shift": shift, "trend": direction, "ema_gap_bps": (e20/e50 - 1)*10_000,
               "rsi": 100 - 100 / (1 + gain / loss) if loss else (100 if gain else 50),
               "ret_bps": (c / p - 1)*10_000, "volume_ratio": v / vol if vol else 0,
               "body_pct": 100 * abs(c - o) / (h - low) if h > low else 0,
               "atr_bps": atr / c * 10_000,
               "levels": {"shift": bos_price, "bos": bos_price, "reclaim": floor if re > 0 else ceiling,
                          "breakout": ceiling if br > 0 else floor}}


def chart_marks(rows):
    bars = [tuple(float(value) if i else int(value) for i, value in enumerate(row[:6]))
            for row in rows]
    output = []
    for row in series(bars):
        for key, (label, priority) in _MARKERS.items():
            if row[key]:
                output.append({"t":row["t"],"kind":key,"label":label,"priority":priority,
                               "side":row[key],"price":row["levels"][key],"close":row["close"]})
                break
    return output[-80:]


def validate(spec):
    if not isinstance(spec, dict) or not set(spec) <= {"name", "long", "short", "exit"}:
        raise ValueError("规则必须为 JSON object")
    name = spec.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 72:
        raise ValueError("策略名称长度须为 1–72")
    checks = {}
    for side in ("long", "short"):
        table = spec.get(side, [])
        if not isinstance(table, list) or len(table) > 10:
            raise ValueError("每方向最多 10 条条件")
        for condition in table:
            if not isinstance(condition, list) or len(condition) != 3:
                raise ValueError("条件须为 [字段, 运算符, 数值]")
            field, op, value = condition
            if (not isinstance(field, str) or field not in FEATURES or not isinstance(op, str)
                    or op not in OPS or type(value) not in (float, int)
                    or not -100_000 <= value <= 100_000):
                raise ValueError("条件字段、比较符或数值不合法")
        checks[side] = table
    if not any(checks.values()):
        raise ValueError("至少填写一条做多或做空条件")
    exits = spec.get("exit")
    bounds = {"atr_stop": (.25, 10), "target_r": (.25, 10), "hold_minutes": (5, 240), "cost_bps": (0, 500)}
    if not isinstance(exits, dict) or exits.keys() != bounds.keys():
        raise ValueError("请填全止损、目标、持有期和往返成本")
    for key, (lo, hi) in bounds.items():
        value = exits[key]
        if type(value) not in (float, int) or not lo <= value <= hi:
            raise ValueError(f"{key} 超出范围")
    if type(exits["hold_minutes"]) is not int:
        raise ValueError("持有时间须为整数分钟")
    return {"name":name.strip(), **checks, "exit":exits}


def _match(rules, row):
    return rules and all(OPS[op](row[field], value) for field, op, value in rules)


def _trade(minute, timestamps, at, until, side, row, spec):
    start = at + MINUTE
    end = start + spec["hold_minutes"] * MINUTE
    if end > until:
        return None
    i = bisect_left(timestamps, start)
    execution = minute[i:i + spec["hold_minutes"]]
    if (len(execution) != spec["hold_minutes"] or execution[0][0] != start
            or not contiguous(execution, MINUTE)):
        return None
    entry = execution[0][1]
    risk = max(row["atr"] * spec["atr_stop"], entry * .0002)
    trade = bracket(execution, side, risk, spec["target_r"], spec["cost_bps"])
    if trade:
        return {**trade, "signal_at":at,
                "evidence":{key:round(row[key],4) for key in FEATURES}}
    return None


def run(symbol, interval, strategy):
    from . import chart_archive
    source = chart_archive.archive(symbol, interval)
    minute = chart_archive.minute_archive(symbol)
    timestamps = [r[0] for r in minute]
    step = INTERVAL_MS[interval]
    start, last = timestamps[0], timestamps[-1] + MINUTE
    split = (start + last)//2
    rules = validate(strategy)
    book = {"first":[], "later":[]}
    conflicts = Counter()
    busy_until = source[59][0] + step
    for row in series(source):
        at = row["t"] + step
        group = "first" if at < split else "later"
        if at < busy_until or row["atr"] <= 0:
            continue
        long, short = _match(rules["long"], row), _match(rules["short"], row)
        if long and short:
            conflicts[group] += 1
            continue
        if not long and not short:
            continue
        trade = _trade(minute, timestamps, at, split if group == "first" else last,
                       1 if long else -1, row, rules["exit"])
        if trade:
            book[group].append(trade)
            busy_until = trade["exit_at"]
    output = {}
    for key, trades in book.items():
        equity, peak, drawdown, curve = 0.0, 0.0, 0.0, []
        for trade in trades:
            equity += trade["net_r"]
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            curve.append([trade["exit_at"], round(equity, 4)])
        output[key] = {"trades":len(trades),"conflicts":conflicts[key],
                       "mean_net_bps":round(mean(t["net_bps"] for t in trades),4) if trades else None,
                       "hit_pct":round(100*mean(t["net_r"]>0 for t in trades),2) if trades else None,
                       "max_drawdown_r":round(drawdown,4),"net_r":round(equity,4),
                       "ledger":trades[-300:],"equity":curve}
    return {"schema":"nka-strategy/v1", "symbol":symbol,"interval":interval,"strategy":rules,
            "start":start,"split":split,"end":last,"periods":output}
