"""Ordered, bounded background work for one Xray API connection.

Every change of a user used to start its own thread per inbound and node: a bulk change of 1000 users on 10 inbounds meant
10 000 threads at once, and two changes of the SAME user could overtake each other (an "add" landing after a later "remove"
re-enabled a disabled user). Work with the same key now always runs in the order it was queued, on a fixed number of threads."""
import logging
import threading
import zlib
from collections import deque

log = logging.getLogger("uvicorn.error")
IDLE_SECONDS = 20
# hourly usage rows of the main server have node_id NULL, which no unique constraint protects: the Xray and Hysteria2 jobs
# must not both create the row of the same user and hour (the usage chart would then count it twice)
USAGE_ROWS = threading.Lock()


class _Lane:
    def __init__(self, name: str):
        self._name, self._q, self._cv, self._alive = name, deque(), threading.Condition(), False

    def put(self, fn, args):
        with self._cv:
            self._q.append((fn, args))
            if self._alive:
                self._cv.notify()
            else:
                self._alive = True
                threading.Thread(target=self._run, name=self._name, daemon=True).start()

    def size(self) -> int:
        with self._cv:
            return len(self._q)

    def _run(self):
        while True:
            with self._cv:
                if not self._q and not self._cv.wait_for(lambda: self._q, IDLE_SECONDS):
                    self._alive = False       # under the lock: put() starts a new thread from here on
                    return
                fn, args = self._q.popleft()
            try:
                fn(*args)
            except Exception as exc:
                log.warning("xray: background user update failed: %s: %s", type(exc).__name__, exc)


class Lanes:
    def __init__(self, count: int = 4, name: str = "xray-ops"):
        self._lanes = [_Lane(f"{name}-{i}") for i in range(count)]

    def submit(self, key: str, fn, *args) -> None:
        self._lanes[zlib.crc32(key.encode()) % len(self._lanes)].put(fn, args)

    def pending(self) -> int:
        return sum(lane.size() for lane in self._lanes)
