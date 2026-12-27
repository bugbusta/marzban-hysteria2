import threading
import time
from collections import defaultdict, deque


class SlidingWindow:
    """In-process sliding-window counter (per worker; the panel runs a single uvicorn process)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._hits = defaultdict(deque)

    def hit(self, key, limit: int, window: float) -> bool:
        """Record an attempt; False when ``limit`` attempts were already made in the last ``window`` seconds."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and now - q[0] > window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 20000:  # never grow without bound
                for k in [k for k, v in self._hits.items() if not v or now - v[-1] > window][:5000]:
                    self._hits.pop(k, None)
            return True

    def count(self, key, window: float) -> int:
        now = time.monotonic()
        with self._lock:
            q = self._hits.get(key)
            if not q:
                return 0
            while q and now - q[0] > window:
                q.popleft()
            return len(q)

    def reset(self):
        with self._lock:
            self._hits.clear()


limiter = SlidingWindow()
