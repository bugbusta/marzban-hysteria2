"""Memory budget for the panel process: measures its memory, and when it nears the budget releases what can be released
(garbage, allocator arenas, registered caches). Everything is pull-based and cheap (one /proc read), no extra threads.

  pressure() -> 0 fine, 1 soft (>= soft% of the budget), 2 hard (>= hard%)
  register(fn)  -> a cache that can be dropped at any time (it must rebuild itself on demand)
Heavy jobs ask ``pressure()`` and switch to small batches / disk when it is not 0.
"""
import ctypes
import gc
import logging
import os
import time
from typing import Callable, Dict, List

log = logging.getLogger("uvicorn.error")
_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_caches: List[Callable[[], None]] = []
_state: Dict[str, float] = {"last_relieve": 0.0, "relieved": 0, "freed_mb": 0.0}


def register(fn: Callable[[], None]) -> None:
    if fn not in _caches:
        _caches.append(fn)


def rss_mb() -> float:
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * _PAGE / 1048576
    except Exception:
        return 0.0


def cgroup_mb() -> float:
    for p in ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory/memory.usage_in_bytes"):
        try:
            with open(p) as f:
                return int(f.read().strip()) / 1048576
        except Exception:
            continue
    return 0.0


def settings():
    from app.google_api import settings as gs
    s = gs.get()
    return s.memory_guard, int(s.memory_budget_mb), int(s.memory_soft_pct), int(s.memory_hard_pct)


def pressure() -> int:
    try:
        on, budget, soft, hard = settings()
    except Exception:
        return 0
    if not on:
        return 0
    used = rss_mb()
    if used >= budget * hard / 100:
        return 2
    if used >= budget * soft / 100:
        return 1
    return 0


def trim() -> None:
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def relieve(force: bool = False) -> float:
    """Free what can be freed; returns the MB released (best effort)."""
    before = rss_mb()
    for fn in list(_caches):
        try:
            fn()
        except Exception as exc:
            log.debug("membudget cache drop failed: %s", exc)
    gc.collect()
    trim()
    freed = max(0.0, before - rss_mb())
    _state.update(last_relieve=time.time(), relieved=_state["relieved"] + 1, freed_mb=round(freed, 1))
    return freed


def tick() -> int:
    p = pressure()
    if p:
        freed = relieve()
        if p == 2:
            log.warning("membudget: hard pressure (%.0f MB used), released %.0f MB", rss_mb(), freed)
    return p


def status() -> Dict:
    try:
        on, budget, soft, hard = settings()
    except Exception:
        on, budget, soft, hard = True, 560, 75, 90
    return {"enabled": on, "budget_mb": budget, "soft_pct": soft, "hard_pct": hard, "rss_mb": round(rss_mb(), 1),
            "cgroup_mb": round(cgroup_mb(), 1), "pressure": pressure(), **{k: _state[k] for k in ("relieved", "freed_mb", "last_relieve")}}
