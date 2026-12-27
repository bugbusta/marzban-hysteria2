"""Read-only network diagnostics. Nothing here ever changes firewall rules.

TCP and UDP are reported separately on purpose: an open TCP port says nothing about the UDP
port Hysteria 2 (QUIC) needs. A server cannot prove inbound UDP reachability from itself, so
that is reported as "needs an external check" rather than guessed.
"""
import shutil
import socket
import subprocess
from typing import Dict, List, Optional

from . import hosts as hostmod, procnet
from .schema import Hysteria2Settings, is_ip
from .service import service


def _run(cmd: List[str], timeout: int = 8) -> Optional[str]:
    if not shutil.which(cmd[0]):
        return None
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (p.stdout or "") + (p.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return None


def port_usage(port: int, own_pid: Optional[int]) -> Dict:
    own = procnet.socket_inodes_of(own_pid) if own_pid else set()
    out: Dict = {}
    for proto in ("udp", "tcp"):
        holders = []
        for addr, p, inode in procnet.listeners(proto):
            if p != port:
                continue
            holders.append({"address": addr, "ours": inode in own,
                            "process": None if inode in own else procnet.process_owning(inode)})
        out[proto] = {"in_use": bool(holders), "listeners": holders,
                      "conflict": any(not h["ours"] for h in holders) if proto == "udp" else False}
    out["note"] = ("TCP and UDP are independent: Hysteria 2 uses UDP only. A TCP listener on the same "
                   "number does not conflict, and an open TCP port does not open UDP.")
    return out


def can_bind_udp(host: str, port: int) -> Dict:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((host, port))
        return {"ok": True}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}


def firewall_report(port: int) -> Dict:
    """Detect (not modify) rules that mention the UDP port."""
    tools: List[Dict] = []
    needle = str(port)
    for name, cmd in (("ufw", ["ufw", "status"]), ("iptables", ["iptables", "-S"]),
                      ("ip6tables", ["ip6tables", "-S"]), ("nft", ["nft", "list", "ruleset"]),
                      ("firewalld", ["firewall-cmd", "--list-all"])):
        out = _run(cmd)
        if out is None:
            continue
        denied = "permission denied" in out.lower() or "you must be root" in out.lower() or "not permitted" in out.lower()
        lines = [l for l in out.splitlines() if needle in l and ("udp" in l.lower() or "/udp" in l)]
        policy = [l for l in out.splitlines() if l.startswith("-P ")]
        tools.append({"tool": name, "readable": not denied, "udp_rules_for_port": lines[:10],
                      "default_policies": policy[:6]})
    detected = [t["tool"] for t in tools]
    if not tools:
        verdict = "no firewall tooling visible from inside this environment (container or none installed)"
    elif any(t["udp_rules_for_port"] for t in tools):
        verdict = "a rule mentioning this UDP port was found — verify it ACCEPTs"
    else:
        verdict = "no explicit UDP rule for this port found; check default policies and cloud/provider firewalls"
    return {"detected": detected, "tools": tools, "verdict": verdict,
            "advice": f"Allow inbound UDP {port} (e.g. `ufw allow {port}/udp`). This panel never edits firewall rules."}


def dns_report(settings: Hysteria2Settings) -> Dict:
    """Does every domain used by a host resolve (and to this server's public IP when that is known)?"""
    items = []
    for h in hostmod.active(settings):
        if is_ip(h.address):
            continue
        item: Dict = {"host": h.address, "id": h.id}
        try:
            item["a"] = sorted({r[4][0] for r in socket.getaddrinfo(h.address, None, socket.AF_INET)})
        except socket.gaierror as exc:
            item["a"], item["a_error"] = [], str(exc)
        items.append(item)
    return {"applicable": bool(items), "hosts": items}


def _local_addresses() -> Dict[str, List[str]]:
    res: Dict[str, List[str]] = {"ipv4": []}
    out = _run(["ip", "-o", "addr", "show", "scope", "global"])
    for line in (out or "").splitlines():
        parts = line.split()
        if "inet" in parts:
            res["ipv4"].append(parts[parts.index("inet") + 1])
    return res


def _outbound(family: int, host: str, port: int = 443) -> bool:
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(3)
            s.connect((host, port))
        return True
    except OSError:
        return False


def reachability_report(settings: Hysteria2Settings) -> Dict:
    local = _local_addresses()
    return {
        "local_addresses": local,
        "ipv4": {"has_global_address": bool(local["ipv4"]),
                 "outbound_ok": _outbound(socket.AF_INET, "1.1.1.1"),
                 "enabled_in_settings": True},
        "ipv6": {"disabled_by_design": True},
        "inbound_udp": "cannot be verified from the server itself — test from another network with "
                       "a Hysteria 2 client (or `hysteria ping`) after opening the UDP port",
    }


def run_all(settings: Hysteria2Settings) -> Dict:
    """One block per running/planned instance (server UDP port), plus the DNS check of domain hosts."""
    bind_host = settings.network.bind_address or "0.0.0.0"
    instances, problems = [], []
    for port, grp in hostmod.groups(settings).items():
        inst = service.instances.get(port)
        pid = inst.pid() if inst else None
        usage = port_usage(port, pid)
        item: Dict = {
            "port": port, "hosts": [h.id for h in grp],
            "listening": {"udp_bound_by_hysteria": any(h["ours"] for h in usage["udp"]["listeners"]),
                          "running": pid is not None},
            "port_usage": usage, "firewall": firewall_report(port),
        }
        if pid is None:
            item["bind_test"] = can_bind_udp(bind_host, port)  # only meaningful when we are not holding it
        if usage["udp"]["conflict"]:
            problems.append(f"UDP {port} is already used by another process")
        if settings.enabled and pid is None:
            problems.append(f"Hysteria 2 is enabled but not running on UDP {port}")
        instances.append(item)
    dns = dns_report(settings)
    for item in dns["hosts"]:
        if not item.get("a"):
            problems.append(f"{item['host']} does not resolve")
    return {"instances": instances, "dns": dns, "reachability": reachability_report(settings), "problems": problems}
