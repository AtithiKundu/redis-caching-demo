"""Performance comparison.

Every mode runs the SAME list of operations on its own temporary database and
its own cache keys, so your real data and dashboard counters are not touched.
"""
import os
import random
import tempfile
import time

from database import Database, SAMPLE_PRODUCTS
from strategies import ALL_MODES, CachingService


def make_operations(count, read_percent, seed=42):
    """A fixed 'random' list of reads and writes (same seed = same list)."""
    rng = random.Random(seed)
    reads = round(count * read_percent / 100)
    kinds = ["read"] * reads + ["write"] * (count - reads)
    rng.shuffle(kinds)
    return [(kind, rng.randint(1, len(SAMPLE_PRODUCTS))) for kind in kinds]


def _average(values):
    return round(sum(values) / len(values), 2) if values else 0


def run_benchmark(store, key_prefix, ttl, delay_ms, count=50, read_percent=80):
    operations = make_operations(count, read_percent)
    results = []
    with tempfile.TemporaryDirectory() as folder:
        for mode in ALL_MODES:
            db = Database(os.path.join(folder, f"{mode}.db"), delay_ms)
            service = CachingService(db, store, f"{key_prefix}bench:{mode}:", ttl)
            service.wipe()                      # start with an empty cache
            read_times, write_times = [], []
            try:
                started = time.perf_counter()
                for number, (kind, product_id) in enumerate(operations):
                    if kind == "read":
                        read_times.append(service.read(product_id, mode)["time_ms"])
                    else:
                        data = {"name": f"Item {product_id}", "category": "Test",
                                "price": 100 + number, "stock": number}
                        write_times.append(service.update(product_id, data, mode)["time_ms"])
                request_ms = (time.perf_counter() - started) * 1000

                flush_started = time.perf_counter()
                service.flush()                 # only Write-Behind has work here
                flush_ms = (time.perf_counter() - flush_started) * 1000

                s = service.stats().get(mode)
                if s is None:                   # "none" is not a caching strategy
                    s = {"db_reads": len(read_times), "db_writes": len(write_times),
                         "hit_ratio": 0}
                results.append({
                    "mode": mode,
                    "avg_read_ms": _average(read_times),
                    "avg_write_ms": _average(write_times),
                    "db_reads": s["db_reads"],
                    "db_writes": s["db_writes"],
                    "hit_ratio": s["hit_ratio"],
                    "request_ms": round(request_ms, 1),
                    "flush_ms": round(flush_ms, 1),
                })
            finally:
                service.wipe()
    return {"operations": count, "read_percent": read_percent,
            "db_delay_ms": delay_ms, "results": results}
