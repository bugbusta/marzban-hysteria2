"""Hysteria 2 hosts: from the host list the operator edits to what actually runs and what clients receive.

* ``groups``            hosts that share a server UDP port are one hysteria process ("instance").
* ``instance_settings`` a plain ``Hysteria2Settings`` describing one instance (and, optionally, how one particular host
                        looks to a client). The renderer, link builder, certificate and NAT helpers all keep working on
                        that single-server shape.
* ``ensure_self_signed`` every instance that needs a pinned self-signed certificate gets one (created once, so the pin in
                        existing links never changes just because an address was added).
"""
import os
import time
from typing import Dict, List, Optional, Tuple

from . import certs, store
from .schema import (
    HostTLS,
    Hysteria2Host,
    Hysteria2Settings,
    TLSMode,
    is_ipv4,
)


def active(s: Hysteria2Settings) -> List[Hysteria2Host]:
    return [h for h in s.hosts if not h.is_disabled and h.address]


def groups(s: Hysteria2Settings) -> Dict[int, List[Hysteria2Host]]:
    """Active hosts by server UDP port (insertion ordered by port for stable output)."""
    out: Dict[int, List[Hysteria2Host]] = {}
    for h in active(s):
        out.setdefault(h.listen_port, []).append(h)
    return dict(sorted(out.items()))


def effective_mode(h: Hysteria2Host) -> TLSMode:
    if h.tls_mode == HostTLS.acme or (h.tls_mode == HostTLS.auto and h.auto_acme):
        return TLSMode.acme
    if h.tls_mode == HostTLS.manual:
        return TLSMode.manual
    return TLSMode.self_signed


def group_addresses(group: List[Hysteria2Host]) -> List[str]:
    return list(dict.fromkeys(h.address for h in group))


def instance_settings(s: Hysteria2Settings, group: List[Hysteria2Host],
                      host: Optional[Hysteria2Host] = None) -> Hysteria2Settings:
    """Single-server settings for ``group``. Server-side values come from the first host (the group is validated to
    agree); address, client port, SNI and the insecure flag come from ``host`` (default: the first one)."""
    first = group[0]
    client = host or first
    mode = effective_mode(first)
    addresses = group_addresses(group)
    has_ip = any(is_ipv4(a) for a in addresses)

    data = s.model_dump(mode="json")
    data["hosts"], data["hosts_managed"], data["enabled"] = [], True, True

    client_is_ip = is_ipv4(client.address)
    data["network"].update({
        "udp_port": first.listen_port,
        "client_port": client.client_port if client.client_port != first.listen_port else None,
        "public_ip": client.address if client_is_ip else "",
        "public_domain": "",
        "public_hostname": "" if client_is_ip else client.address,
    })

    g_acme = data["tls"]["acme"]
    challenge = g_acme.get("challenge") or "http"
    if challenge == "dns" and (has_ip or not g_acme.get("dns_config")):
        challenge = "http"
    acme = {
        "domains": addresses if mode == TLSMode.acme else [],
        "email": first.acme_email or g_acme.get("email") or "",
        "ca": g_acme.get("ca") or "letsencrypt",
        "challenge": challenge,
        "http_alt_port": g_acme.get("http_alt_port"),
        "tls_alt_port": g_acme.get("tls_alt_port"),
        "dns_provider": g_acme.get("dns_provider") if challenge == "dns" else "",
        "dns_config": g_acme.get("dns_config") if challenge == "dns" else {},
        "listen_host": g_acme.get("listen_host") or "",
    }
    if mode == TLSMode.self_signed:
        guard = "disable"          # clients verify the pinned fingerprint, not names
    elif mode == TLSMode.acme and has_ip:
        guard = "disable"          # IP certificates are verified against the connect address
    else:
        guard = "dns-san"
    own_files = mode in (TLSMode.self_signed, TLSMode.manual)
    data["tls"] = {
        "mode": mode.value, "sni": client.sni, "cert_hostname": "", "sni_guard": guard,
        "cert_path": first.cert_path if own_files else "", "key_path": first.key_path if own_files else "",
        "pin_sha256": first.pin_sha256 if mode == TLSMode.self_signed else "",
        "allow_insecure": client.allow_insecure, "acme": acme,
    }
    data["obfs"] = first.obfs.model_dump(mode="json")
    data["masquerade"] = first.masquerade.model_dump(mode="json")
    data["bandwidth"] = first.bandwidth.model_dump(mode="json")
    return Hysteria2Settings.model_validate(data)


def plan(s: Hysteria2Settings) -> Dict[int, Tuple[List[Hysteria2Host], Hysteria2Settings]]:
    """What should be running: server UDP port -> (hosts, settings of that instance). Empty when the service is off."""
    if not s.enabled:
        return {}
    return {port: (grp, instance_settings(s, grp)) for port, grp in groups(s).items()}


def client_entries(s: Hysteria2Settings) -> List[Tuple[Hysteria2Host, Hysteria2Settings]]:
    """Every active host with the settings a client of that host needs (for links, Clash, sing-box)."""
    by_port = groups(s)
    out = []
    for h in active(s):                      # the order of the list is the order in subscriptions
        grp = by_port[h.listen_port]
        out.append((h, instance_settings(s, grp, h)))
    return out


def find(s: Hysteria2Settings, host_id: str) -> Optional[Hysteria2Host]:
    return next((h for h in s.hosts if h.id == host_id), None)


# ---- certificates -------------------------------------------------------------------------------------------------
def _usable(h: Hysteria2Host) -> bool:
    return bool(h.cert_path and h.key_path and os.path.isfile(h.cert_path) and os.path.isfile(h.key_path))


def ensure_self_signed(s: Hysteria2Settings, binary: str) -> bool:
    """Give every enabled group that serves a pinned self-signed certificate a usable file pair. Returns True when
    something in ``s`` changed (the caller saves). An existing certificate is reused so pins never change needlessly."""
    changed = False
    for _port, grp in groups(s).items():
        if effective_mode(grp[0]) != TLSMode.self_signed:
            continue
        source = next((h for h in grp if _usable(h)), None)
        if source is None:
            names = list(dict.fromkeys([n for h in grp for n in (h.sni, h.address) if n]))
            if not names:
                continue
            gen = certs.generate_self_signed(binary, names, name=f"inst-{grp[0].listen_port}-{int(time.time())}")
            cert_path, key_path, pin = gen["cert_path"], gen["key_path"], gen["pin_sha256"]
        else:
            cert_path, key_path, pin = source.cert_path, source.key_path, source.pin_sha256
            if not pin:
                try:
                    pin = certs.inspect_pair(cert_path, key_path).get("fingerprint_sha256", "")
                except Exception:
                    pin = ""
        for h in grp:
            if (h.cert_path, h.key_path, h.pin_sha256) != (cert_path, key_path, pin):
                h.cert_path, h.key_path, h.pin_sha256 = cert_path, key_path, pin
                changed = True
    return changed


def acme_dir(port: int) -> str:
    return os.path.join(store.data_dir(), "instances", str(port), "acme")


# ---- per-host provisioning state (shown on the host card) ---------------------------------------------------------
def host_states() -> Dict[str, dict]:
    return dict(store.load_state().get("hosts") or {})


def set_host_state(host_id: str, **fields) -> None:
    states = host_states()
    cur = dict(states.get(host_id) or {})
    cur.update(fields)
    states[host_id] = cur
    store.update_state(hosts=states)


def drop_host_states(keep_ids) -> None:
    keep = set(keep_ids)
    states = {k: v for k, v in host_states().items() if k in keep}
    store.update_state(hosts=states)
