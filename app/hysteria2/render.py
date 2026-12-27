"""Settings -> official Hysteria 2 server config (YAML dict). Pure functions, no I/O."""
from typing import Dict, Optional

from .schema import (
    AuthMode,
    Hysteria2Settings,
    MasqueradeType,
    ObfsType,
    ResolverType,
    TLSMode,
)


def listen_address(s: Hysteria2Settings) -> str:
    """IPv4 only: all interfaces unless a bind address is set."""
    n = s.network
    return f"{n.bind_address or '0.0.0.0'}:{n.udp_port}"


def _prune(d: dict) -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            v = _prune(v)
            if not v:
                continue
        elif v is None or v == "" or v == []:
            continue
        out[k] = v
    return out


def render_config(
    s: Hysteria2Settings,
    *,
    auth_url: str,
    stats_listen: str,
    stats_secret: str,
    acme_dir: str,
    userpass: Optional[Dict[str, str]] = None,
) -> dict:
    cfg: dict = {"listen": listen_address(s)}

    t = s.tls
    if t.mode == TLSMode.acme:
        a = t.acme
        acme = {
            "domains": a.domains,
            "email": a.email,
            "ca": a.ca.value,
            "type": a.challenge.value,
            "dir": acme_dir,
            "listenHost": a.listen_host,
        }
        if a.challenge.value == "http" and a.http_alt_port:
            acme["http"] = {"altPort": a.http_alt_port}
        if a.challenge.value == "tls" and a.tls_alt_port:
            acme["tls"] = {"altPort": a.tls_alt_port}
        if a.challenge.value == "dns":
            acme["dns"] = {"name": a.dns_provider, "config": a.dns_config}
        cfg["acme"] = acme
    else:
        cfg["tls"] = {"cert": t.cert_path, "key": t.key_path, "sniGuard": t.sni_guard.value}

    if s.auth_mode == AuthMode.http:
        cfg["auth"] = {"type": "http", "http": {"url": auth_url}}
    else:
        cfg["auth"] = {"type": "userpass", "userpass": userpass or {}}

    cfg["trafficStats"] = {"listen": stats_listen, "secret": stats_secret}

    o = s.obfs
    if o.type != ObfsType.none:
        cfg["obfs"] = {"type": o.type.value, o.type.value: {"password": o.password}}

    m = s.masquerade
    if m.type != MasqueradeType.none:
        mq: dict = {"type": m.type.value}
        if m.type == MasqueradeType.file:
            mq["file"] = {"dir": m.file_dir}
        elif m.type == MasqueradeType.proxy:
            mq["proxy"] = {"url": m.proxy_url, "rewriteHost": m.proxy_rewrite_host, "insecure": m.proxy_insecure}
        else:
            mq["string"] = {"content": m.string_content, "headers": m.string_headers,
                            "statusCode": m.string_status_code}
        mq["listenHTTP"] = m.listen_http
        mq["listenHTTPS"] = m.listen_https
        if m.force_https:
            mq["forceHTTPS"] = True
        cfg["masquerade"] = mq

    q = s.quic
    cfg["quic"] = {
        "initStreamReceiveWindow": q.init_stream_receive_window,
        "maxStreamReceiveWindow": q.max_stream_receive_window,
        "initConnReceiveWindow": q.init_conn_receive_window,
        "maxConnReceiveWindow": q.max_conn_receive_window,
        "maxIdleTimeout": q.max_idle_timeout,
        "maxIncomingStreams": q.max_incoming_streams,
        "disablePathMTUDiscovery": True if q.disable_path_mtu_discovery else None,
    }

    cfg["bandwidth"] = {"up": s.bandwidth.up, "down": s.bandwidth.down}
    if s.udp.speed_test:
        cfg["speedTest"] = True
    if s.udp.disable_udp:
        cfg["disableUDP"] = True
    cfg["udpIdleTimeout"] = s.udp.udp_idle_timeout

    r = s.resolver
    if r.type != ResolverType.system:
        res = {"addr": r.addr, "timeout": r.timeout}
        if r.type in (ResolverType.tls, ResolverType.https):
            res["sni"] = r.sni
            if r.insecure:
                res["insecure"] = True
        cfg["resolver"] = {"type": r.type.value, r.type.value: res}

    sn = s.sniff
    if sn.enable:
        cfg["sniff"] = {
            "enable": True,
            "timeout": sn.timeout,
            "rewriteDomain": True if sn.rewrite_domain else None,
            "tcpPorts": sn.tcp_ports,
            "udpPorts": sn.udp_ports,
        }

    return _prune(cfg)
