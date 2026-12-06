"""Durable event capture, bounded LLM work and outcome verification."""
from __future__ import annotations

import json
import math
import re
import time
from contextlib import closing
from datetime import datetime, timezone
from statistics import mean

from nakedk import decision_rules as rules, llm
from nakedk.markets import resolve
from . import store

MINUTE = rules.MINUTE
MODEL_WINDOW = 5 * MINUTE
LABELS = {"shock": "突发波动", "breakout": "收盘突破",
          "failed_breakout": "假突破收回", "regime": "趋势状态切换"}
REGIME = {"up": "上行", "down": "下行", "range": "震荡"}
ACTIONS = {"watch": "继续观察", "conditional": "等待确认", "avoid": "暂避"}
SYMBOL = re.compile(r"[A-Z0-9]{3,22}(?:USDT|USDC|BTC|ETH)")


def clock():
    return int(time.time() * 1000)


def feed_status(db, symbol, checked, status):
    with closing(store.connect(db)) as conn, conn:
        conn.execute("INSERT INTO decision_feed(symbol,checked_at,status) VALUES(?,?,?) "
                     "ON CONFLICT(symbol) DO UPDATE SET checked_at=excluded.checked_at, "
                     "status=excluded.status WHERE excluded.checked_at>=decision_feed.checked_at",
                     (symbol, checked, status))


def _facts(event):
    data = event["facts"]
    if event["kind"] == "shock":
        return f"{data['change_bps']:+.1f} bp · 量比 {data['volume_ratio']:.2f}×"
    if "level" in data:
        return f"结构位 {data['level']:.8g}"
    return f"{REGIME[data['from']]} → {REGIME[data['to']]} · 效率 {data['efficiency']:.2f}"


def _timestamp(ts):
    return datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%m-%d %H:%M UTC")


def _send(conn, symbol, evidence, oid, observed, note=None):
    ts = evidence["closed_at"]
    lines = [f"{symbol} · {'模型复核' if note else '盘面事件'} #{oid} · {_timestamp(ts)}",
             f"收盘 {evidence['price']:.8g} · 15M {REGIME[evidence['regime_15m']]}"
             f" · 4H {REGIME[evidence['context_4h']['regime']] if evidence['context_4h'] else '待同步'}"]
    urgent = any(event["kind"] == "shock" for event in evidence["events"])
    for event in evidence["events"]:
        side = "偏多" if event["side"] > 0 else "偏空"
        lines.append(f"{event['minutes']}M {LABELS[event['kind']]} · {side} · {_facts(event)}")
    if len({event["side"] for event in evidence["events"]}) > 1:
        lines.append("信号方向冲突，等待确认。")
    if note:
        lines.extend([f"{ACTIONS[note['action']]} · {note['summary']}",
                      f"确认 {note['confirmation']}", f"失效 {note['invalidation']}"])
    market_id = store._add_market_event(conn, symbol, "decision_model" if note else "decision",
                                        "", str(oid), ts, "；".join(lines[2:]))
    return store._outbox_add(conn, -market_id, "qq", "\n".join(lines)[:1000], 0,
                             urgent and note is None,
                             expires_at=observed + (6 if note else 4) * MINUTE)


def record(db, symbol, snapshot, now, cfg):
    at = snapshot["closed_at"]
    if not cfg.get("decision_enabled") or at > now or now - at >= MINUTE:
        return None
    with closing(store.connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        cursor = conn.execute("SELECT cursor FROM decision_feed WHERE symbol=?", (symbol,)).fetchone()
        if cursor and cursor["cursor"] >= at:
            return None
        conn.execute("INSERT INTO decision_feed(symbol,checked_at,cursor,status) VALUES(?,?,?,'ok') "
                     "ON CONFLICT(symbol) DO UPDATE SET checked_at=excluded.checked_at, "
                     "cursor=excluded.cursor,status='ok'", (symbol, now, at))
        if not snapshot["events"]:
            return None
        last = {}
        for row in conn.execute(
            "SELECT closed_at,evidence FROM decision_observations WHERE symbol=? AND closed_at>? "
            "ORDER BY closed_at", (symbol, at - max(rules.COOLDOWN.values()) * MINUTE)
        ):
            for event in json.loads(row["evidence"])["events"]:
                last[event["kind"], event["side"]] = row["closed_at"]
        kept = rules.select_events(snapshot["events"], last, at)
        if not kept:
            return None
        evidence = {**snapshot, "events": kept}
        priority = 2 if any(e["kind"] == "shock" for e in kept) else 1
        status = "queued" if cfg.get("decision_llm") else "off"
        oid = conn.execute(
            "INSERT INTO decision_observations(symbol,closed_at,observed_at,priority,evidence,model_status) "
            "VALUES(?,?,?,?,?,?)", (symbol, at, now, priority, json.dumps(evidence), status)).lastrowid
        if cfg.get("auto_push") and cfg.get("decision_push"):
            queued = conn.execute("SELECT COUNT(*) FROM decision_observations "
                                  "WHERE raw_queue_id IS NOT NULL AND priority=1 AND observed_at>?",
                                  (now - 60 * MINUTE,)).fetchone()[0]
            if priority == 2 or queued < cfg.get("decision_push_hour", 4):
                delivery = _send(conn, symbol, evidence, oid, now)
                conn.execute("UPDATE decision_observations SET raw_queue_id=? WHERE id=?", (delivery, oid))
        return oid


def claim(db, now, cfg, connected):
    with closing(store.connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE decision_observations SET model_status='expired' "
                     "WHERE observed_at<=? AND (model_status='queued' "
                     "OR (model_status='working' AND lease<=?))", (now - MODEL_WINDOW, now))
        conn.execute("UPDATE decision_observations SET model_status=CASE WHEN attempts<2 "
                     "THEN 'queued' ELSE 'failed' END WHERE model_status='working' AND lease<=?", (now,))
        if not cfg.get("decision_llm") or not cfg.get("decision_enabled"):
            conn.execute("UPDATE decision_observations SET model_status='off' "
                         "WHERE model_status='queued'")
            return None
        if not connected:
            return None
        # Circuit breaker counts terminal provider attempts, not validated signals.
        recent = conn.execute("SELECT status,started_at FROM decision_calls "
                              "ORDER BY id DESC LIMIT 3").fetchall()
        if len(recent) == 3 and all(item["status"] == "failed" for item in recent) \
                and recent[0]["started_at"] > now - MINUTE:
            return None
        day = conn.execute("SELECT COUNT(*) FROM decision_calls WHERE started_at>?",
                           (now - 1440 * MINUTE,)).fetchone()[0]
        hour = conn.execute("SELECT COUNT(*) FROM decision_calls WHERE started_at>?",
                            (now - 60 * MINUTE,)).fetchone()[0]
        hourly = cfg.get("decision_calls_hour", 12)
        if hour >= hourly or day >= cfg.get("decision_calls_day", 60):
            return None
        row = conn.execute(
            "SELECT * FROM decision_observations d WHERE model_status='queued' AND available_at<=? "
            "AND (priority=2 OR (?=0 AND (attempts>0 OR NOT EXISTS (SELECT 1 FROM decision_calls c "
            "WHERE c.symbol=d.symbol AND c.started_at>?)))) "
            "ORDER BY priority DESC, observed_at DESC, id DESC LIMIT 1",
            (now, int(hourly >= 3 and hour == hourly - 1), now - 3 * MINUTE)).fetchone()
        if not row:
            return None
        lease = now + 75_000
        conn.execute("UPDATE decision_observations SET model_status='working',lease=?,"
                     "attempts=attempts+1 WHERE id=?", (lease, row["id"]))
        call_id = conn.execute("INSERT INTO decision_calls(event_id,symbol,started_at) VALUES(?,?,?)",
                               (row["id"], row["symbol"], now)).lastrowid
        return {**dict(row), "lease": lease, "call_id": call_id, "attempts": row["attempts"] + 1}


def interpret(job):
    evidence = json.loads(job["evidence"])
    context = {**evidence, "symbol": job["symbol"], "events": [
        {"id": i, **event} for i, event in enumerate(evidence["events"], 1)]}
    guide = (
        "你是交易研究员。你只能解读提供的已收盘证据。输出一份JSON："
        '{"action":"watch|conditional|avoid","summary":"局势与反方条件",'
        '"confirmation":"继续观察的确认条件","invalidation":"什么情形推翻",'
        '"refs":[1]}。refs 是用到的事件编号。'
        "有方向冲突或缺少大周期状态时，只可使用 watch 或 avoid。"
        "每个字段简短，用中文。禁止给出订单、杠杆、仓位、收益保证或编造数字。")
    answer = llm.chat([{"role": "system", "content": guide},
                       {"role": "user", "content": json.dumps(context, ensure_ascii=False)}],
                      max_tokens=320, temperature=0, timeout=16)
    if answer.get("error") or not answer.get("enabled"):
        return None
    obj = llm._json_block(answer.get("content"))
    if not isinstance(obj, dict) or not isinstance(obj.get("action"), str) \
            or obj["action"] not in ACTIONS:
        return None
    if (len({e["side"] for e in evidence["events"]}) > 1 or not evidence["context_4h"]) \
            and obj["action"] == "conditional":
        return None
    refs = obj.get("refs")
    if not isinstance(refs, list) or not refs or any(
        type(i) is not int or not 1 <= i <= len(context["events"]) for i in refs
    ):
        return None
    out = {"action": obj["action"], "refs": sorted(set(refs)),
           "model": str(answer.get("model") or "")[:100]}
    for key in ("summary", "confirmation", "invalidation"):
        value = obj.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > 240:
            return None
        out[key] = " ".join(value.split())[:160]
    return out


def finish(db, job, note, now, cfg):
    with closing(store.connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE decision_calls SET status=? WHERE id=?",
                     ("ok" if note else "failed", job["call_id"]))
        current = conn.execute("SELECT model_status,lease FROM decision_observations WHERE id=?",
                               (job["id"],)).fetchone()
        if not current or current["model_status"] != "working" or current["lease"] != job["lease"]:
            return
        expired = now >= job["observed_at"] + MODEL_WINDOW
        enabled = cfg.get("decision_enabled") and cfg.get("decision_llm")
        delivery = None
        if not enabled:
            status, note = "off", None
        elif expired:
            status, note = "expired", None
        elif not note:
            status = "queued" if job["attempts"] < 2 else "failed"
        else:
            status = "ready"
            if job["raw_queue_id"] and cfg.get("auto_push") and cfg.get("decision_push"):
                evidence = json.loads(job["evidence"])
                delivery = _send(conn, job["symbol"], evidence, job["id"], job["observed_at"], note)
        conn.execute("UPDATE decision_observations SET model_status=?,model_note=?,model_at=?,"
                     "available_at=?,model_queue_id=? WHERE id=?",
                     (status, json.dumps(note, ensure_ascii=False) if note else None,
                      now if note else None, now + 25_000, delivery, job["id"]))


def settle(db, symbol, bars, end):
    with closing(store.connect(db)) as conn, conn:
        due = conn.execute(
            "SELECT id,observed_at,evidence,model_at,outcome,model_outcome FROM decision_observations "
            "WHERE symbol=? AND ((outcome IS NULL AND observed_at<=?) "
            "OR (model_at IS NOT NULL AND model_outcome IS NULL AND model_at<=?)) "
            "ORDER BY closed_at LIMIT 100",
            (symbol, end - rules.HORIZON * MINUTE, end - rules.HORIZON * MINUTE)).fetchall()
        for row in due:
            evidence = json.loads(row["evidence"])
            for column, at in (("outcome", row["observed_at"]), ("model_outcome", row["model_at"])):
                if row[column] or not at:
                    continue
                result = rules.evaluate(evidence, at, bars, end)
                if result["status"] != "pending":
                    conn.execute(f"UPDATE decision_observations SET {column}=? "
                                 f"WHERE id=? AND {column} IS NULL", (json.dumps(result), row["id"]))


def view(db, cfg, symbol=None, after=0, limit=40):
    with closing(store.connect(db)) as conn:
        predicate = "d.id>?" + (" AND d.symbol=?" if symbol else "")
        params = (after, symbol) if symbol else (after,)
        order = "ASC" if after else "DESC"
        records = [dict(row) for row in conn.execute(
            f"SELECT d.id,d.symbol,d.observed_at,d.priority,d.evidence,d.model_status,d.attempts,"
            f"d.model_at,d.model_note,d.outcome,d.model_outcome,r.status AS delivery,"
            f"m.status AS model_delivery FROM decision_observations d "
            f"LEFT JOIN outbox r ON r.id=d.raw_queue_id LEFT JOIN outbox m ON m.id=d.model_queue_id "
            f"WHERE {predicate} ORDER BY d.id {order} LIMIT ?", (*params, limit))]
        for row in records:
            for key in ("evidence", "model_note", "outcome", "model_outcome"):
                row[key] = json.loads(row[key]) if row[key] else None
        feed = [dict(row) for row in conn.execute("SELECT * FROM decision_feed ORDER BY symbol")]
        now = clock()
        budgets = {key: conn.execute("SELECT COUNT(*) FROM decision_calls WHERE started_at>?",
                                     (now - period,)).fetchone()[0]
                   for key, period in (("hour", 60 * MINUTE), ("day", 1440 * MINUTE))}
    active = set(cfg.get("active_symbols") or [])
    return {"schema": rules.VERSION, "now": now, "enabled": cfg.get("decision_enabled", False),
            "llm": cfg.get("decision_llm", False), "qq": bool(cfg.get("auto_push") and cfg.get("decision_push")),
            "limits": {"hour": cfg.get("decision_calls_hour"), "day": cfg.get("decision_calls_day"),
                       "normal_qq_hour": cfg.get("decision_push_hour")},
            "calls": budgets, "feed": [row for row in feed if row["symbol"] in active],
            "unsupported": sorted(set(active) - {s for s in active if SYMBOL.fullmatch(s) and resolve(s)[0] == "binance"}),
            "rows": records}


def review(db, now):
    """Forward drilldown. Compare only matched samples and keep fill receipts distinct."""
    with closing(store.connect(db)) as conn:
        events = conn.execute(
            "SELECT id,model_status,model_at,model_note,outcome,model_outcome,observed_at "
            "FROM decision_observations WHERE observed_at>=? ORDER BY id",
            (now - 30 * 1440 * MINUTE,)).fetchall()
        receipts = conn.execute(
            "SELECT ref,d.symbol,recorded_at,payload,net_bps FROM decision_fills f "
            "JOIN decision_observations d ON d.id=f.event_id ORDER BY recorded_at DESC, ref LIMIT 40"
        ).fetchall()
        actual = conn.execute(
            "SELECT COUNT(*), AVG(net_bps) FROM decision_fills WHERE recorded_at>=?",
            (now - 30 * 1440 * MINUTE,)).fetchone()
    settled = []
    paired = []
    latency = []
    for row in events:
        outcome = json.loads(row["outcome"]) if row["outcome"] else {}
        model = json.loads(row["model_outcome"]) if row["model_outcome"] else {}
        note = json.loads(row["model_note"]) if row["model_note"] else {}
        if "net_bps" in outcome:
            settled.append(outcome["net_bps"])
            if note.get("action") == "conditional" and "net_bps" in model:
                paired.append((outcome["net_bps"], model["net_bps"]))
        if row["model_at"]:
            latency.append((row["model_at"] - row["observed_at"]) / 1000)
    return {"events": len(events), "settled": len(settled),
            "rule_net_bps": round(mean(settled), 4) if settled else None,
            "paired": len(paired),
            "paired_rule_net_bps": round(mean(x[0] for x in paired), 4) if paired else None,
            "paired_model_net_bps": round(mean(x[1] for x in paired), 4) if paired else None,
            "model_mean_latency_s": round(mean(latency), 2) if latency else None,
            "actual_count": actual[0], "actual_net_bps": round(actual[1], 4) if actual[1] is not None else None,
            "receipts": [{"ref": row["ref"], "symbol": row["symbol"],
                          **json.loads(row["payload"]), "net_bps": row["net_bps"]} for row in receipts]}


def import_fill(db, raw, now):
    """Record a user-supplied completed fill pair, at most once per external ref."""
    ref = raw.get("ref")
    if not isinstance(ref, str) or not re.fullmatch(r"[\w.:-]{1,64}", ref, re.ASCII):
        raise ValueError("invalid fill reference")
    fields = ("event_id", "entry_at", "exit_at", "side", "entry", "exit", "quantity", "fees")
    if any(type(raw.get(key)) not in (float, int) for key in fields):
        raise ValueError("missing numeric fill fields")
    row = {key: raw[key] for key in fields}
    if (any(type(row[key]) is not int for key in ("event_id", "entry_at", "exit_at", "side"))
            or not 0 < row["event_id"] < 2**63
            or not 0 < row["entry_at"] < row["exit_at"] <= now or row["side"] not in (1, -1)
            or not all(0 < row[key] <= 1e12 for key in ("entry", "exit", "quantity"))
            or not 0 <= row["fees"] <= row["entry"] * row["quantity"]):
        raise ValueError("invalid completed fill")
    entry_notional = row["entry"] * row["quantity"]
    net_bps = (row["side"] * (row["exit"] - row["entry"]) * row["quantity"]
               - row["fees"]) / entry_notional * 10_000
    if not math.isfinite(net_bps):
        raise ValueError("invalid fill amount")
    payload = json.dumps(row, sort_keys=True)
    with closing(store.connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        event = conn.execute("SELECT observed_at FROM decision_observations WHERE id=?",
                             (row["event_id"],)).fetchone()
        if not event or row["entry_at"] <= event["observed_at"]:
            raise ValueError("entry precedes observed event, or event is missing")
        previous = conn.execute("SELECT payload FROM decision_fills WHERE ref=?", (ref,)).fetchone()
        if previous and previous["payload"] != payload:
            raise FileExistsError("fill reference already used")
        if not previous:
            conn.execute("INSERT INTO decision_fills VALUES(?,?,?,?,?)",
                         (ref, row["event_id"], now, payload, round(net_bps, 4)))
        return {"ok": True, "ref": ref, "net_bps": round(net_bps, 4), "duplicate": bool(previous)}
