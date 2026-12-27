"""Live health of the panel process itself (what the System tab shows, and what keeps a long-running panel steady).

* request timing (time to first byte, so a slow client link is not blamed on the panel) for the API and subscriptions
* background-job timing and failures (fed by the scheduler listeners in app/__init__.py)
* process memory history, database latency, free disk
* ``findings()`` turns those numbers into plain statements with a severity, ``watchdog_tick()`` repairs what can be repaired
  without a restart (dead database connections, glibc heap that never shrinks)
Everything is in memory and bounded; nothing here can raise into a request.
"""
import ctypes
import logging
import os
import shutil
import threading
import time
from collections import deque
from typing import Dict, List, Optional

import psutil

log = logging.getLogger("uvicorn.error")

_started = time.time()
_lock = threading.Lock()
_requests: deque = deque(maxlen=2000)           # (timestamp, category, ttfb_ms, status, key)
_jobs: Dict[str, Dict] = {}
_rss: deque = deque(maxlen=120)                 # (timestamp, bytes), one per minute -> two hours
_state = {"db_failures": 0, "db_resets": 0, "trimmed_at": 0.0, "last_db_ms": None, "last_trim_freed": 0}


# ---------------------------------------------------------------- requests
def categorize(path: str, sub_prefix: str) -> Optional[str]:
    if path.startswith(sub_prefix):
        return "subscription"
    if path.startswith("/api/"):
        return "api"
    return None


def _key(cat: str, path: str) -> str:
    if cat == "subscription":
        return "subscription"
    parts = [p for p in path.split("/") if p][:3]
    # numeric / long segments are identifiers, not routes
    return "/" + "/".join("{id}" if (p.isdigit() or len(p) > 24) else p for p in parts)


def record_request(cat: str, path: str, seconds: float, status: int) -> None:
    # the bot's long poll is held open on purpose (up to 30 s): waiting is not slowness. Its failures still count.
    # the health check (/api/system/doctor) takes seconds by design, so it is not panel slowness either
    if path.rstrip("/").endswith(("/api/google-api/poll", "/api/system/doctor")) and status < 500:
        return
    _requests.append((time.time(), cat, seconds * 1000.0, status, _key(cat, path)))


def _pct(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    return round(values[min(len(values) - 1, int(len(values) * p))], 1)


def request_summary(window: int = 300) -> Dict:
    cut = time.time() - window
    rows = [r for r in list(_requests) if r[0] >= cut]
    out: Dict[str, Dict] = {}
    for cat in ("api", "subscription"):
        r = [x for x in rows if x[1] == cat]
        ms = [x[2] for x in r]
        out[cat] = {"count": len(r), "p50_ms": _pct(ms, 0.5), "p95_ms": _pct(ms, 0.95), "max_ms": round(max(ms), 1) if ms else 0.0,
                    "errors_5xx": sum(1 for x in r if x[3] >= 500)}
    by_key: Dict[str, List[float]] = {}
    for x in rows:
        if x[1] == "api":
            by_key.setdefault(x[4], []).append(x[2])
    slow = sorted(({"path": k, "count": len(v), "p95_ms": _pct(v, 0.95)} for k, v in by_key.items() if len(v) >= 3),
                  key=lambda d: d["p95_ms"], reverse=True)[:5]
    out["slowest"] = slow
    out["window_seconds"] = window
    return out


# ---------------------------------------------------------------- jobs
def record_job(job_id: str, seconds: Optional[float], error: Optional[str] = None) -> None:
    with _lock:
        j = _jobs.setdefault(job_id, {"runs": 0, "errors": 0, "last_s": 0.0, "max_s": 0.0, "avg_s": 0.0, "last_error": None, "last_at": 0.0})
        j["runs"] += 1
        j["last_at"] = time.time()
        if error:
            j["errors"] += 1
            j["last_error"] = error[:200]
        if seconds is not None:
            j["last_s"] = round(seconds, 3)
            j["max_s"] = round(max(j["max_s"], seconds), 3)
            j["avg_s"] = round(j["avg_s"] + (seconds - j["avg_s"]) / min(j["runs"], 50), 3)


def job_stats() -> Dict[str, Dict]:
    with _lock:
        return {k: dict(v) for k, v in _jobs.items()}


# ---------------------------------------------------------------- process / database / disk
def process_info() -> Dict:
    p = psutil.Process()
    try:
        fds = p.num_fds()
    except Exception:
        fds = None
    return {"rss": p.memory_info().rss, "threads": p.num_threads(), "fds": fds, "uptime_s": int(time.time() - _started)}


def _sqlite_path() -> Optional[str]:
    from config import SQLALCHEMY_DATABASE_URL as url
    if not url.startswith("sqlite"):
        return None
    path = url.split("///", 1)[-1]
    return path if os.path.isabs(path) else os.path.abspath(path)


def database_info() -> Dict:
    from sqlalchemy import text
    from app.db.base import engine
    info: Dict = {"kind": engine.dialect.name, "ping_ms": None, "size": None, "wal": None, "pool": None, "error": None}
    t = time.perf_counter()
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
        info["ping_ms"] = round((time.perf_counter() - t) * 1000, 1)
    except Exception as exc:
        info["error"] = type(exc).__name__
    try:
        info["pool"] = engine.pool.status()
    except Exception:
        pass
    path = _sqlite_path()
    if path:
        for key, p in (("size", path), ("wal", path + "-wal")):
            try:
                info[key] = os.path.getsize(p)
            except OSError:
                pass
    return info


def disk_info() -> Dict:
    from config import HYSTERIA2_DATA_DIR
    for p in (os.path.dirname(_sqlite_path() or "") or "", HYSTERIA2_DATA_DIR, "/var/lib/marzban", "/"):
        if p and os.path.isdir(p):
            u = shutil.disk_usage(p)
            return {"path": p, "total": u.total, "free": u.free}
    return {}


def scheduler_info() -> Dict:
    from datetime import datetime, timezone
    from app import scheduler
    now = datetime.now(timezone.utc)
    jobs, late = [], 0
    stats = job_stats()
    for j in scheduler.get_jobs():
        nxt = getattr(j, "next_run_time", None)      # pending jobs (scheduler not started yet) have none
        interval = getattr(j.trigger, "interval", None)
        lag = 0.0
        if nxt is not None and interval is not None:
            lag = max(0.0, (now - nxt).total_seconds())
            if lag > max(30.0, 2 * interval.total_seconds()):
                late += 1
        st = stats.get(j.id) or stats.get(getattr(j.func, "__name__", ""), {})
        jobs.append({"id": j.id if len(j.id) != 32 else j.name,   # automatic ids are random hex: show the function's name
                      "interval_s": int(interval.total_seconds()) if interval else None,
                     "lag_s": round(lag, 1), **{k: st.get(k) for k in ("runs", "errors", "last_s", "max_s", "avg_s", "last_error")}})
    jobs.sort(key=lambda d: (d["max_s"] or 0), reverse=True)
    return {"count": len(jobs), "late": late, "jobs": jobs[:12]}


# ---------------------------------------------------------------- machine
_history: deque = deque(maxlen=180)      # one point per minute = the last three hours


def machine_info() -> Dict:
    from app.utils.system import cpu_usage, realtime_bandwidth
    vm, sw, bw = psutil.virtual_memory(), psutil.swap_memory(), realtime_bandwidth()
    try:
        load = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        load = None
    cpu = cpu_usage()
    return {"cpu_percent": round(cpu.percent, 1), "cpus": cpu.cores, "load": load, "mem_total": vm.total,
            "mem_available": vm.available, "mem_percent": round(100 * (1 - vm.available / vm.total), 1),
            "swap_total": sw.total, "swap_used": sw.used, "net_in": bw.incoming_bytes, "net_out": bw.outgoing_bytes}


def remember_machine() -> None:
    m = machine_info()
    _history.append({"t": int(time.time()), "cpu": m["cpu_percent"], "mem": m["mem_percent"],
                     "in": m["net_in"], "out": m["net_out"]})


def history() -> List[Dict]:
    return list(_history)


# ---------------------------------------------------------------- upkeep the operator can start from the System tab
_upkeep = threading.Lock()


def backup_dir() -> str:
    return os.path.join(os.path.dirname(_sqlite_path() or "/var/lib/marzban/x"), "panel-backups")


def list_backups() -> List[Dict]:
    try:
        names = sorted((n for n in os.listdir(backup_dir()) if n.startswith("db-") and n.endswith(".sqlite3")), reverse=True)
        return [{"name": n, "size": os.path.getsize(os.path.join(backup_dir(), n))} for n in names]
    except OSError:
        return []


def _need_space(factor: float) -> None:
    path = _sqlite_path()
    free = shutil.disk_usage(os.path.dirname(path)).free
    if free < os.path.getsize(path) * factor + 100 * 1024 * 1024:
        raise RuntimeError("not enough free disk space")


def backup_database(keep: int = 5) -> Dict:
    """Consistent copy of the live SQLite database (online backup API), verified, newest ``keep`` are kept."""
    import sqlite3
    path = _sqlite_path()
    if not path:
        raise RuntimeError("only for SQLite; MySQL is backed up with: marzban backup")
    with _upkeep:
        _need_space(1.2)
        d = backup_dir()
        os.makedirs(d, mode=0o700, exist_ok=True)
        name = time.strftime("db-%Y%m%d-%H%M%S.sqlite3", time.gmtime())
        tmp = os.path.join(d, name + ".tmp")
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        try:
            src, dst = sqlite3.connect(path, timeout=30), sqlite3.connect(tmp)
            try:
                src.backup(dst, pages=2000, sleep=0.01)
                if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("the copy did not pass the integrity check")
            finally:
                dst.close()
                src.close()
            os.replace(tmp, os.path.join(d, name))
        finally:
            for leftover in (tmp, tmp + "-journal", tmp + "-wal", tmp + "-shm"):
                if os.path.exists(leftover):
                    os.remove(leftover)
        for old in list_backups()[keep:]:
            os.remove(os.path.join(d, old["name"]))
        return {"name": name, "size": os.path.getsize(os.path.join(d, name))}


def compact_database() -> Dict:
    """Give free pages of the SQLite file back to the disk and refresh the query planner's statistics."""
    import sqlite3
    path = _sqlite_path()
    if not path:
        raise RuntimeError("only for SQLite")
    with _upkeep:
        _need_space(2.2)
        total = lambda: sum(os.path.getsize(p) for p in (path, path + "-wal") if os.path.exists(p))  # noqa: E731
        before = total()
        con = sqlite3.connect(path, timeout=20, isolation_level=None)
        try:
            con.execute("VACUUM")
            con.execute("PRAGMA optimize")
            con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            con.close()
        return {"before": before, "after": total()}


def free_memory() -> Dict:
    import gc
    gc.collect()
    return {"freed": _malloc_trim(), "rss": psutil.Process().memory_info().rss}


# ---------------------------------------------------------------- findings
def findings(data: Dict) -> List[Dict]:
    """[{level: ok|warn|bad, key, value}] — the statements the System tab prints."""
    out: List[Dict] = []

    def add(level, key, **kw):
        out.append({"level": level, "key": key, **kw})

    api, sub = data["requests"]["api"], data["requests"]["subscription"]
    if api["count"] >= 5 and api["p95_ms"] > 1500:
        add("bad", "api_slow", value=api["p95_ms"])
    elif api["count"] >= 5 and api["p95_ms"] > 500:
        add("warn", "api_slow", value=api["p95_ms"])
    if sub["count"] >= 5 and sub["p95_ms"] > 800:
        add("warn", "sub_slow", value=sub["p95_ms"])
    if api["errors_5xx"] + sub["errors_5xx"] >= 3:
        add("warn", "errors_5xx", value=api["errors_5xx"] + sub["errors_5xx"])
    db = data["database"]
    if db.get("error"):
        add("bad", "db_down", value=db["error"])
    elif (db.get("ping_ms") or 0) > 200:
        add("warn", "db_slow", value=db["ping_ms"])
    if (db.get("wal") or 0) > 512 * 1024 * 1024:
        add("warn", "wal_big", value=db["wal"])
    sch = data["scheduler"]
    if sch["late"]:
        add("warn", "jobs_late", value=sch["late"])
    failing = [j["id"] for j in sch["jobs"] if (j.get("errors") or 0) >= 3 and j.get("last_error")]
    if failing:
        add("warn", "jobs_failing", value=", ".join(failing[:3]))
    d = data["disk"]
    if d and d["total"] and d["free"] / d["total"] < 0.08:
        add("bad", "disk_low", value=round(100 * d["free"] / d["total"], 1))
    elif d and d["total"] and d["free"] / d["total"] < 0.15:
        add("warn", "disk_low", value=round(100 * d["free"] / d["total"], 1))
    m = data.get("machine") or {}
    if m.get("load") and m["load"][1] > 2 * m["cpus"]:
        add("warn", "load_high", value=m["load"][1])
    if m.get("mem_percent", 0) > 95:
        add("bad", "ram_full", value=m["mem_percent"])
    elif m.get("mem_percent", 0) > 88:
        add("warn", "ram_full", value=m["mem_percent"])
    cores = data.get("cores") or {}
    if cores.get("xray_started") is False:
        add("bad", "xray_down")
    if cores.get("hysteria2_enabled") and not cores.get("hysteria2_instances"):
        add("bad", "hysteria_down")
    hist = list(_rss)
    if len(hist) >= 30:
        first, last = hist[0][1], hist[-1][1]
        if first and last > first * 1.5 and last - first > 150 * 1024 * 1024:
            add("warn", "mem_growth", value=round(100 * (last - first) / first))
    if not out:
        add("ok", "all_good")
    return out


# ---------------------------------------------------------------- self-repair
def _malloc_trim() -> int:
    """Give freed heap pages back to the OS. glibc keeps them, so a Python process that once handled a big list or a
    thousand-user page looks 'fat' forever (the classic slow memory climb of a long-running panel)."""
    try:
        before = psutil.Process().memory_info().rss
        ctypes.CDLL("libc.so.6").malloc_trim(0)
        return max(0, before - psutil.Process().memory_info().rss)
    except Exception:
        return 0


def watchdog_tick() -> None:
    """Called every minute by app/jobs/watchdog.py."""
    from sqlalchemy import text
    from app.db.base import engine
    try:
        _rss.append((time.time(), psutil.Process().memory_info().rss))
    except Exception:
        pass
    try:
        remember_machine()
    except Exception as exc:
        log.debug("watchdog: machine sample failed: %s", exc)
    t = time.perf_counter()
    try:
        with engine.connect() as c:
            c.execute(text("SELECT 1"))
        _state["db_failures"] = 0
        _state["last_db_ms"] = round((time.perf_counter() - t) * 1000, 1)
    except Exception as exc:
        _state["db_failures"] += 1
        log.warning("watchdog: database check failed (%d in a row): %s", _state["db_failures"], type(exc).__name__)
        if _state["db_failures"] >= 3:
            engine.dispose()                      # throw away poisoned/half-open connections; new ones are made on demand
            _state["db_resets"] += 1
            _state["db_failures"] = 0
            log.warning("watchdog: database connection pool was reset")
    if time.time() - _state["trimmed_at"] > 600:
        _state["trimmed_at"] = time.time()
        _state["last_trim_freed"] = _malloc_trim()
        if _state["last_trim_freed"] > 20 * 1024 * 1024:
            log.info("watchdog: returned %d MB of unused memory to the system", _state["last_trim_freed"] // (1024 * 1024))


def watchdog_state() -> Dict:
    return dict(_state)
