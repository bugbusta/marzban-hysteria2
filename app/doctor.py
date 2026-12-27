"""Self checks ("marzban doctor" / GET /api/system/doctor).

Every check returns {name, status: ok|warn|fail|info, detail, fix}. The checks only READ (no repair is attempted),
and one failing check never prevents the others from running."""
import json
import os
import resource
import shutil
import sys
from typing import Callable, Dict, List

import tuning
from config import SQLALCHEMY_DATABASE_URL

UPDATE_STATE = os.environ.get("MARZBAN_UPDATE_STATE", "/var/lib/marzban/update/state.json")


def _r(name: str, status: str, detail: str, fix: str = "") -> Dict:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


def _proc(path: str):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _find_proc(name: str):
    """pid of a running process whose executable is called `name` (this works from the CLI too, where the panel's
    in-process objects are not running)."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = f.read().split(b"\0")
        except OSError:
            continue
        if argv and os.path.basename(argv[0].decode(errors="ignore")) == name:
            return int(pid)
    return None


def check_database() -> List[Dict]:
    from sqlalchemy import text
    from app.db import GetDB
    out = []
    try:
        with GetDB() as db:
            db.execute(text("SELECT 1"))
            users = db.execute(text("SELECT COUNT(*) FROM users")).scalar()
            out.append(_r("database", "ok", f"reachable, {users} users"))
            if SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
                res = db.execute(text("PRAGMA quick_check")).fetchall()
                bad = [r[0] for r in res if r[0] != "ok"]
                out.append(_r("sqlite_integrity", "fail" if bad else "ok",
                              "; ".join(bad[:3]) if bad else "PRAGMA quick_check = ok",
                              "restore the newest backup (marzban-update rollback / backups folder)" if bad else ""))
                mode = db.execute(text("PRAGMA journal_mode")).scalar()
                out.append(_r("sqlite_wal", "ok" if str(mode).lower() == "wal" else "warn", f"journal_mode={mode}",
                              "WAL gives much better concurrency; remove SQLITE_TUNING=0" if str(mode).lower() != "wal" else ""))
                path = SQLALCHEMY_DATABASE_URL.split("sqlite:///", 1)[-1]
                if os.path.exists(path):
                    size = os.path.getsize(path)
                    wal = os.path.getsize(path + "-wal") if os.path.exists(path + "-wal") else 0
                    out.append(_r("sqlite_size", "warn" if wal > 512 * 1024 * 1024 else "ok",
                                  f"db {size // 1048576} MiB, wal {wal // 1048576} MiB"))
    except Exception as exc:
        out.append(_r("database", "fail", str(exc)[:200], "check SQLALCHEMY_DATABASE_URL and the database service"))
    return out


def check_migrations() -> List[Dict]:
    try:
        from alembic.config import Config
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory
        from app.db.base import engine
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        cfg = Config(os.path.join(root, "alembic.ini"))
        cfg.set_main_option("script_location", os.path.join(root, "app", "db", "migrations"))
        heads = set(ScriptDirectory.from_config(cfg).get_heads())
        with engine.connect() as conn:
            current = set(MigrationContext.configure(conn).get_current_heads())
        if current == heads:
            return [_r("migrations", "ok", f"at head ({', '.join(sorted(heads))})")]
        return [_r("migrations", "fail", f"database at {sorted(current)}, code expects {sorted(heads)}",
                   "run: alembic upgrade head (the container does it at start)")]
    except Exception as exc:
        return [_r("migrations", "warn", f"could not check: {str(exc)[:160]}")]


def check_resources() -> List[Dict]:
    out = []
    res = tuning.detect()
    prof = tuning.profile(res)
    out.append(_r("resources", "info",
                  f"{res['cpus']} CPU, {res['mem_bytes'] // 1048576} MiB RAM available to the panel, tier {prof['tier']}"))
    data = os.path.dirname(UPDATE_STATE.rstrip("/")) if os.path.isdir(os.path.dirname(UPDATE_STATE)) else "/"
    for target in {"/var/lib/marzban" if os.path.isdir("/var/lib/marzban") else "/", data}:
        du = shutil.disk_usage(target)
        pct = du.free * 100 // du.total
        status = "fail" if du.free < 300 * 1048576 else "warn" if (du.free < 2 * 1024 ** 3 or pct < 10) else "ok"
        out.append(_r(f"disk {target}", status, f"{du.free // 1048576} MiB free ({pct}%)",
                      "free some space; updates need ~2 GiB for the image build" if status != "ok" else ""))
    avail = _proc("/proc/meminfo") or ""
    for line in avail.splitlines():
        if line.startswith("MemAvailable:"):
            kib = int(line.split()[1])
            out.append(_r("memory", "warn" if kib * 1024 < 100 * 1048576 else "ok", f"{kib // 1024} MiB available on the host",
                          "add RAM/swap" if kib * 1024 < 100 * 1048576 else ""))
    soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:
        used = len(os.listdir("/proc/self/fd"))
    except OSError:
        used = -1
    st = "fail" if soft < 4096 else "warn" if soft < 65535 else "ok"
    out.append(_r("open files limit", st, f"limit {soft}, in use {used}",
                  "raise nofile (docker-compose ulimits / marzban tune)" if st != "ok" else ""))
    return out


def check_network() -> List[Dict]:
    out = []
    cc = _proc("/proc/sys/net/ipv4/tcp_congestion_control")
    if cc is not None:
        qd = _proc("/proc/sys/net/core/default_qdisc") or "?"
        good = cc in ("cubic", "reno") and qd in ("fq_codel", "cake")
        out.append(_r("tcp congestion control", "ok" if good else "warn", f"{cc} / {qd}",
                      "run: marzban tune (classic congestion control + fair queueing, keeps ping flat under load)" if not good else ""))
    rmem = _proc("/proc/sys/net/core/rmem_max")
    h2 = os.environ.get("HYSTERIA2_ENABLED", "True").lower() in ("1", "true", "yes", "on")
    if rmem and rmem.isdigit() and h2:
        ok = int(rmem) >= 7_500_000
        out.append(_r("udp receive buffer (QUIC)", "ok" if ok else "warn", f"rmem_max={rmem}",
                      "Hysteria 2 / QUIC wants >= 7.5 MB: run marzban tune" if not ok else ""))
    v6 = _proc("/proc/sys/net/ipv6/conf/all/disable_ipv6")
    if v6 is not None:
        out.append(_r("ipv6", "ok" if v6 == "1" else "warn", "disabled on this host" if v6 == "1" else "enabled on this host",
                      "this project is IPv4 only: marzban tune disables IPv6" if v6 != "1" else ""))
    return out


def recent_recoveries(state: Dict, hours: int = 24):
    """(how many times Hysteria really crashed and was restarted in the last hours, the latest one). Old crashes are history, not a fault."""
    from datetime import datetime, timedelta
    since = (datetime.utcnow() - timedelta(hours=hours)).isoformat()
    hits = [r for r in (state.get("recoveries") or []) if str(r.get("at", "")) >= since]
    return len(hits), (hits[-1] if hits else None)


def check_services() -> List[Dict]:
    out = []
    try:
        from app import xray
        pid = None if xray.core.started else _find_proc("xray")
        up = bool(xray.core.started or pid)
        out.append(_r("xray core", "ok" if up else "fail",
                      f"{'running' if up else 'not running'} ({xray.core.version})",
                      "check the Xray config in Core Settings / logs" if not up else ""))
    except Exception as exc:
        out.append(_r("xray core", "warn", str(exc)[:120]))
    try:
        from app.hysteria2 import service as h2
        st = h2.service.status()
        if st.get("enabled"):
            ok = bool(st.get("running") or _find_proc("hysteria"))
            out.append(_r("hysteria 2", "ok" if ok else "fail", "running" if ok else "enabled but not running",
                          "open Hysteria 2 in the menu: the status card names the cause" if not ok else ""))
            try:  # every client-facing entry: where clients connect -> which UDP port the server really listens on
                from app.hysteria2 import procnet, store as h2s0
                bound = {pt for _a, pt, _i in procnet.listeners("udp")}
                for h in h2s0.load_settings().hosts:
                    if h.is_disabled:
                        continue
                    listening = h.listen_port in bound
                    mapped = h.client_port != h.listen_port
                    out.append(_r(f"hysteria 2 host {h.id}", "ok" if listening else "fail",
                                  f"clients use {h.address or '?'}:{h.client_port} -> server UDP {h.listen_port} "
                                  f"({'listening' if listening else 'NOT listening'}){', tls=' + h.tls_mode.value if h.tls_mode else ''}"
                                  f"{', pinned cert' if h.pin_sha256 else ''}{', allow-insecure' if h.allow_insecure else ''}",
                                  (f"nothing listens on UDP {h.listen_port}: check the Hysteria 2 page status/log" if not listening else
                                   f"tunnel/NAT: UDP {h.client_port} (outside) must be forwarded to UDP {h.listen_port} on this server; "
                                   "test with mobile data, and keep tunnel MTU >= 1280" if mapped else "")))
            except Exception:
                pass
            try:  # what could have cut sessions: restarts by the watchdog, sessions kicked by the policy check
                from app.hysteria2 import store as h2s
                stt = h2s.load_state()
                recent, last = recent_recoveries(stt)
                ls = stt.get("last_stats") or {}
                out.append(_r("hysteria 2 interruptions", "warn" if recent else "ok",
                              f"crashes in the last 24 h: {recent}, last sessions kicked={ls.get('kicked', 0)}, stats error={ls.get('error') or 'none'}"
                              + (f"; last at {last['at'][:16].replace('T', ' ')} UTC (UDP {last['port']}): {last['cause']}" if recent else ""),
                              "it was restarted automatically; if it repeats, run `marzban logs` and read the lines around that time" if recent else ""))
            except Exception:
                pass
        else:
            out.append(_r("hysteria 2", "info", "disabled"))
    except Exception as exc:
        out.append(_r("hysteria 2", "warn", str(exc)[:120]))
    try:
        from app.utils import membudget
        m = membudget.status()
        out.append(_r("memory budget", {0: "ok", 1: "warn", 2: "fail"}[m["pressure"]] if m["enabled"] else "info",
                      f"panel {m['rss_mb']} MB of {m['budget_mb']} MB budget (container total {m['cgroup_mb']} MB), released {m['relieved']}x",
                      "raise the budget in System > Automation, or lower the number of users/sessions" if m["pressure"] else ""))
    except Exception as exc:
        out.append(_r("memory budget", "warn", str(exc)[:120]))
    try:
        from app.device_limit import service as dl
        s = dl.get_settings(fresh=True)
        out.append(_r("device limit", "info",
                      "off" if not s.enabled else f"on, default {s.default_limit}, missing-id policy {s.missing_hwid_policy}"))
    except Exception as exc:
        out.append(_r("device limit", "warn", str(exc)[:120]))
    return out


def check_hysteria2_auth() -> List[Dict]:
    """Round-trip time of the loopback login backend every Hysteria 2 connection waits for (so every ping too).
    Uses a made-up credential: nothing is logged, no account is touched. Run it WHILE a bulk ping is going on."""
    if os.environ.get("HYSTERIA2_ENABLED", "True").lower() not in ("1", "true", "yes", "on"):
        return []
    import http.client
    import time
    from config import HYSTERIA2_AUTH_PORT
    from app.hysteria2 import store
    if not os.path.exists(os.path.join(store.data_dir(), "secrets.json")):
        return []
    token = store.secrets_store().get("auth_token", "")
    body = json.dumps({"addr": "127.0.0.1:1", "auth": "doctor-probe-not-a-credential", "tx": 0})
    ms: List[float] = []
    try:
        for _ in range(20):
            t0 = time.perf_counter()
            conn = http.client.HTTPConnection("127.0.0.1", HYSTERIA2_AUTH_PORT, timeout=3)
            try:
                conn.request("POST", f"/auth/{token}", body=body, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                if resp.status != 200:
                    return [_r("hysteria 2 login backend", "warn", f"unexpected HTTP {resp.status}")]
            finally:
                conn.close()
            ms.append((time.perf_counter() - t0) * 1000.0)
            time.sleep(0.05)
    except OSError:
        return [_r("hysteria 2 login backend", "info", "not listening (Hysteria 2 is not running)")]
    ms.sort()
    p50, p95, worst = ms[len(ms) // 2], ms[int(len(ms) * 0.95) - 1], ms[-1]
    st = "ok" if p95 <= 50 else "warn" if p95 <= 250 else "fail"
    return [_r("hysteria 2 login backend", st, f"20 logins: median {p50:.1f} ms, p95 {p95:.1f} ms, worst {worst:.1f} ms",
               "the panel process is too busy to answer logins quickly (every Hysteria 2 connection and ping waits for it): "
               "run `marzban logs | grep slow-job`, check System -> Performance -> Network health, "
               "keep PY_SWITCH_INTERVAL_MS at 1 or lower" if st != "ok" else "")]


def check_update() -> List[Dict]:
    try:
        with open(UPDATE_STATE) as f:
            st = json.load(f)
    except (OSError, ValueError):
        return [_r("updates", "info", "no update state yet (the host updater has not run, see marzban-update)")]
    if st.get("update_available"):
        return [_r("updates", "warn", f"update available: {st.get('current')} -> {st.get('latest')}", "marzban-update apply")]
    return [_r("updates", "ok", f"up to date ({st.get('current')}), last check {st.get('checked_at', '?')}")]


CHECKS: List[Callable[[], List[Dict]]] = [check_database, check_migrations, check_resources, check_network,
                                          check_services, check_hysteria2_auth, check_update]


def run() -> Dict:
    results: List[Dict] = []
    for fn in CHECKS:
        try:
            results.extend(fn())
        except Exception as exc:  # a broken check must not hide the others
            results.append(_r(fn.__name__, "warn", f"check crashed: {exc}"[:200]))
    worst = "fail" if any(r["status"] == "fail" for r in results) else "warn" if any(r["status"] == "warn" for r in results) else "ok"
    return {"status": worst, "checks": results}


if __name__ == "__main__":
    report = run()
    mark = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL", "info": "INFO"}
    for r in report["checks"]:
        print(f"[{mark[r['status']]}] {r['name']}: {r['detail']}" + (f"\n         -> {r['fix']}" if r["fix"] else ""))
    print(f"\nOverall: {report['status'].upper()}")
    sys.exit(0 if report["status"] != "fail" else 1)
