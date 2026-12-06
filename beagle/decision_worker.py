"""Market, model and delivery loops run independently of one another."""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlencode

from nakedk import decision_rules as rules, llm
from nakedk.fetch import BASE
from nakedk.http import get_json
from nakedk.markets import resolve

from . import decision, engine, push, store

LOG = logging.getLogger(__name__)


class Monitor:
    def __init__(self, db, settings=engine.load_settings):
        self.db = db
        self.settings = settings
        self.stop = threading.Event()
        self.minute = {}
        self.context = {}
        self.retry = defaultdict(lambda: (0, 0))
        self.jobs = {}
        self.threads = []

    def start(self):
        for target in (self.scan, self.model, self.deliver):
            thread = threading.Thread(target=target, name=f"nk-decision-{target.__name__}", daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    @staticmethod
    def request(symbol, interval, limit):
        query = urlencode({"symbol": symbol, "interval": interval, "limit": limit})
        return get_json(f"{BASE}/api/v3/klines?{query}", timeout=4, max_retries=0)

    def collect(self, symbol, end):
        step = rules.MINUTE
        cfg = self.settings()
        if not cfg.get("decision_enabled") or symbol not in cfg["active_symbols"]:
            return True
        old = self.minute.get(symbol, ())
        try:
            incremental = old and 0 <= end - old[-1][0] - step <= 3 * step
            fresh = rules.market_bars(self.request(symbol, "1m", 5 if incremental else rules.WINDOW + 1),
                                      step, end)
            if incremental:
                recent = {r[0]: r for r in old}
                for row in fresh:
                    if row[0] in recent and row != recent[row[0]]:
                        raise ValueError("closed feed revision")
                    recent[row[0]] = row
                fresh = sorted(recent.values())[-rules.WINDOW:]
            fresh = fresh[-rules.WINDOW:]
            if not fresh or fresh[-1][0] + step != end:
                decision.feed_status(self.db, symbol, decision.clock(), "awaiting_close")
                return False
            self.minute[symbol] = fresh if rules.contiguous(fresh, step) else ()
        except (OSError, TypeError, ValueError) as exc:
            self.minute.pop(symbol, None)
            rate_limited = isinstance(exc, HTTPError) and exc.code in (418, 429)
            decision.feed_status(self.db, symbol, decision.clock(),
                                 "rate_limited" if rate_limited else "provider_error")
            return "rate_limited" if rate_limited else False

        four = 240 * step
        expected = (end // four) * four
        context, attempt = self.context.get(symbol, ((), 0))
        if (not context or context[-1][0] + four < expected) and end - attempt >= 5 * step:
            try:
                context = rules.market_bars(self.request(symbol, "4h", 20), four, end)
            except (OSError, TypeError, ValueError):
                pass
            self.context[symbol] = (context, end)
        stamp = decision.clock()
        facts = rules.observe(fresh, end, context)
        cfg = self.settings()
        if facts is None:
            decision.feed_status(self.db, symbol, stamp, "gap_or_warmup")
        elif cfg.get("decision_enabled") and symbol in cfg["active_symbols"]:
            decision.record(self.db, symbol, facts, stamp, cfg)
        decision.settle(self.db, symbol, fresh, end)
        return facts is not None

    def scan(self):
        with ThreadPoolExecutor(max_workers=6, thread_name_prefix="nk-market") as pool:
            while not self.stop.is_set():
                try:
                    cfg = self.settings()
                    now = decision.clock()
                    end = ((now - 3_000) // rules.MINUTE) * rules.MINUTE
                    for symbol, (job, tick) in list(self.jobs.items()):
                        if job.done():
                            del self.jobs[symbol]
                            try:
                                result = job.result()
                            except Exception:
                                LOG.exception("decision scan failed for %s", symbol)
                                result = False
                            wait = 120_000 if result == "rate_limited" else 7_000
                            self.retry[symbol] = (tick if result is True else 0, now + wait)
                            if result == "rate_limited":
                                self._market_pause_until = now + wait
                    symbols = [s for s in cfg.get("active_symbols", [])
                               if decision.SYMBOL.fullmatch(s) and resolve(s)[0] == "binance"]
                    for symbol in set(self.minute) - set(symbols) - self.jobs.keys():
                        self.minute.pop(symbol, None)
                        self.context.pop(symbol, None)
                        self.retry.pop(symbol, None)
                    if cfg.get("decision_enabled") and now >= getattr(self, "_market_pause_until", 0):
                        for symbol in symbols:
                            last, retry_at = self.retry[symbol]
                            if (len(self.jobs) < 6 and symbol not in self.jobs and end > last
                                    and now >= retry_at and now - end < 55_000):
                                self.jobs[symbol] = (pool.submit(self.collect, symbol, end), end)
                except Exception:
                    LOG.exception("decision scheduler failed")
                self.stop.wait(2)

    def model(self):
        while not self.stop.is_set():
            try:
                cfg = self.settings()
                if cfg.get("decision_enabled") or cfg.get("decision_llm"):
                    job = decision.claim(self.db, decision.clock(), cfg,
                                         cfg.get("decision_llm") and llm.status().get("enabled"))
                    if job:
                        try:
                            note = decision.interpret(job)
                        except Exception:
                            LOG.exception("decision interpretation failed")
                            note = None
                        decision.finish(self.db, job, note, decision.clock(), self.settings())
            except Exception:
                LOG.exception("decision model scheduler failed")
            self.stop.wait(3)

    def deliver(self):
        while not self.stop.is_set():
            try:
                cfg = self.settings()
                if cfg.get("decision_enabled") and cfg.get("decision_push") and cfg.get("auto_push"):
                    push.push_outbox(self.db, cfg, limit=6)
            except Exception:
                LOG.exception("decision delivery scheduler failed")
            self.stop.wait(3)


if __name__ == "__main__":
    store.init(engine.DB_PATH)
    monitor = Monitor(engine.DB_PATH).start()
    try:
        while not monitor.stop.wait(60):
            pass
    except KeyboardInterrupt:
        monitor.stop.set()
