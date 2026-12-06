"""Prospective close-to-close research observations. Independent of live plans."""
from __future__ import annotations

import math

from nakedk.price_action import HOUR, STEP
from . import store

MAX_DELAY = HOUR


def observe(path, symbol, interval, profile, digest, version, observed_at):
    """Record at most once per signal and settle only against the exact close.

    This measures direction after actual collection. It creates no plan,
    notification, simulated fill, or estimated executable return.
    """
    research = interval.get("price_action") or {}
    decision = (research.get("profiles") or {}).get(profile)
    if not research.get("ready") or decision is None or not interval.get("candles"):
        return False
    closed = {
        int(item["t"]) + STEP: float(item["c"])
        for item in interval["candles"]
        if int(item["t"]) + STEP <= observed_at
        and math.isfinite(float(item["c"])) and float(item["c"]) > 0
    }
    if not closed:
        return False
    watermark = max(closed)
    signal = int(research["as_of"])
    side = {"long": 1, "short": -1}.get(decision.get("side"), 0)
    status = "pending" if side else "abstained"
    conn = store.connect(path)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            due = conn.execute(
                "SELECT id, side, price, target_at FROM pa_shadow "
                "WHERE symbol=? AND status='pending' AND target_at<=?",
                (symbol, watermark)).fetchall()
            for row in due:
                target = closed.get(row["target_at"])
                if target is None:
                    conn.execute("UPDATE pa_shadow SET status='missing', resolved_at=? WHERE id=?",
                                 (observed_at, row["id"]))
                else:
                    change = 100 * (target / row["price"] - 1)
                    signed = row["side"] * change
                    verdict = "hit" if signed > 0 else "miss" if signed < 0 else "flat"
                    conn.execute(
                        "UPDATE pa_shadow SET status=?, resolved_at=?, target_price=?, change_pct=? WHERE id=?",
                        (verdict, observed_at, target, change, row["id"]))
            if signal != watermark or not 0 <= observed_at - signal <= MAX_DELAY:
                return False
            query = conn.execute(
                "INSERT OR IGNORE INTO pa_shadow"
                "(symbol,profile,protocol_hash,params_version,signal_at,recorded_at,target_at,"
                " side,setup,reason,price,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (symbol, profile, digest, version, signal, observed_at, signal + STEP,
                 side, decision.get("setup"), decision.get("reason"), closed[signal], status))
            return bool(query.rowcount)
    finally:
        conn.close()


def report(path, symbol=None, limit=40):
    conn = store.connect(path)
    try:
        where = " WHERE symbol=?" if symbol else ""
        args = (symbol,) if symbol else ()
        stats = [dict(row) for row in conn.execute(
            "SELECT symbol,profile,protocol_hash,params_version,status,COUNT(*) AS n FROM pa_shadow"
            + where + " GROUP BY symbol,profile,protocol_hash,params_version,status "
            "ORDER BY symbol,profile,params_version LIMIT 300", args)]
        rows = [dict(row) for row in conn.execute(
            "SELECT symbol,profile,signal_at,recorded_at,target_at,resolved_at,side,setup,reason,"
            " price,target_price,change_pct,status,protocol_hash,params_version FROM pa_shadow"
            + where + " ORDER BY signal_at DESC,id DESC LIMIT ?", (*args, limit))]
        return {"counts": stats, "rows": rows}
    finally:
        conn.close()
