"""The cache: a real Redis server, or an in-memory imitation of it.

MemoryStore copies the few Redis commands we use, with the same names and
return values, so the rest of the project does not care which one it has.
"""
import fnmatch
import math
import threading
import time

try:
    import redis
    from redis.exceptions import RedisError
except ImportError:          # the "redis" package is not installed
    redis = None

    class RedisError(Exception):
        pass


class MemoryStore:
    """Simulation of Redis. Data disappears when the program stops."""

    def __init__(self):
        self._data = {}      # key -> [value, expiry time or None]
        self._lock = threading.RLock()

    def _entry(self, key):
        entry = self._data.get(key)
        if entry and entry[1] is not None and time.monotonic() >= entry[1]:
            del self._data[key]          # expired, exactly like TTL in Redis
            return None
        return entry

    def ping(self):
        return True

    def get(self, key):
        with self._lock:
            entry = self._entry(key)
            return entry[0] if entry else None

    def set(self, key, value, ex=None):
        with self._lock:
            expires = time.monotonic() + ex if ex is not None else None
            self._data[key] = [str(value), expires]
            return True

    def delete(self, *keys):
        with self._lock:
            removed = 0
            for key in keys:
                if self._entry(key):
                    del self._data[key]
                    removed += 1
            return removed

    def expire(self, key, seconds):
        with self._lock:
            entry = self._entry(key)
            if not entry:
                return False
            entry[1] = time.monotonic() + seconds
            return True

    def ttl(self, key):
        """-2 = key missing, -1 = no expiry, otherwise seconds left."""
        with self._lock:
            entry = self._entry(key)
            if not entry:
                return -2
            if entry[1] is None:
                return -1
            return math.ceil(entry[1] - time.monotonic())

    def scan_iter(self, match="*"):
        with self._lock:
            keys = [k for k in list(self._data) if self._entry(k)]
        return iter([k for k in keys if fnmatch.fnmatchcase(k, match)])

    # --- hashes (a small dictionary stored under one key) ---
    def _hash(self, key):
        entry = self._entry(key)
        if not entry:
            entry = self._data[key] = [{}, None]
        return entry[0]

    def hset(self, key, field, value):
        with self._lock:
            table = self._hash(key)
            is_new = str(field) not in table
            table[str(field)] = str(value)
            return int(is_new)

    def hget(self, key, field):
        with self._lock:
            entry = self._entry(key)
            return entry[0].get(str(field)) if entry else None

    def hgetall(self, key):
        with self._lock:
            entry = self._entry(key)
            return dict(entry[0]) if entry else {}

    def hdel(self, key, *fields):
        with self._lock:
            entry = self._entry(key)
            if not entry:
                return 0
            removed = sum(entry[0].pop(str(f), None) is not None for f in fields)
            if not entry[0]:
                del self._data[key]
            return removed

    def hlen(self, key):
        with self._lock:
            entry = self._entry(key)
            return len(entry[0]) if entry else 0

    def hincrbyfloat(self, key, field, amount):
        with self._lock:
            table = self._hash(key)
            total = float(table.get(field, 0)) + amount
            table[field] = repr(total)
            return total


def create_store(url, mode="auto"):
    """Return (store, is_simulated, message)."""
    if mode == "simulation":
        return MemoryStore(), True, "Simulation mode was requested."
    if redis is None:
        return MemoryStore(), True, "The 'redis' Python package is not installed."
    try:
        client = redis.Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=1, socket_timeout=2
        )
        client.ping()
        return client, False, "Connected to Redis."
    except (RedisError, OSError, ValueError) as error:
        return MemoryStore(), True, f"Redis is not reachable ({error})."
