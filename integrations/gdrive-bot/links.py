"""
Goşmaça kod (proxy link) ayrıştırıcı / doğrulayıcı.

Desteklenen şemalar: vless, vmess, trojan, ss, hysteria2 (hy2), hysteria, tuic, wireguard.
VLESS/VMess/Trojan için taşıma (tcp/ws/grpc/xhttp/httpupgrade/h2/kcp/...) ve güvenlik
(none/tls/reality) ayrıştırılır; böylece "vless · ws · tls", "vless · xhttp · reality",
"vless · tcp · none" gibi etiketler üretilir. Linkin kendisi ASLA değiştirilmez
(remark/sıra/parametreler olduğu gibi kalır).
"""
import base64
import json
import re
from urllib.parse import urlsplit, parse_qs, unquote

SCHEMES = ("vless", "vmess", "trojan", "ss", "hysteria2", "hysteria", "hy2", "tuic", "wireguard")
_SPLIT_RE = re.compile(r"(?=\b(?:%s)://)" % "|".join(SCHEMES), re.I)
_SCHEME_RE = re.compile(r"^([a-z0-9]+)://(.+)$", re.I | re.S)
MAX_LINK_LEN = 3500


def _b64decode(s: str) -> bytes:
    s = s.strip().replace("-", "+").replace("_", "/")
    s += "=" * (-len(s) % 4)
    return base64.b64decode(s)


def _bad(link: str, err: str) -> dict:
    return {"ok": False, "link": link, "error": err}


def _hostport(netloc: str):
    """'user@host:443' / 'user@[::1]:443' -> (userinfo, host, port_str)"""
    userinfo, _, hp = netloc.rpartition("@")
    if hp.startswith("["):
        end = hp.find("]")
        host = hp[1:end] if end > 0 else ""
        rest = hp[end + 1:] if end > 0 else ""
        port_s = rest[1:] if rest.startswith(":") else ""
    elif ":" in hp:
        host, _, port_s = hp.rpartition(":")
    else:
        host, port_s = hp, ""
    return userinfo, host, port_s


def _port(port_s: str, allow_ranges: bool = False):
    if allow_ranges:  # hysteria2: 443,5000-6000
        m = re.match(r"^\s*(\d+)", port_s or "")
        port_s = m.group(1) if m else ""
    if not port_s or not port_s.isdigit():
        return None
    p = int(port_s)
    return p if 1 <= p <= 65535 else None


def _finish(link, proto, network, security, remark, host, port, warn=None):
    key = (remark or "").strip().lower() or f"{proto}@{host}:{port}"
    if proto in ("vless", "vmess", "trojan"):
        label = f"{proto} · {network} · {security}"
    else:
        label = proto
    return {
        "ok": True, "link": link, "proto": proto, "network": network, "security": security,
        "remark": remark or "", "host": host, "port": port, "key": key, "label": label,
        "endpoint": f"{host}:{port}" if port else host, "warn": warn or [],
    }


def _norm_net(net: str) -> str:
    net = (net or "tcp").strip().lower() or "tcp"
    return {"splithttp": "xhttp", "h2": "http", "raw": "tcp"}.get(net, net)


def _parse_urlstyle(link: str, scheme: str, default_security: str):
    sp = urlsplit(link)
    userinfo, host, port_s = _hostport(sp.netloc)
    if not userinfo:
        return _bad(link, "UUID/parol ýok" if scheme != "trojan" else "parol ýok")
    if not host:
        return _bad(link, "host ýok")
    port = _port(port_s)
    if port is None:
        return _bad(link, "port nädogry")
    q = {k: v[0] for k, v in parse_qs(sp.query, keep_blank_values=True).items() if v}
    network = _norm_net(q.get("type") or q.get("net"))
    security = (q.get("security") or default_security or "none").strip().lower() or "none"
    warn = []
    if security == "reality" and not q.get("pbk"):
        warn.append("reality: pbk (public key) ýok")
    return _finish(link, scheme, network, security, unquote(sp.fragment), host, port, warn)


def _parse_vmess(link: str, rest: str):
    before_q = rest.split("?", 1)[0]
    if "@" in before_q:  # vmess://uuid@host:port?... (AEAD URI görnüşi)
        return _parse_urlstyle(link, "vmess", "none")
    payload, _, frag = rest.partition("#")
    try:
        obj = json.loads(_b64decode(payload).decode("utf-8"))
        if not isinstance(obj, dict):
            raise ValueError
    except Exception:
        return _bad(link, "vmess base64/JSON nädogry")
    host, port_raw, uid = str(obj.get("add", "")).strip(), obj.get("port"), str(obj.get("id", "")).strip()
    if not host:
        return _bad(link, "host (add) ýok")
    port = _port(str(port_raw).strip())
    if port is None:
        return _bad(link, "port nädogry")
    if not uid:
        return _bad(link, "UUID (id) ýok")
    tls = str(obj.get("tls", "")).strip().lower()
    security = tls if tls in ("tls", "reality") else "none"
    remark = str(obj.get("ps") or "") or unquote(frag)
    return _finish(link, "vmess", _norm_net(str(obj.get("net", "tcp"))), security, remark, host, port)


def _parse_ss(link: str, rest: str):
    body, _, frag = rest.partition("#")
    body = body.split("?", 1)[0].split("/", 1)[0] if "@" in body else body
    if "@" in body:
        _, host, port_s = _hostport(body)
        port = _port(port_s)
        if not host or port is None:
            return _bad(link, "host/port nädogry")
        return _finish(link, "ss", "tcp", "none", unquote(frag), host, port)
    try:  # ss://BASE64(method:pass@host:port)
        dec = _b64decode(body).decode("utf-8")
        if "@" not in dec or ":" not in dec:
            raise ValueError
        _, host, port_s = _hostport(dec)
        port = _port(port_s)
        if not host or port is None:
            raise ValueError
    except Exception:
        return _bad(link, "ss formaty nädogry")
    return _finish(link, "ss", "tcp", "none", unquote(frag), host, port)


def _parse_generic(link: str, scheme: str):
    sp = urlsplit(link)
    _, host, port_s = _hostport(sp.netloc)
    if not host:
        return _bad(link, "host ýok")
    port = _port(port_s, allow_ranges=True)
    if port_s and port is None:
        return _bad(link, "port nädogry")
    proto = "hysteria2" if scheme == "hy2" else scheme
    return _finish(link, proto, "udp", "tls" if proto != "wireguard" else "none",
                   unquote(sp.fragment), host, port)


def parse_link(raw: str) -> dict:
    """Tek bir link için {'ok': bool, ...}. ok=False ise 'error' alanı sebebi söyler."""
    link = (raw or "").strip()
    if not link:
        return _bad(link, "boş")
    if len(link) > MAX_LINK_LEN:
        return _bad(link[:60] + "…", "juda uzyn")
    if "\n" in link or "\r" in link:
        return _bad(link[:60] + "…", "birnäçe setir")
    m = _SCHEME_RE.match(link)
    if not m:
        return _bad(link[:80], "protokol tapylmady")
    scheme, rest = m.group(1).lower(), m.group(2)
    if scheme not in SCHEMES:
        return _bad(link[:80], f"goldanmaýan protokol: {scheme}")
    if scheme == "vmess":
        return _parse_vmess(link, rest)
    if scheme == "vless":
        return _parse_urlstyle(link, "vless", "none")
    if scheme == "trojan":
        return _parse_urlstyle(link, "trojan", "tls")
    if scheme == "ss":
        return _parse_ss(link, rest)
    return _parse_generic(link, scheme)


def split_links(text: str) -> list:
    """Metni linklere böler. Satır başına bir link ya da aynı satırda birden çok link olabilir
    (remark içindeki boşluklar korunur). Tamamı base64 olan bir abonelik içeriği de kabul edilir."""
    text = (text or "").replace("\r", "\n").strip()
    if text and "://" not in text and len(text) > 20 and re.fullmatch(r"[A-Za-z0-9+/=_\-\s]+", text):
        try:
            dec = _b64decode("".join(text.split())).decode("utf-8")
            if "://" in dec:
                text = dec.replace("\r", "\n")
        except Exception:
            pass
    out = []
    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue
        out.extend(p.strip() for p in _SPLIT_RE.split(line) if p.strip())
    return out


def parse_many(text: str) -> dict:
    """{'ok': [parsed...], 'bad': [(raw, hata)...], 'dups': n} — aynı metindeki tekrarlar atılır."""
    ok, bad, seen, dups = [], [], set(), 0
    for raw in split_links(text):
        p = parse_link(raw)
        if not p["ok"]:
            bad.append((raw[:80], p["error"]))
        elif p["link"] in seen:
            dups += 1
        else:
            seen.add(p["link"])
            ok.append(p)
    return {"ok": ok, "bad": bad, "dups": dups}
