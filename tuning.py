"""Host-aware self tuning. Stdlib only, so config.py / app.db.base can import it before anything else.

What it does (and does not):
  * detect() reads the CPU count and memory limit the process may really use (cgroup v1/v2 aware, so a container
    limited to 512 MB is seen as 512 MB, not as the host's 64 GB);
  * profile() maps that to conservative defaults for settings the operator has NOT pinned (a value in the
    environment / .env always wins);
  * user_scaled_intervals() lengthens the polling jobs a little when the panel holds very many users.
Nothing here changes how Xray or Hysteria 2 route traffic; it only sizes caches, pools and polling intervals.
"""
import os
import re
from typing import Dict, Optional

MIB = 1024 * 1024


def _read(path: str) -> Optional[str]:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def cpu_count() -> float:
    """CPUs this process may use (fractional when a cgroup quota applies)."""
    n = float(len(os.sched_getaffinity(0))) if hasattr(os, "sched_getaffinity") else float(os.cpu_count() or 1)
    v2 = _read("/sys/fs/cgroup/cpu.max")
    if v2:
        quota, _, period = v2.partition(" ")
        if quota != "max" and period.isdigit() and int(period) > 0:
            n = min(n, int(quota) / int(period))
    else:
        q, p = _read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"), _read("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        if q and p and q.lstrip("-").isdigit() and int(q) > 0 and p.isdigit() and int(p) > 0:
            n = min(n, int(q) / int(p))
    return max(n, 0.1)


def mem_bytes() -> int:
    """Memory this process may use: the smaller of physical RAM and any cgroup limit."""
    total = 0
    meminfo = _read("/proc/meminfo") or ""
    m = re.search(r"MemTotal:\s+(\d+) kB", meminfo)
    if m:
        total = int(m.group(1)) * 1024
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        v = _read(path)
        if v and v.isdigit() and 0 < int(v) < (1 << 50):
            total = min(total, int(v)) if total else int(v)
    return total or 1024 * MIB


def detect() -> Dict:
    return {"cpus": round(cpu_count(), 2), "mem_bytes": mem_bytes()}


def tier(res: Dict) -> str:
    mem, cpus = res["mem_bytes"], res["cpus"]
    if mem < 768 * MIB or cpus < 0.75:
        return "tiny"
    if mem < 3 * 1024 * MIB or cpus < 1.5:
        return "small"
    if mem < 12 * 1024 * MIB or cpus < 4:
        return "medium"
    return "large"


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


MODES = ("auto", "low", "medium", "full")
SETTINGS_FILE = os.environ.get("TUNING_FILE") or ("/var/lib/marzban/tuning.json" if os.path.isdir("/var/lib/marzban") else "tuning.json")


def load_settings() -> Dict:
    """Operator's choice from the panel (persisted next to the database so it survives updates)."""
    import json
    try:
        with open(SETTINGS_FILE) as f:
            d = json.load(f)
        return {"mode": d.get("mode") if d.get("mode") in MODES else "auto"}
    except (OSError, ValueError):
        return {"mode": "auto"}


def save_settings(mode: str) -> None:
    import json
    if mode not in MODES:
        raise ValueError("mode must be one of %s" % ", ".join(MODES))
    tmp = SETTINGS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"mode": mode}, f)
    os.replace(tmp, SETTINGS_FILE)


def effective_mode(res: Optional[Dict] = None, mode: Optional[str] = None) -> str:
    """low / medium / full. `auto` follows the hardware tier."""
    mode = mode or load_settings()["mode"]
    if mode != "auto":
        return mode
    return {"tiny": "low", "small": "low", "medium": "medium", "large": "full"}[tier(res or detect())]


def profile(res: Optional[Dict] = None, mode: Optional[str] = None) -> Dict:
    """Sizing for the settings the operator did not pin. low = least RAM/CPU, full = most caching and fastest polling."""
    res = res or detect()
    eff = effective_mode(res, mode)
    mem = res["mem_bytes"]
    share = {"low": 0.02, "medium": 0.04, "full": 0.08}[eff]
    # SQLAlchemy keeps up to ~15 SQLite connections (5 + 10 overflow); each has its own page cache, so the per
    # connection cache is a share of RAM divided by that
    cache_kib = int(_clamp(mem * share / 15 / 1024, 2048 if eff == "low" else 4096, 65536 if eff == "full" else 49152))
    mmap = int(_clamp(mem * {"low": 0.04, "medium": 0.08, "full": 0.12}[eff], 16 * MIB, {"low": 64, "medium": 256, "full": 512}[eff] * MIB))
    cpu_f = {"low": 3, "medium": 4, "full": 6}[eff]
    return {
        "tier": tier(res),
        "mode": mode or load_settings()["mode"],
        "effective": eff,
        "sqlite_cache_kib": cache_kib,
        "sqlite_mmap_bytes": mmap,
        "pool_size": int(_clamp(res["cpus"] * cpu_f, 10, 40)),          # never below the upstream default of 10
        "pool_overflow": int(_clamp(res["cpus"] * 2 * cpu_f, 30, 80)),  # never below the upstream default of 30
    }


def pinned(name: str) -> bool:
    """True when the operator set this variable (environment or .env, which config.py loads into the environment)."""
    return name in os.environ


def adaptive_factor() -> Dict:
    """Auto mode watches the machine instead of only counting users: when the 5-minute load per CPU is high or memory is
    scarce, the polling jobs are spaced out (they are the panel's own CPU consumers) so Xray / Hysteria keep the CPU; when
    the host is idle they return to the base interval. Returns {"factor": >= 1.0, "reasons": [...], "load_per_cpu", "mem_available_pct"}."""
    reasons, factor = [], 1.0
    try:
        load5 = os.getloadavg()[1]
    except OSError:
        load5 = 0.0
    per_cpu = load5 / max(cpu_count(), 1.0)
    if per_cpu > 3:
        factor, reasons = 3.0, ["load per CPU above 3"]
    elif per_cpu > 1.5:
        factor, reasons = 2.0, ["load per CPU above 1.5"]
    elif per_cpu > 1.0:
        factor, reasons = 1.5, ["load per CPU above 1"]
    avail_pct = None
    m = re.search(r"MemAvailable:\s+(\d+) kB", _read("/proc/meminfo") or "")
    t = re.search(r"MemTotal:\s+(\d+) kB", _read("/proc/meminfo") or "")
    if m and t and int(t.group(1)) > 0:
        avail_pct = round(100.0 * int(m.group(1)) / int(t.group(1)), 1)
        if avail_pct < 8:
            factor, reasons = max(factor, 2.0), reasons + ["less than 8% memory available"]
        elif avail_pct < 15:
            factor, reasons = max(factor, 1.5), reasons + ["less than 15% memory available"]
    return {"factor": factor, "reasons": reasons, "load_per_cpu": round(per_cpu, 2), "mem_available_pct": avail_pct}


def user_scaled_intervals(users: int, tier_name: str, effective: str = "medium", factor: float = 1.0) -> Dict[str, int]:
    """Polling intervals (seconds) for the background jobs. low polls less often (saves CPU), full polls faster.
    Above 2 000 users every mode backs off a little so one cycle can finish before the next starts. Limits are still
    enforced, just a few seconds later."""
    base = {"low": 20, "medium": 10, "full": 6}.get(effective, 10)
    extra = 0 if users <= 2000 else 5 if users <= 8000 else 15 if users <= 20000 else 30
    if tier_name == "tiny" and users > 500:
        extra += 5
    f = max(1.0, min(3.0, factor))
    return {
        # never faster than 10 s (usage polling is the costly one) and never slower than a minute (limits stay enforced)
        "JOB_RECORD_USER_USAGES_INTERVAL": int(min(60, max(base, 10) * f + extra)),
        "JOB_REVIEW_USERS_INTERVAL": int(min(60, base * f + extra)),
    }


def sqlite_pragmas(prof: Optional[Dict] = None) -> Dict[str, int]:
    prof = prof or profile()
    return {"cache_kib": int(os.environ.get("SQLITE_CACHE_KIB") or prof["sqlite_cache_kib"]),
            "mmap": int(os.environ.get("SQLITE_MMAP_BYTES") or prof["sqlite_mmap_bytes"])}


# filled in by the hourly autotune job, shown by GET /api/system/tuning
RUNTIME: Dict = {"users": None, "intervals": {}}
