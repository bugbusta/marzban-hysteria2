"""Hysteria 2 server config (the official JSON/YAML shape) <-> Hysteria2Settings.

The dashboard has two views of ONE source of truth (the ``hysteria2_settings`` row):

* the settings screens edit ``Hysteria2Settings`` directly;
* the JSON editor edits the *native* server config (``listen``, ``tls``, ``acme``, ``auth``, ``obfs`` ...).

``masked_config()`` renders settings -> native JSON (secrets masked), ``parse_native()`` is its inverse and
validates strictly: unknown keys are errors (hysteria itself silently ignores typos), values go through the
same pydantic schema as the settings screens, and everything the panel owns (auth backend URL, traffic stats
listener/secret, ACME dir, user list) is protected from being overwritten.

Settings that have no native key (enabled, public hostname/IP, client port, TLS SNI, certificate hostname,
link remark template, log level) are carried over from the current settings.
"""
import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from pydantic import ValidationError

from .schema import Hysteria2Settings, is_ipv4

MASK = "********"

TOP_LEVEL = {
    "listen", "tls", "acme", "auth", "trafficStats", "obfs", "masquerade", "quic", "bandwidth",
    "ignoreClientBandwidth", "speedTest", "disableUDP", "udpIdleTimeout", "resolver", "sniff",
}
# Keys the panel owns; accepted in the JSON (they are shown) but never taken from it.
MANAGED_PATHS = ["trafficStats", "auth.http.url", "auth.userpass", "acme.dir"]
# Official hysteria options this panel does not manage yet - rejected instead of silently dropped.
UNSUPPORTED_TOP = {"outbounds", "acl", "tcpForwarding", "udpForwarding", "tlsClient"}


class NativeConfigError(Exception):
    def __init__(self, errors: List[Dict[str, str]]):
        super().__init__("; ".join(f"{e['path']}: {e['message']}" for e in errors))
        self.errors = errors


def revision_of(settings: Hysteria2Settings) -> str:
    raw = json.dumps(json.loads(settings.model_dump_json()), sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


# ------------------------------------------------------------------ settings -> native JSON
def mask_config(cfg: dict) -> dict:
    """In-place masking of everything secret in a rendered config. Returns cfg."""
    if "trafficStats" in cfg:
        cfg["trafficStats"]["secret"] = MASK
    auth = cfg.get("auth") or {}
    if auth.get("type") == "http":
        url = str(auth["http"].get("url", ""))
        base = url.rsplit("/auth/", 1)[0] if "/auth/" in url else "http://127.0.0.1"
        auth["http"]["url"] = f"{base}/auth/{MASK}"
    elif auth.get("type") == "userpass":
        auth["userpass"] = {k: MASK for k in auth.get("userpass", {})}
    for key in ("salamander", "gecko"):
        if isinstance((cfg.get("obfs") or {}).get(key), dict) and "password" in cfg["obfs"][key]:
            cfg["obfs"][key]["password"] = MASK
    dns = (cfg.get("acme") or {}).get("dns")
    if isinstance(dns, dict) and isinstance(dns.get("config"), dict):
        dns["config"] = {k: MASK for k in dns["config"]}
    return cfg


def unmask_obfs(cfg: dict, settings: Hysteria2Settings) -> dict:
    """Export helper: put the real obfuscation password back (never the panel-owned secrets)."""
    o = settings.obfs
    if o.type.value != "none" and isinstance((cfg.get("obfs") or {}).get(o.type.value), dict):
        cfg["obfs"][o.type.value]["password"] = o.password
    return cfg


# ------------------------------------------------------------------ native JSON -> settings
class _Collector:
    def __init__(self):
        self.errors: List[Dict[str, str]] = []
        self.warnings: List[str] = []

    def err(self, path: str, message: str):
        self.errors.append({"path": path, "message": message})


def _need_dict(c: _Collector, value: Any, path: str) -> Optional[dict]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        c.err(path, "must be an object")
        return None
    return value


def _keys(c: _Collector, obj: dict, allowed: set, path: str):
    for k in obj:
        if k not in allowed:
            c.err(f"{path}.{k}" if path else k, "unsupported key (not a Hysteria 2 server option managed by this panel)")


def _put(dst: dict, path: str, value: Any):
    keys = path.split(".")
    cur = dst
    for k in keys[:-1]:
        cur = cur.setdefault(k, {})
    cur[keys[-1]] = value


def parse_native(cfg: Any, current: Hysteria2Settings, *, strict: bool = True) -> Tuple[Hysteria2Settings, List[str]]:
    """Validate native config ``cfg`` and merge it into ``current``. Raises NativeConfigError.

    strict=False is used for configs that were generated or imported from elsewhere (backups, legacy files):
    options the panel does not manage are dropped with a warning instead of being an error.
    """
    c = _Collector()
    if not isinstance(cfg, dict):
        raise NativeConfigError([{"path": "", "message": "the configuration must be a JSON object"}])

    if strict:
        for k in cfg:
            if k in UNSUPPORTED_TOP:
                c.err(k, "official Hysteria 2 option, but not managed by this panel yet")
        _keys(c, {k: v for k, v in cfg.items() if k not in UNSUPPORTED_TOP}, TOP_LEVEL, "")
    else:
        for k in cfg:
            if k not in TOP_LEVEL:
                c.warnings.append(f"{k}: not managed by this panel, ignored")

    cur = json.loads(current.model_dump_json())
    out: Dict[str, Any] = json.loads(Hysteria2Settings().model_dump_json())
    # carried over: no native key exists for these
    out["enabled"] = cur["enabled"]
    out["remark_template"] = cur["remark_template"]
    out["log"] = cur["log"]
    for k in ("ip_mode", "client_port", "public_ip", "public_domain", "public_hostname"):
        out["network"][k] = cur["network"][k]
    for k in ("sni", "cert_hostname", "pin_sha256"):
        out["tls"][k] = cur["tls"][k]

    # ---- listen
    listen = cfg.get("listen")
    if listen is None:
        c.err("listen", "required, e.g. \":8443\" or \"0.0.0.0:8443\"")
    elif not isinstance(listen, str) or ":" not in listen:
        c.err("listen", "must be a string like \":8443\" or \"0.0.0.0:8443\"")
    else:
        host, _, port = listen.rpartition(":")
        host = host.strip("[]")
        if not port.isdigit() or not (1 <= int(port) <= 65535):
            c.err("listen", "invalid port")
        else:
            out["network"]["udp_port"] = int(port)
        if host in ("", "0.0.0.0"):
            out["network"]["bind_address"] = ""
        elif is_ipv4(host):
            out["network"]["bind_address"] = host
        else:
            c.err("listen", "IPv4 addresses only (IPv6 is disabled); use \":PORT\" or \"A.B.C.D:PORT\"")

    # ---- tls / acme
    tls, acme = cfg.get("tls"), cfg.get("acme")
    if tls and acme:
        c.err("acme", "'tls' and 'acme' are mutually exclusive")
    elif acme is not None:
        a = _need_dict(c, acme, "acme")
        if a is not None:
            _keys(c, a, {"domains", "email", "ca", "type", "dir", "listenHost", "http", "tls", "dns"}, "acme")
            out["tls"]["mode"] = "acme"
            t = out["tls"]["acme"]
            t["domains"] = a.get("domains") or []
            if "domains" in a and not isinstance(a["domains"], list):
                c.err("acme.domains", "must be a list of names")
                t["domains"] = []
            t["email"] = a.get("email", "")
            if a.get("ca"):
                t["ca"] = a["ca"]
            if a.get("type"):
                t["challenge"] = a["type"]
            t["listen_host"] = a.get("listenHost", "")
            http = _need_dict(c, a.get("http"), "acme.http") or {}
            tlsa = _need_dict(c, a.get("tls"), "acme.tls") or {}
            _keys(c, http, {"altPort"}, "acme.http")
            _keys(c, tlsa, {"altPort"}, "acme.tls")
            t["http_alt_port"] = http.get("altPort")
            t["tls_alt_port"] = tlsa.get("altPort")
            dns = _need_dict(c, a.get("dns"), "acme.dns") or {}
            _keys(c, dns, {"name", "config"}, "acme.dns")
            t["dns_provider"] = dns.get("name", "")
            old_dns = cur["tls"]["acme"].get("dns_config", {})
            new_dns = dns.get("config") or {}
            if not isinstance(new_dns, dict):
                c.err("acme.dns.config", "must be an object")
                new_dns = {}
            t["dns_config"] = {k: (old_dns.get(k, "") if v == MASK else str(v)) for k, v in new_dns.items()}
    elif tls is not None:
        tl = _need_dict(c, tls, "tls")
        if tl is not None:
            _keys(c, tl, {"cert", "key", "sniGuard"}, "tls")
            same_pair = (tl.get("cert") == cur["tls"]["cert_path"] and tl.get("key") == cur["tls"]["key_path"])
            out["tls"]["mode"] = "self_signed" if (cur["tls"]["mode"] == "self_signed" and same_pair) else "manual"
            out["tls"]["cert_path"] = tl.get("cert", "")
            out["tls"]["key_path"] = tl.get("key", "")
            if tl.get("sniGuard"):
                out["tls"]["sni_guard"] = tl["sniGuard"]
    else:
        c.err("tls", "either 'tls' (certificate files) or 'acme' (automatic certificates) is required")

    # ---- auth (accounts are owned by Marzban)
    auth = cfg.get("auth")
    if auth is None:
        c.err("auth", "required; use {\"type\": \"http\"} (Marzban validates every connection)")
    else:
        a = _need_dict(c, auth, "auth")
        if a is not None:
            typ = a.get("type")
            if typ == "http":
                out["auth_mode"] = "http"
                url = str(((a.get("http") or {}) if isinstance(a.get("http"), dict) else {}).get("url", ""))
                if url and "/auth/" in url and not url.endswith(MASK) and "127.0.0.1" not in url:
                    c.err("auth.http.url", "the authentication endpoint is managed by Marzban and cannot be changed here")
            elif typ == "userpass":
                out["auth_mode"] = "userpass"
            elif typ in ("password",) and not strict:
                c.warnings.append("auth.type=password is not supported; Marzban per-user authentication (http) is used instead")
                out["auth_mode"] = "http"
            else:
                c.err("auth.type", "must be \"http\" or \"userpass\" (accounts are managed by Marzban users)")

    # ---- obfs
    obfs = cfg.get("obfs")
    if obfs is not None:
        o = _need_dict(c, obfs, "obfs")
        if o is not None:
            _keys(c, o, {"type", "salamander", "gecko"}, "obfs")
            typ = o.get("type")
            if typ in ("salamander", "gecko"):
                sub = _need_dict(c, o.get(typ), f"obfs.{typ}") or {}
                _keys(c, sub, {"password"}, f"obfs.{typ}")
                pw = sub.get("password", "")
                if pw == MASK:
                    pw = cur["obfs"]["password"] if cur["obfs"]["type"] == typ else ""
                out["obfs"] = {"type": typ, "password": pw}
            elif typ not in (None, "", "none"):
                c.err("obfs.type", "must be \"salamander\" or \"gecko\"")

    # ---- masquerade
    mq = cfg.get("masquerade")
    if mq is not None:
        m = _need_dict(c, mq, "masquerade")
        if m is not None:
            _keys(c, m, {"type", "file", "proxy", "string", "listenHTTP", "listenHTTPS", "forceHTTPS"}, "masquerade")
            typ = m.get("type", "none")
            if typ not in ("none", "file", "proxy", "string"):
                c.err("masquerade.type", "must be file, proxy or string")
            r = out["masquerade"]
            r["type"] = typ
            r["listen_http"] = m.get("listenHTTP", "")
            r["listen_https"] = m.get("listenHTTPS", "")
            r["force_https"] = bool(m.get("forceHTTPS", False))
            if typ == "file":
                f = _need_dict(c, m.get("file"), "masquerade.file") or {}
                _keys(c, f, {"dir"}, "masquerade.file")
                r["file_dir"] = f.get("dir", "")
            elif typ == "proxy":
                p = _need_dict(c, m.get("proxy"), "masquerade.proxy") or {}
                _keys(c, p, {"url", "rewriteHost", "insecure"}, "masquerade.proxy")
                r["proxy_url"] = p.get("url", "")
                r["proxy_rewrite_host"] = bool(p.get("rewriteHost", False))
                r["proxy_insecure"] = bool(p.get("insecure", False))
            elif typ == "string":
                sd = _need_dict(c, m.get("string"), "masquerade.string") or {}
                _keys(c, sd, {"content", "headers", "statusCode"}, "masquerade.string")
                r["string_content"] = sd.get("content", "")
                r["string_headers"] = sd.get("headers") or {}
                r["string_status_code"] = sd.get("statusCode", 200)

    # ---- quic
    q = _need_dict(c, cfg.get("quic"), "quic")
    if q:
        _keys(c, q, {"initStreamReceiveWindow", "maxStreamReceiveWindow", "initConnReceiveWindow",
                     "maxConnReceiveWindow", "maxIdleTimeout", "maxIncomingStreams", "disablePathMTUDiscovery"}, "quic")
        qm = {"initStreamReceiveWindow": "init_stream_receive_window", "maxStreamReceiveWindow": "max_stream_receive_window",
              "initConnReceiveWindow": "init_conn_receive_window", "maxConnReceiveWindow": "max_conn_receive_window",
              "maxIdleTimeout": "max_idle_timeout", "maxIncomingStreams": "max_incoming_streams",
              "disablePathMTUDiscovery": "disable_path_mtu_discovery"}
        for k, v in q.items():
            if k in qm:
                out["quic"][qm[k]] = v

    # ---- bandwidth / udp
    bw = _need_dict(c, cfg.get("bandwidth"), "bandwidth")
    if bw:
        _keys(c, bw, {"up", "down"}, "bandwidth")
        out["bandwidth"]["up"] = str(bw.get("up", "") or "")
        out["bandwidth"]["down"] = str(bw.get("down", "") or "")
    out["bandwidth"]["ignore_client_bandwidth"] = bool(cfg.get("ignoreClientBandwidth", False))
    out["udp"]["speed_test"] = bool(cfg.get("speedTest", False))
    out["udp"]["disable_udp"] = bool(cfg.get("disableUDP", False))
    out["udp"]["udp_idle_timeout"] = cfg.get("udpIdleTimeout")

    # ---- resolver
    rs = cfg.get("resolver")
    if rs is not None:
        r_ = _need_dict(c, rs, "resolver")
        if r_ is not None:
            _keys(c, r_, {"type", "udp", "tcp", "tls", "https"}, "resolver")
            typ = r_.get("type", "system")
            if typ not in ("udp", "tcp", "tls", "https"):
                c.err("resolver.type", "must be udp, tcp, tls or https")
            else:
                sub = _need_dict(c, r_.get(typ), f"resolver.{typ}") or {}
                _keys(c, sub, {"addr", "timeout", "sni", "insecure"}, f"resolver.{typ}")
                out["resolver"] = {"type": typ, "addr": sub.get("addr", ""), "timeout": sub.get("timeout"),
                                   "sni": sub.get("sni", ""), "insecure": bool(sub.get("insecure", False))}

    # ---- sniff
    sn = _need_dict(c, cfg.get("sniff"), "sniff")
    if sn:
        _keys(c, sn, {"enable", "timeout", "rewriteDomain", "tcpPorts", "udpPorts"}, "sniff")
        out["sniff"] = {"enable": bool(sn.get("enable", False)), "timeout": sn.get("timeout"),
                        "rewrite_domain": bool(sn.get("rewriteDomain", False)),
                        "tcp_ports": str(sn.get("tcpPorts", "") or ""), "udp_ports": str(sn.get("udpPorts", "") or "")}

    if "trafficStats" in cfg and isinstance(cfg["trafficStats"], dict):
        ts = cfg["trafficStats"]
        if ts.get("listen") and not str(ts["listen"]).startswith("127.0.0.1:"):
            c.err("trafficStats.listen", "the Traffic Stats API must stay on loopback (127.0.0.1) and is managed by Marzban")
        c.warnings.append("trafficStats is managed by Marzban (loopback listener + random secret); your values are not used")

    if c.errors:
        raise NativeConfigError(c.errors)
    try:
        return Hysteria2Settings.model_validate(out), c.warnings
    except ValidationError as exc:
        raise NativeConfigError([
            {"path": _native_path(".".join(str(p) for p in e["loc"])), "message": e["msg"].removeprefix("Value error, ")}
            for e in exc.errors(include_url=False, include_context=False)
        ])


_PATH_MAP = [
    ("network.udp_port", "listen"), ("network.bind_address", "listen"),
    ("tls.cert_path", "tls.cert"), ("tls.key_path", "tls.key"), ("tls.sni_guard", "tls.sniGuard"),
    ("tls.acme.domains", "acme.domains"), ("tls.acme.email", "acme.email"), ("tls.acme.ca", "acme.ca"),
    ("tls.acme.challenge", "acme.type"), ("tls.acme.dns_provider", "acme.dns.name"), ("tls.acme.dns_config", "acme.dns.config"),
    ("tls.acme.http_alt_port", "acme.http.altPort"), ("tls.acme.tls_alt_port", "acme.tls.altPort"),
    ("obfs", "obfs"), ("masquerade.file_dir", "masquerade.file.dir"), ("masquerade.proxy_url", "masquerade.proxy.url"),
    ("masquerade.string_content", "masquerade.string.content"), ("masquerade.string_status_code", "masquerade.string.statusCode"),
    ("quic.max_idle_timeout", "quic.maxIdleTimeout"), ("quic.max_incoming_streams", "quic.maxIncomingStreams"),
    ("bandwidth.ignore_client_bandwidth", "ignoreClientBandwidth"), ("bandwidth.up", "bandwidth.up"),
    ("bandwidth.down", "bandwidth.down"), ("udp.udp_idle_timeout", "udpIdleTimeout"),
    ("resolver.addr", "resolver.<type>.addr"), ("resolver.timeout", "resolver.<type>.timeout"),
    ("sniff.timeout", "sniff.timeout"), ("sniff.tcp_ports", "sniff.tcpPorts"), ("sniff.udp_ports", "sniff.udpPorts"),
]


def _native_path(settings_path: str) -> str:
    for prefix, native in _PATH_MAP:
        if settings_path == prefix or settings_path.startswith(prefix + "."):
            return native
    return settings_path


# ------------------------------------------------------------------ diff
def flatten(obj: Any, prefix: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flatten(v, f"{prefix}.{k}" if prefix else k))
        if not obj and prefix:
            out[prefix] = {}
    else:
        out[prefix] = obj
    return out


def diff(before: dict, after: dict) -> List[Dict[str, Any]]:
    a, b = flatten(before), flatten(after)
    rows = []
    for key in sorted(set(a) | set(b)):
        if a.get(key, "<unset>") != b.get(key, "<unset>"):
            rows.append({"path": key, "before": a.get(key, None), "after": b.get(key, None),
                         "change": "added" if key not in a else "removed" if key not in b else "changed"})
    return rows
