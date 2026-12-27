"""NAT / port-forward helper: check ONCE that ``public_ip:port`` reaches this server's Hysteria 2, then stay out of the way.

Hysteria 2 is QUIC over UDP. The check really connects (a short-lived Hysteria client started from the installed binary
against ``public_ip:port``) and treats "connected" or "server answered but rejected my throw-away password" as reachable.

Honest limits: the probe runs on the server itself. When the server sits behind NAT, many routers do not loop packets for
their own public address back inside ("hairpin"), so a failure is reported as *unverified*, never as proof that the
forward is broken. The result of a probe is remembered per (ip, port) so it runs only again after the pair changes."""
import ipaddress
import os
import re
import secrets
import subprocess
import tempfile
import time
from datetime import datetime
from typing import Dict, List, Optional

from app.db import GetDB
from app.db.models import PanelSetting

from . import diagnostics, procnet
from .schema import Hysteria2Settings, ObfsType

KEY = "hysteria2_nat_probe"
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class NatError(ValueError):
    pass


def check_address(ip: str, port: int) -> ipaddress.IPv4Address:
    try:
        addr = ipaddress.IPv4Address((ip or "").strip())
    except ValueError:
        raise NatError("public IP must be a valid IPv4 address (IPv6 is never used)")
    if not 1 <= int(port) <= 65535:
        raise NatError("port must be 1-65535")
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_link_local or addr.is_reserved:
        raise NatError(f"{addr} is not a usable public address")
    if addr.is_private or addr in _CGNAT:
        raise NatError(f"{addr} is a private / carrier-grade NAT address: nothing from the internet can reach it, so no "
                       "certificate or port forward can work with it. Use the router's public (WAN) address.")
    return addr


def _load() -> Dict:
    """Stored probe records: {"pairs": {"ip:port": record}}. The older single-record shape is read as one pair."""
    with GetDB() as db:
        row = db.get(PanelSetting, KEY)
        val = dict(row.value) if row and row.value else {}
    if "pairs" in val:
        return val
    if val.get("ip"):
        return {"pairs": {f"{val['ip']}:{int(val.get('port', 0))}": val}}
    return {"pairs": {}}


def last_probe() -> Optional[Dict]:
    pairs = _load()["pairs"]
    return max(pairs.values(), key=lambda r: r.get("at", ""), default=None)


def remember(ip: str, port: int, verdict: str, accepted: bool) -> Dict:
    rec = {"ip": ip, "port": int(port), "verdict": verdict, "accepted": bool(accepted),
           "at": datetime.utcnow().isoformat(timespec="seconds") + "Z"}
    data = _load()
    pairs = dict(data["pairs"])
    pairs[f"{ip}:{int(port)}"] = rec
    for old in sorted(pairs, key=lambda k: pairs[k].get("at", ""))[:-50]:   # keep the table small
        pairs.pop(old, None)
    with GetDB() as db:
        row = db.get(PanelSetting, KEY)
        if row is None:
            db.add(PanelSetting(key=KEY, value={"pairs": pairs}))
        else:
            row.value = {"pairs": pairs}
        db.commit()
    return rec


def already_checked(ip: str, port: int) -> Optional[Dict]:
    """The stored record when this exact (ip, port) was already probed and accepted: the probe is one-time."""
    rec = _load()["pairs"].get(f"{ip}:{int(port)}")
    return rec if rec and rec.get("accepted") else None


def _client_attempt(binary: str, ip: str, port: int, s: Hysteria2Settings, timeout: float) -> Dict:
    """Run a Hysteria client against ip:port. Returns {"reached": bool, "detail": str}."""
    cfg = ["server: %s:%d" % (ip, port), "auth: nat-probe-%s" % secrets.token_hex(8),
           "tls:", "  insecure: true"]
    if s.tls.sni:
        cfg.append("  sni: %s" % s.tls.sni)
    if s.obfs.type == ObfsType.salamander and s.obfs.password:
        cfg += ["obfs:", "  type: salamander", "  salamander:", "    password: %s" % s.obfs.password]
    # a free loopback port for the (unused) local proxy listener
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        lport = sock.getsockname()[1]
    cfg += ["socks5:", "  listen: 127.0.0.1:%d" % lport]
    fd, path = tempfile.mkstemp(prefix="hy2probe-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(cfg) + "\n")
        os.chmod(path, 0o600)
        proc = subprocess.Popen([binary, "client", "-c", path, "--disable-update-check"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, deadline = [], time.monotonic() + timeout
        import select
        try:
            while time.monotonic() < deadline:
                r, _, _ = select.select([proc.stdout], [], [], 0.25)
                if r:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    out.append(line.strip())
                    low = line.lower()
                    if "connected to server" in low:
                        return {"reached": True, "authenticated": True, "detail": "QUIC handshake and login succeeded"}
                    if "(remote)" in low:       # a QUIC/TLS alert sent BY the peer: something answered on that address
                        return {"reached": True, "authenticated": False,
                                "detail": "the server answered with a TLS alert (%s)" % line.strip()[-90:]}
                    if "authentication error" in low or ("auth" in low and "fail" in low):
                        return {"reached": True, "authenticated": False,
                                "detail": "the server answered (it rejected the throw-away test login, as expected)"}
                if proc.poll() is not None and not r:
                    break
        finally:
            proc.kill()
            proc.wait(timeout=5)
        tail = " | ".join(out[-3:])[:300]
        return {"reached": False, "detail": tail or "no answer within %.0f s" % timeout}
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def probe(ip: str, port: int, s: Hysteria2Settings, binary: str, timeout: float = 8.0) -> Dict:
    """Full one-shot report. verdict: reachable | unverified | not_listening | invalid."""
    addr = check_address(ip, port)
    ip = str(addr)
    checks: List[Dict] = []
    hints: List[str] = []

    pid_listening = any(p == s.network.udp_port for _a, p, _i in procnet.listeners("udp"))
    checks.append({"name": "hysteria_listening", "ok": pid_listening,
                   "detail": f"UDP {s.network.udp_port} on this server"})
    if not pid_listening:
        hints.append(f"Hysteria 2 is not listening on UDP {s.network.udp_port}: enable/start it first.")
        return {"ip": ip, "port": int(port), "verdict": "not_listening", "checks": checks, "hints": hints}

    local = [a.split("/")[0] for a in diagnostics._local_addresses().get("ipv4", [])]
    own = ip in local
    checks.append({"name": "ip_on_this_host", "ok": True,
                   "detail": "the address is configured on this server (direct public IP)" if own else
                             "not configured on this server: it is the router's public address (NAT), as expected"})
    if not own and int(port) != s.network.udp_port:
        hints.append(f"Make sure the router forwards UDP {port} (outside) -> UDP {s.network.udp_port} (this server).")
    if not own:
        hints.append("Forward UDP only for Hysteria. For an automatic certificate for the IP the router must ALSO "
                     "forward TCP 80 (or 443) to this server.")

    res = _client_attempt(binary, ip, int(port), s, timeout)
    checks.append({"name": "end_to_end", "ok": res["reached"], "detail": res["detail"]})
    if res["reached"]:
        verdict = "reachable"
    else:
        verdict = "unverified"
        if own:
            hints.append("The IP is on this server yet nothing answered: a firewall (ufw/iptables/cloud security group) "
                         f"probably blocks UDP {port}.")
        else:
            hints.append("No answer from inside: either the forward/firewall is not open, or the router does not support "
                         "hairpin NAT (cannot loop packets to its own public IP). Test once from another network "
                         "(mobile data) with a Hysteria client; you can continue anyway.")
    return {"ip": ip, "port": int(port), "verdict": verdict, "checks": checks, "hints": hints}
