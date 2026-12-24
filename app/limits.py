import time
from threading import Lock

MAX_KEYS = 10_000  # memory ki hadd


class Limiter:
    """Ek key ke liye `window` seconds mein `limit` baar tak ijazat."""

    def __init__(self, limit: int, window: int):
        self.limit, self.window = limit, window
        self.hits, self.lock = {}, Lock()

    def _recent(self, key):
        now = time.monotonic()
        recent = [t for t in self.hits.get(key, []) if now - t < self.window]
        if recent:
            self.hits[key] = recent
        else:
            self.hits.pop(key, None)
        return recent

    def blocked(self, key) -> bool:
        with self.lock:
            return len(self._recent(key)) >= self.limit

    def add(self, key):
        with self.lock:
            if len(self.hits) >= MAX_KEYS:
                for old in list(self.hits):
                    self._recent(old)
                if len(self.hits) >= MAX_KEYS:
                    self.hits.pop(next(iter(self.hits)))
            self.hits.setdefault(key, []).append(time.monotonic())

    def allow(self, key) -> bool:
        with self.lock:
            recent = self._recent(key)
            if len(recent) >= self.limit:
                return False
        self.add(key)
        return True

    def clear(self, key):
        with self.lock:
            self.hits.pop(key, None)
