"""Botun bellek bütçesi: RSS'i ölç, eşik aşılınca çöpü ve allocator arenalarını bırak, ağır işleri küçük parçalara/diske al."""
import ctypes
import gc
import os

import config

_PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def rss_mb() -> float:
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * _PAGE / 1048576
    except Exception:
        return 0.0


def budget_mb() -> int:
    try:
        return int(config.load().get("bot_memory_budget_mb") or 160)
    except (TypeError, ValueError):
        return 160


def pressure() -> int:
    """0 rahat · 1 yumuşak (>=%70) · 2 sert (>=%88)."""
    used, b = rss_mb(), budget_mb()
    return 2 if used >= b * 0.88 else 1 if used >= b * 0.70 else 0


def relieve() -> float:
    before = rss_mb()
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass
    return max(0.0, before - rss_mb())
