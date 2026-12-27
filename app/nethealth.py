"""Live network / host health: the numbers behind "pings are bad" or "connections freeze under load".

Reads only /proc (the panel container shares the host's network namespace, so /proc/net is the host's). Two samples one
second apart turn the kernel's counters into rates; every verdict says what it means and what to change."""
import os
import re
import time
from typing import Dict, List, Optional

import tuning


def _read(path: str) -> str:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


def _table(path: str, section: str) -> Dict[str, int]:
    """Parse the two-line 'Name: a b c' / 'Name: 1 2 3' blocks of /proc/net/snmp and /proc/net/netstat."""
    lines = [l for l in _read(path).splitlines() if l.startswith(section + ":")]
    out: Dict[str, int] = {}
    for i in range(0, len(lines) - 1, 2):
        names, vals = lines[i].split()[1:], lines[i + 1].split()[1:]
        for n, v in zip(names, vals):
            try:
                out[n] = int(v)
            except ValueError:
                pass
    return out


def _cpu() -> Dict[str, int]:
    for l in _read("/proc/stat").splitlines():
        if l.startswith("cpu "):
            p = [int(x) for x in l.split()[1:9]]
            return {"total": sum(p), "idle": p[3], "iowait": p[4], "steal": p[7]}
    return {"total": 0, "idle": 0, "iowait": 0, "steal": 0}


def _snap() -> Dict:
    snmp = _read("/proc/net/snmp")
    tmp = {}
    for sec in ("Tcp", "Udp"):
        tmp[sec] = _table("/proc/net/snmp", sec)
    ext = _table("/proc/net/netstat", "TcpExt")
    return {"t": time.monotonic(), "cpu": _cpu(), "tcp": tmp["Tcp"], "udp": tmp["Udp"], "ext": ext}


def _meminfo() -> Dict[str, int]:
    out = {}
    for l in _read("/proc/meminfo").splitlines():
        m = re.match(r"(\w+):\s+(\d+) kB", l)
        if m:
            out[m.group(1)] = int(m.group(2))
    return out


def _item(key: str, status: str, detail: str, fix: str = "") -> Dict:
    return {"key": key, "status": status, "detail": detail, "fix": fix}


def measure() -> Dict:
    a = _snap()
    time.sleep(1.0)
    b = _snap()
    dt = max(b["t"] - a["t"], 0.5)
    d = lambda sec, k: max(0, b[sec].get(k, 0) - a[sec].get(k, 0))  # noqa: E731

    cpus = max(tuning.cpu_count(), 1.0)
    try:
        load1, load5, _ = os.getloadavg()
    except OSError:
        load1 = load5 = 0.0
    dc = {k: b["cpu"][k] - a["cpu"][k] for k in b["cpu"]}
    tot = max(dc["total"], 1)
    steal, iowait = 100.0 * dc["steal"] / tot, 100.0 * dc["iowait"] / tot
    busy = 100.0 - 100.0 * dc["idle"] / tot - iowait

    mem = _meminfo()
    mem_total, mem_avail = mem.get("MemTotal", 1), mem.get("MemAvailable", mem.get("MemFree", 0))
    avail_pct = 100.0 * mem_avail / max(mem_total, 1)
    swap_total, swap_free = mem.get("SwapTotal", 0), mem.get("SwapFree", 0)
    swap_used_pct = 100.0 * (swap_total - swap_free) / swap_total if swap_total else 0.0

    ct_count = _read("/proc/sys/net/netfilter/nf_conntrack_count").strip()
    ct_max = _read("/proc/sys/net/netfilter/nf_conntrack_max").strip()
    ct_pct = 100.0 * int(ct_count) / int(ct_max) if ct_count.isdigit() and ct_max.isdigit() and int(ct_max) else None
    fd = _read("/proc/sys/fs/file-nr").split()
    fd_pct = 100.0 * int(fd[0]) / int(fd[2]) if len(fd) >= 3 and int(fd[2]) else None

    out_segs, retr = d("tcp", "OutSegs"), d("tcp", "RetransSegs")
    retr_pct = 100.0 * retr / out_segs if out_segs > 50 else 0.0
    listen_over = d("ext", "ListenOverflows") + d("ext", "ListenDrops")
    udp_rcv, udp_snd = d("udp", "RcvbufErrors"), d("udp", "SndbufErrors")
    metrics = {
        "cpus": round(cpus, 2), "load1": round(load1, 2), "load5": round(load5, 2), "load_per_cpu": round(load5 / cpus, 2),
        "cpu_busy_pct": round(busy, 1), "cpu_steal_pct": round(steal, 1), "cpu_iowait_pct": round(iowait, 1),
        "mem_available_pct": round(avail_pct, 1), "swap_used_pct": round(swap_used_pct, 1),
        "conntrack_pct": None if ct_pct is None else round(ct_pct, 1),
        "conntrack_count": int(ct_count) if ct_count.isdigit() else None, "conntrack_max": int(ct_max) if ct_max.isdigit() else None,
        "fd_pct": None if fd_pct is None else round(fd_pct, 1),
        "tcp_out_segments_s": round(out_segs / dt), "tcp_retrans_pct": round(retr_pct, 2),
        "listen_drops_s": round(listen_over / dt, 1), "udp_rcvbuf_errors_s": round(udp_rcv / dt, 1), "udp_sndbuf_errors_s": round(udp_snd / dt, 1),
        "listen_drops_total": b["ext"].get("ListenOverflows", 0) + b["ext"].get("ListenDrops", 0),
        "udp_buffer_errors_total": b["udp"].get("RcvbufErrors", 0) + b["udp"].get("SndbufErrors", 0),
    }

    checks: List[Dict] = []
    lp = metrics["load_per_cpu"]
    checks.append(_item("load", "fail" if lp > 3 else "warn" if lp > 1.5 else "ok", f"load {metrics['load5']} on {metrics['cpus']} CPU(s)",
                        "the CPU is saturated: every connection (and every ping) waits. Use Power mode Low/Auto, stop heavy jobs, or a bigger VPS" if lp > 1.5 else ""))
    checks.append(_item("steal", "fail" if steal > 20 else "warn" if steal > 8 else "ok", f"CPU stolen by the hypervisor {metrics['cpu_steal_pct']}%",
                        "noisy neighbours on the same physical host: ask the provider to move the VPS" if steal > 8 else ""))
    checks.append(_item("iowait", "warn" if iowait > 20 else "ok", f"disk wait {metrics['cpu_iowait_pct']}%", "slow disk: check logs/SQLite size and free space" if iowait > 20 else ""))
    checks.append(_item("memory", "fail" if avail_pct < 8 else "warn" if avail_pct < 15 else "ok", f"{metrics['mem_available_pct']}% memory available, swap {metrics['swap_used_pct']}% used",
                        "memory is short: the kernel is reclaiming/swapping and everything stalls. Lower the power mode or add RAM" if avail_pct < 15 or swap_used_pct > 50 else ""))
    if ct_pct is not None:
        checks.append(_item("conntrack", "fail" if ct_pct > 85 else "warn" if ct_pct > 60 else "ok",
                            f"connection table {metrics['conntrack_count']} / {metrics['conntrack_max']} ({metrics['conntrack_pct']}%)",
                            "a full table DROPS new connections (pings fail, sites hang): turn on 'Connection tracking' in Host network and apply" if ct_pct > 60 else ""))
    checks.append(_item("retransmits", "fail" if retr_pct > 5 else "warn" if retr_pct > 2 else "ok", f"TCP retransmissions {metrics['tcp_retrans_pct']}% of sent segments",
                        "packets are being lost on the path/NIC: if it stays high check the provider network" if retr_pct > 2 else ""))
    checks.append(_item("accept_queue", "fail" if listen_over > 0 else "ok", f"accept-queue drops {metrics['listen_drops_s']}/s (since boot {metrics['listen_drops_total']})",
                        "a program (Xray/panel) is too slow to accept connections and the kernel queue overflows: apply Host network (raises somaxconn) and lower the power mode load" if listen_over > 0 else ""))
    checks.append(_item("udp_buffers", "warn" if (udp_rcv or udp_snd) else "ok", f"UDP buffer drops {metrics['udp_rcvbuf_errors_s'] + metrics['udp_sndbuf_errors_s']}/s (since boot {metrics['udp_buffer_errors_total']})",
                        "QUIC/Hysteria packets are dropped for lack of buffer: turn on 'UDP buffers' in Host network and apply" if (udp_rcv or udp_snd) else ""))
    if fd_pct is not None:
        checks.append(_item("files", "warn" if fd_pct > 70 else "ok", f"file descriptors {metrics['fd_pct']}% in use", "raise fs.file-max (Host network apply does)" if fd_pct > 70 else ""))
    bad = [c for c in checks if c["status"] == "fail"] or [c for c in checks if c["status"] == "warn"]
    return {"metrics": metrics, "checks": checks, "summary": bad[0]["key"] if bad else None,
            "verdict": "fail" if any(c["status"] == "fail" for c in checks) else "warn" if bad else "ok"}
