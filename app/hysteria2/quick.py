"""One-step ("Blitz style") setup: the operator only names an SNI (and optionally a port).

Everything else is generated: a self-signed certificate made by hysteria itself, its SHA-256 pin, a random Salamander
obfuscation password, a camouflage (masquerade) proxy to the SNI site, the public IPv4 of this server.
Clients get ``insecure=1&pinSHA256=...&obfs=salamander&obfs-password=...`` in their share link and verify the pinned
fingerprint, so no domain and no CA are needed. Obfuscation also hides the QUIC handshake (and with it the SNI) from
DPI, which is what makes this work on networks that block plain QUIC.
"""
import ipaddress
import os
import re
import secrets
import socket
import string
import time
import urllib.request
from typing import List, Optional

from . import certs
from .diagnostics import can_bind_udp
from .schema import Hysteria2Settings, is_ipv4

DEFAULT_SNI = "bts.com"
_IP_SERVICES = ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://ifconfig.me/ip", "https://checkip.amazonaws.com",
                "https://ipv4.ident.me", "https://api4.my-ip.io/ip", "https://ipinfo.io/ip", "https://v4.ident.me")


class QuickSetupError(Exception):
    """User-facing problem (bad SNI, no public IP, no free port ...)."""


def random_password(length: int = 24) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _is_public_v4(value: str) -> bool:
    try:
        ip = ipaddress.IPv4Address(value)
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)


_IP_CACHE: dict = {"value": None, "at": 0.0}


def detect_public_ipv4(timeout: float = 4.0) -> Optional[str]:
    """Public IPv4 of this host: HYSTERIA2_PUBLIC_IP override, else a few plain-text IP services (IPv4 only).
    A successful lookup is cached for 10 minutes (the dashboard asks on every Quick setup / ACME check)."""
    forced = os.environ.get("HYSTERIA2_PUBLIC_IP", "").strip()
    if forced and is_ipv4(forced):
        return forced
    if _IP_CACHE["value"] and time.time() - _IP_CACHE["at"] < 600:
        return _IP_CACHE["value"]
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def one(url):
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec - fixed https URLs
            return r.read(64).decode("ascii", "ignore").strip()

    # ask all services at once: the first usable answer wins (a blocked or slow one no longer delays the others)
    ex = ThreadPoolExecutor(max_workers=len(_IP_SERVICES))
    try:
        futs = [ex.submit(one, u) for u in _IP_SERVICES]
        for f in as_completed(futs, timeout=timeout + 2):
            try:
                text = f.result()
            except Exception:
                continue
            if _is_public_v4(text):
                _IP_CACHE.update(value=text, at=time.time())
                return text
    except Exception:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    # no outside service reachable: the address of the default-route interface (no packet is sent) -- right for any VPS that
    # has its public IPv4 directly on the NIC
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
            sk.connect(("192.0.2.1", 9))
            local = sk.getsockname()[0]
        if _is_public_v4(local):
            _IP_CACHE.update(value=local, at=time.time())
            return local
    except Exception:
        pass
    return None


_hint_started = {"v": False}


def cached_public_ipv4() -> Optional[str]:
    """Public IPv4 for UI hints without ever making the caller wait: the cached value, else a background lookup."""
    forced = os.environ.get("HYSTERIA2_PUBLIC_IP", "").strip()
    if forced and is_ipv4(forced):
        return forced
    if _IP_CACHE["value"] and time.time() - _IP_CACHE["at"] < 600:
        return _IP_CACHE["value"]
    if not _hint_started["v"]:
        _hint_started["v"] = True

        def _look():
            try:
                detect_public_ipv4()
            finally:
                _hint_started["v"] = False
        import threading
        threading.Thread(target=_look, name="hy2-ip-hint", daemon=True).start()
    return None


def pick_port(preferred: Optional[int] = None, avoid: Optional[int] = None) -> int:
    """The requested port if it can be bound, else 8443, else a random free high UDP port."""
    candidates: List[int] = [p for p in (preferred, 8443) if p]
    for _ in range(40):
        candidates.append(secrets.randbelow(60000 - 20000) + 20000)
    for port in candidates:
        if port == avoid:
            return port  # our own running instance holds it; the apply step restarts it anyway
        if can_bind_udp("0.0.0.0", port)["ok"]:
            return port
        if preferred and port == preferred:
            raise QuickSetupError(f"UDP port {preferred} is already in use on this host; choose another port")
    raise QuickSetupError("could not find a free UDP port")


def _prune_old(directory: str, keep: int) -> None:
    pairs = sorted({f[:-4] for f in os.listdir(directory) if f.startswith("quick-") and f.endswith((".crt", ".key"))})
    for stem in pairs[:-keep]:
        for ext in (".crt", ".key"):
            try:
                os.remove(os.path.join(directory, stem + ext))
            except OSError:
                pass


FAIR_SHARE = os.environ.get("HYSTERIA2_FAIR_SHARE", "100 mbps")


def clean_sni(value: str) -> str:
    sni = (value or "").strip().lower() or DEFAULT_SNI
    if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?", sni) or ":" in sni:
        raise QuickSetupError("SNI must be a hostname such as bts.com or www.google.com")
    return sni


def build(current: Hysteria2Settings, *, sni: str, port: Optional[int], public_host: str, obfs: bool = True,
          masquerade: bool = True, binary: str, running_port: Optional[int] = None) -> Hysteria2Settings:
    """Return new (enabled, self-signed, pinned) settings derived from ``current`` and generate the certificate."""
    sni = clean_sni(sni)
    host = (public_host or "").strip()
    if not host:
        raise QuickSetupError("could not detect the public IPv4 of this server; enter it manually")
    port = pick_port(port, avoid=running_port if port and port == running_port else None)
    data = current.model_dump(mode="json")
    data["hosts"], data["hosts_managed"] = [], False   # the first host is derived from the single-server fields below
    data["enabled"] = True
    data["auth_mode"] = "http"
    # Fair share: Hysteria sends at the rate each client declares and ignores how busy the shared uplink is. With many users
    # online that overruns the link (loss -> ping climbs, speed collapses). A per-client ceiling keeps the sum bounded.
    # Only a fresh setup gets it (never overrides what the operator already chose); change it in the Hysteria 2 settings.
    if not (data["bandwidth"].get("up") or data["bandwidth"].get("down")):
        data["bandwidth"].update({"up": FAIR_SHARE, "down": FAIR_SHARE})
    data["bandwidth"]["ignore_client_bandwidth"] = False
    data["network"].update({"udp_port": port, "client_port": None, "public_hostname": "", "public_domain": "",
                            "public_ip": host if is_ipv4(host) else "", "bind_address": ""})
    if not is_ipv4(host):
        data["network"]["public_hostname"] = host
    data["tls"].update({"mode": "self_signed", "sni": sni, "cert_hostname": sni, "cert_path": "", "key_path": "",
                        "pin_sha256": ""})
    data["obfs"] = ({"type": "salamander", "password": random_password()} if obfs else {"type": "none", "password": ""})
    if masquerade:
        data["masquerade"].update({"type": "proxy", "proxy_url": f"https://{sni}", "proxy_rewrite_host": True})
    Hysteria2Settings.model_validate(data)  # reject bad input BEFORE any certificate file is replaced
    hosts = [h for h in dict.fromkeys([sni, host]) if h]
    try:
        # a fresh file pair per run: if applying fails, the previous (still referenced) certificate is untouched
        gen = certs.generate_self_signed(binary, hosts, name=f"quick-{int(time.time())}")
        _prune_old(os.path.dirname(gen["cert_path"]), keep=5)
    except certs.CertError as exc:
        raise QuickSetupError(f"could not create the self-signed certificate: {exc}")
    data["tls"].update({"cert_path": gen["cert_path"], "key_path": gen["key_path"], "pin_sha256": gen["pin_sha256"]})
    return Hysteria2Settings.model_validate(data)


def summary(s: Hysteria2Settings) -> dict:
    return {"host": s.network.client_host(), "port": s.network.client_facing_port(), "sni": s.tls.sni,
            "pin_sha256": s.tls.pin_sha256, "obfs": s.obfs.type.value, "self_signed": True}


def describe(s: Hysteria2Settings) -> dict:
    """What a client needs to know, for the dashboard summary header (no secrets except the public pin)."""
    return {"host": s.network.client_host(), "port": s.network.client_facing_port(), "sni": s.tls.sni,
            "tls_mode": s.tls.mode.value, "obfs": s.obfs.type.value, "pin_sha256": certs.link_pin(s) or ""}
