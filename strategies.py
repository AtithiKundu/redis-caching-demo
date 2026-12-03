"""Cache-Aside, Write-Through and Write-Behind, plus hit/miss counting."""
import json
import sqlite3
import threading
import time
from collections import deque

from database import now

STRATEGIES = ("cache_aside", "write_through", "write_behind")
ALL_MODES = ("none",) + STRATEGIES          # "none" = no cache (for comparison)
STAT_FIELDS = ("hits", "misses", "reads", "writes", "db_reads", "db_writes",
               "read_ms", "write_ms")


class NotFound(Exception):
    pass


class CachingService:
    def __init__(self, db, store, prefix, ttl):
        self.db = db
        self.store = store
        self.prefix = prefix
        self.ttl = ttl
        # One lock keeps web requests and the background worker from colliding.
        self.lock = threading.RLock()
        self.events = deque(maxlen=20)      # what the worker did recently
        self._event_number = 0

    # ---------- key names ----------
    def product_key(self, product_id):
        return f"{self.prefix}product:{product_id}"

    @property
    def pending_key(self):
        return f"{self.prefix}wb:pending"

    def stats_key(self, mode):
        return f"{self.prefix}stats:{mode}"

    # ---------- small helpers ----------
    def _count(self, mode, field, amount=1):
        self.store.hincrbyfloat(self.stats_key(mode), field, amount)

    def _cached(self, product_id):
        raw = self.store.get(self.product_key(product_id))
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:                   # damaged entry: treat it as a miss
            self.store.delete(self.product_key(product_id))
            return None

    def _pending(self, product_id):
        raw = self.store.hget(self.pending_key, product_id)
        return json.loads(raw) if raw else None

    def _cache_put(self, product, expires=True):
        self.store.set(self.product_key(product["id"]), json.dumps(product),
                       ex=self.ttl if expires else None)

    @staticmethod
    def _check_mode(mode):
        if mode not in ALL_MODES:
            raise ValueError("Unknown caching strategy.")

    def _result(self, mode, kind, started, product, steps, outcome=None):
        elapsed = (time.perf_counter() - started) * 1000
        self._count(mode, f"{kind}s")
        self._count(mode, f"{kind}_ms", elapsed)
        return {"product": product, "steps": steps, "outcome": outcome,
                "time_ms": round(elapsed, 2), "strategy": mode}

    # ---------- READ (the same for all three strategies) ----------
    def read(self, product_id, mode):
        self._check_mode(mode)
        with self.lock:
            started = time.perf_counter()
            if mode == "none":
                product = self.db.get_product(product_id)
                self._count(mode, "db_reads")
                if not product:
                    raise NotFound()
                return self._result(mode, "read", started, product,
                                    ["No cache: read from SQLite"])

            steps = ["Checked Redis"]
            product = self._cached(product_id)
            if product is None:
                # A waiting Write-Behind change is newer than SQLite.
                product = self._pending(product_id)
                if product:
                    self._cache_put(product, expires=False)
            if product:
                self._count(mode, "hits")
                steps.append("Cache HIT: answered from Redis")
                return self._result(mode, "read", started, product, steps, "hit")

            self._count(mode, "misses")
            steps.append("Cache MISS")
            product = self.db.get_product(product_id)
            self._count(mode, "db_reads")
            if not product:
                raise NotFound()
            self._cache_put(product)
            steps += ["Read from SQLite", f"Stored in Redis with TTL {self.ttl} s"]
            return self._result(mode, "read", started, product, steps, "miss")

    # ---------- CREATE ----------
    def create(self, data, mode):
        """New products always go to SQLite first, because SQLite creates the ID."""
        self._check_mode(mode)
        with self.lock:
            started = time.perf_counter()
            product = self.db.insert_product(data)
            self._count(mode, "db_writes")
            steps = ["Inserted into SQLite (it creates the new ID)"]
            if mode in ("write_through", "write_behind"):
                self._cache_put(product)
                steps.append("Stored in Redis")
            else:
                self.store.delete(self.product_key(product["id"]))
                steps.append("Not cached until it is first read")
            return self._result(mode, "write", started, product, steps)

    # ---------- UPDATE (this is where the strategies differ) ----------
    def update(self, product_id, data, mode):
        self._check_mode(mode)
        with self.lock:
            started = time.perf_counter()
            product = {"id": product_id, **data, "updated_at": now()}
            steps = []

            if mode == "write_behind":
                if not (self._pending(product_id) or self._cached(product_id)):
                    self._count(mode, "db_reads")
                    if not self.db.get_product(product_id):
                        raise NotFound()
                    steps.append("Checked in SQLite that the product exists")
                self.store.hset(self.pending_key, product_id, json.dumps(product))
                self._cache_put(product, expires=False)
                steps += ["Updated Redis", "Added to the waiting list (SQLite not changed yet)"]
                return self._result(mode, "write", started, product, steps)

            # Safety rule: save an older waiting change first, so it cannot
            # overwrite this newer one later.
            if self._pending(product_id):
                self._save_one(product_id)
                steps.append("Saved the older waiting change first")

            if not self.db.update_product(product):
                raise NotFound()
            self._count(mode, "db_writes")
            steps.append("Updated SQLite")

            if mode == "write_through":
                try:
                    self._cache_put(product)
                except Exception:
                    self.store.delete(self.product_key(product_id))
                    raise
                steps.append("Updated Redis before replying")
            elif mode == "cache_aside":
                self.store.delete(self.product_key(product_id))
                steps.append("Deleted the old copy from Redis")
            return self._result(mode, "write", started, product, steps)

    # ---------- DELETE ----------
    def delete(self, product_id, mode):
        self._check_mode(mode)
        with self.lock:
            started = time.perf_counter()
            if not self.db.delete_product(product_id):
                raise NotFound()
            self.store.hdel(self.pending_key, product_id)
            self.store.delete(self.product_key(product_id))
            self._count(mode, "db_writes")
            steps = ["Deleted from SQLite", "Removed from Redis and the waiting list"]
            return self._result(mode, "write", started, None, steps)

    # ---------- Write-Behind saving ----------
    def _save_one(self, product_id):
        product = self._pending(product_id)
        if not product:
            return False
        if self.db.update_product(product):
            self._count("write_behind", "db_writes")
        self.store.hdel(self.pending_key, product_id)    # only after SQLite succeeded
        self.store.expire(self.product_key(product_id), self.ttl)
        return True

    def flush(self):
        """Save all waiting changes to SQLite. Failed ones stay on the list."""
        with self.lock:
            saved, failed = 0, 0
            for field in list(self.store.hgetall(self.pending_key)):
                try:
                    saved += self._save_one(int(field))
                except sqlite3.Error:
                    failed += 1
            if saved or failed:
                self._event_number += 1
                message = f"Write-Behind saved {saved} change(s) to SQLite"
                if failed:
                    message += f"; {failed} failed and will be retried"
                self.events.append({"number": self._event_number, "message": message})
            return {"saved": saved, "failed": failed}

    # ---------- screens and controls ----------
    def pending_count(self):
        return self.store.hlen(self.pending_key)

    def products(self):
        """Newest version of every product, for the table (not counted)."""
        with self.lock:
            pending = self.store.hgetall(self.pending_key)
            rows = []
            for row in self.db.list_products():
                waiting = pending.get(str(row["id"]))
                rows.append({**(json.loads(waiting) if waiting else row),
                             "pending": bool(waiting)})
            return rows

    def cache_entries(self):
        with self.lock:
            database_rows = {row["id"]: row for row in self.db.list_products()}
            entries = []
            for key in self.store.scan_iter(match=f"{self.prefix}product:*"):
                product_id = int(key.rsplit(":", 1)[1])
                value = self._cached(product_id)
                if value is None:
                    continue
                entries.append({
                    "id": product_id,
                    "ttl": self.store.ttl(key),
                    "cache": value,
                    "database": database_rows.get(product_id),
                    "pending": self._pending(product_id) is not None,
                })
            return sorted(entries, key=lambda e: e["id"])

    def stats(self):
        result = {}
        for mode in STRATEGIES:
            raw = self.store.hgetall(self.stats_key(mode))
            s = {field: float(raw.get(field, 0)) for field in STAT_FIELDS}
            looked_up = s["hits"] + s["misses"]
            result[mode] = {
                **{f: int(s[f]) for f in STAT_FIELDS[:6]},
                "hit_ratio": round(100 * s["hits"] / looked_up, 1) if looked_up else 0,
                "avg_read_ms": round(s["read_ms"] / s["reads"], 2) if s["reads"] else 0,
                "avg_write_ms": round(s["write_ms"] / s["writes"], 2) if s["writes"] else 0,
            }
        return result

    def clear_cache(self):
        """Empty cached products. Waiting changes are saved first."""
        with self.lock:
            if self.flush()["failed"]:
                raise sqlite3.OperationalError("Could not save waiting changes.")
            keys = list(self.store.scan_iter(match=f"{self.prefix}product:*"))
            if keys:
                self.store.delete(*keys)
            return len(keys)

    def wipe(self):
        """Delete all of this service's cache data, including the waiting list."""
        with self.lock:
            keys = list(self.store.scan_iter(match=f"{self.prefix}product:*"))
            keys += [self.pending_key] + [self.stats_key(m) for m in ALL_MODES]
            self.store.delete(*keys)
            self.events.clear()
