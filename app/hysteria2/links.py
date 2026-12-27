"""Client-facing artefacts: hysteria2:// share links, Clash.Meta nodes, sing-box outbounds.

URI format verified against https://v2.hysteria.network/docs/developers/URI-Scheme :
``hysteria2://[auth@]host[:port]/?obfs=&obfs-password=&sni=&insecure=&pinSHA256=#name``.
Only these documented keys are emitted. The Hysteria URI has no field for expiry, so that
information is carried in the remark (rendered from Marzban's standard format variables).
"""
import re
from typing import Dict, Optional
from urllib.parse import quote, urlencode

from .schema import AuthMode, Hysteria2Settings, ObfsType, TLSMode, is_ip


def _host_for_uri(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def format_pin(pin: str) -> str:
    """Upper-case colon separated SHA-256 (``B2:E8:...``): the notation clients themselves export."""
    raw = re.sub(r"[^0-9A-Fa-f]", "", pin or "").upper()
    return ":".join(raw[i:i + 2] for i in range(0, len(raw), 2)) if len(raw) == 64 else pin


def effective_sni(s: Hysteria2Settings) -> str:
    """SNI sent by clients: explicit TLS SNI > certificate hostname > the connect host if it's a name."""
    if s.tls.sni:
        return s.tls.sni
    if s.tls.cert_hostname:
        return s.tls.cert_hostname
    host = s.network.client_host()
    return "" if is_ip(host) else host


def link_params(s: Hysteria2Settings) -> Dict[str, str]:
    params: Dict[str, str] = {}
    sni = effective_sni(s)
    if sni:
        params["sni"] = sni
    if s.obfs.type != ObfsType.none:
        params["obfs"] = s.obfs.type.value
        params["obfs-password"] = s.obfs.password
    pin = _trust_pin(s)
    if s.tls.mode == TLSMode.self_signed or pin or s.tls.allow_insecure:
        # Explicit, pinned trust: the client verifies the fingerprint instead of a CA chain (self-signed certificates and
        # manual certificates that no public CA vouches for). allow_insecure is the operator's own explicit choice.
        params["insecure"] = "1"
        if pin:
            params["pinSHA256"] = format_pin(pin)
    return params


def _trust_pin(s: Hysteria2Settings) -> Optional[str]:
    from . import certs
    try:
        return certs.link_pin(s)
    except Exception:
        return s.tls.pin_sha256 if s.tls.mode == TLSMode.self_signed and s.tls.pin_sha256 else None


def client_auth(secret: str, s: Hysteria2Settings) -> str:
    """What the client must send. In static user list mode hysteria itself checks "name:password", the name being u<id>."""
    if s.auth_mode == AuthMode.userpass:
        from .users import cache
        acc = cache.by_secret(secret)
        if acc is not None:
            return f"{acc.identity}:{secret}"
    return secret


def _inline_certificate(s: Hysteria2Settings) -> Optional[list]:
    """PEM lines of the pinned certificate for sing-box, if a client that trusts exactly this certificate would accept it
    (name matches). Understood by every sing-box version, unlike the public key pin, which older ones refuse to parse."""
    import ipaddress
    from cryptography import x509
    sni = effective_sni(s) or s.network.client_host()
    try:
        with open(s.tls.cert_path, "rb") as f:
            pem = f.read()
        leaf = x509.load_pem_x509_certificates(pem)[0]
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        ok = ipaddress.ip_address(sni) in san.get_values_for_type(x509.IPAddress) if is_ip(sni) else \
            sni.lower() in [n.lower() for n in san.get_values_for_type(x509.DNSName)]
        if not ok:
            return None
        text = pem.decode()
        end = "-----END CERTIFICATE-----"
        return (text[text.index("-----BEGIN CERTIFICATE-----"):text.index(end)] + end).splitlines()
    except Exception:
        return None


def build_link(secret: str, s: Hysteria2Settings, remark: str) -> str:
    host = s.network.client_host()
    if not host:
        raise ValueError("no public host configured for Hysteria 2")
    query = urlencode(link_params(s), quote_via=quote)
    auth = ":".join(quote(part, safe="") for part in client_auth(secret, s).split(":", 1))
    return (f"hysteria2://{auth}@{_host_for_uri(host)}:{s.network.client_facing_port()}/"
            f"{'?' + query if query else ''}#{quote(remark, safe='')}")


def clash_meta_node(secret: str, s: Hysteria2Settings, remark: str) -> Optional[dict]:
    if s.obfs.type == ObfsType.gecko:
        return None  # Mihomo documents only salamander; don't emit a node it cannot use
    node = {
        "name": remark, "type": "hysteria2", "server": s.network.client_host(),
        "port": s.network.client_facing_port(), "password": client_auth(secret, s),
    }
    sni = effective_sni(s)
    if sni:
        node["sni"] = sni
    if s.obfs.type == ObfsType.salamander:
        node["obfs"] = "salamander"
        node["obfs-password"] = s.obfs.password
    pin = _trust_pin(s)
    if s.tls.mode == TLSMode.self_signed or pin or s.tls.allow_insecure:
        node["skip-cert-verify"] = True
        if pin:
            node["fingerprint"] = pin
    return node


def singbox_outbound(secret: str, s: Hysteria2Settings, remark: str) -> Optional[dict]:
    if s.obfs.type == ObfsType.gecko:
        return None
    out = {
        "type": "hysteria2", "tag": remark, "server": s.network.client_host(),
        "server_port": s.network.client_facing_port(), "password": client_auth(secret, s),
        "tls": {"enabled": True},
    }
    sni = effective_sni(s)
    if sni:
        out["tls"]["server_name"] = sni
    if s.obfs.type == ObfsType.salamander:
        out["obfs"] = {"type": "salamander", "password": s.obfs.password}
    pin = _trust_pin(s)
    if s.tls.mode == TLSMode.self_signed or pin or s.tls.allow_insecure:
        pem = _inline_certificate(s) if pin else None
        if pem:
            out["tls"]["certificate"] = pem      # trust exactly this certificate
        else:
            out["tls"]["insecure"] = True
    return out
