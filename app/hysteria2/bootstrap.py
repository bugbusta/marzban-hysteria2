"""Installer helper: detect certificates/domains in a restored Marzban data directory and
pre-fill Hysteria 2 settings.

    python -m app.hysteria2.bootstrap scan  [--data-dir /var/lib/marzban]
    python -m app.hysteria2.bootstrap apply --port 8443 [--domain example.com] [--force]

* ``scan`` prints JSON (candidate certificate/domain pairs, best first). It never changes anything.
* ``apply`` migrates the database (alembic), stores Hysteria 2 settings (TLS "manual" pointing at the
  restored certificate) and validates them with the real hysteria binary. When validation fails the
  settings are stored *disabled* with the reason, so the installer never leaves a broken service.
  Existing Hysteria 2 settings are kept unless --force is given.

Exit codes: 0 ok, 2 nothing usable found / validation failed (settings stored disabled), 3 port busy.
"""
import argparse
import json
import os
import socket
import subprocess
import sys
from typing import Dict, List, Optional, Set

from cryptography import x509

from app.hysteria2 import certs as certmod



def _read_text(path: str) -> Optional[bytes]:
    try:
        if os.path.getsize(path) > 256 * 1024:
            return None
        with open(path, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def _walk_files(root: str) -> List[str]:
    out: List[str] = []
    for base, _dirs, files in os.walk(root):
        for name in files:
            out.append(os.path.join(base, name))
    return sorted(out)


def _json_file(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _xray_cert_refs(xray_config: dict) -> Dict[str, Set[str]]:
    """cert/key file -> set of inbound tags that use it."""
    refs: Dict[str, Set[str]] = {}
    for inbound in xray_config.get("inbounds", []) or []:
        tag = inbound.get("tag", "?")
        ss = inbound.get("streamSettings") or {}
        for key in ("tlsSettings", "xtlsSettings"):
            for c in (ss.get(key) or {}).get("certificates", []) or []:
                for f in ("certificateFile", "keyFile"):
                    if c.get(f):
                        refs.setdefault(c[f], set()).add(tag)
    return refs


def _host_names() -> Set[str]:
    """Addresses/SNIs/hosts configured in the Marzban host settings of the (restored) database."""
    names: Set[str] = set()
    try:
        from sqlalchemy import text

        from app.db import GetDB
        with GetDB() as db:
            for row in db.execute(text("SELECT address, sni, host FROM hosts")):
                for value in row:
                    for part in str(value or "").split(","):
                        part = part.strip().lower()
                        if part and "{" not in part:
                            names.add(part)
    except Exception:
        pass
    return names


def _match(pattern: str, name: str) -> bool:
    return certmod._dns_match(pattern.lower(), name.lower())


def scan(data_dir: str) -> List[dict]:
    xray_path = os.path.join(data_dir, "xray_config.json")
    if not os.path.isfile(xray_path):
        xray_path = os.environ.get("XRAY_JSON") or xray_path
    xray_refs = _xray_cert_refs(_json_file(xray_path))
    dashboard = {p for p in (os.environ.get("UVICORN_SSL_CERTFILE"), os.environ.get("UVICORN_SSL_KEYFILE")) if p}
    hosts = _host_names()

    # candidate files: everything below <data>/certs plus anything referenced elsewhere
    files = set(_walk_files(os.path.join(data_dir, "certs")))
    files |= {p for p in list(xray_refs) + list(dashboard) if os.path.isfile(p)}

    cert_files: Dict[str, List[x509.Certificate]] = {}
    key_files: List[str] = []
    for path in sorted(files):
        data = _read_text(path)
        if not data:
            continue
        if b"BEGIN CERTIFICATE" in data:
            try:
                chain = x509.load_pem_x509_certificates(data)
            except ValueError:
                continue
            if chain:
                cert_files[path] = chain
        if b"PRIVATE KEY" in data:
            key_files.append(path)

    # key lookup by public key
    key_by_pub: Dict[bytes, str] = {}
    for kp in key_files:
        try:
            key = certmod._load_key(_read_text(kp) or b"")
            key_by_pub.setdefault(certmod._public_key_der(key.public_key()), kp)
        except Exception:
            continue

    options: List[dict] = []
    seen = set()
    for cpath, chain in cert_files.items():
        leaf = chain[0]
        key_path = key_by_pub.get(certmod._public_key_der(leaf.public_key()))
        if not key_path:
            continue
        report = certmod.inspect_pair(cpath, key_path)
        if report["errors"]:
            continue
        sans = report.get("san_dns") or []
        used_by = sorted(xray_refs.get(cpath, set()) | xray_refs.get(key_path, set()))
        is_dashboard = cpath in dashboard or key_path in dashboard
        for san in sans:
            matched_hosts = sorted(h for h in hosts if _match(san, h))
            if san.startswith("*."):
                domain = matched_hosts[0] if matched_hosts else ""
            else:
                domain = san
            if not domain or (domain, cpath) in seen:
                continue
            seen.add((domain, cpath))
            score = 0
            score += 10 if domain in hosts else (5 if matched_hosts else 0)
            score += 5 if used_by else 0
            score += 4 if is_dashboard else 0
            score += 3 if report["days_left"] > 14 else 0
            score += 6 if report["trust"]["publicly_trusted"] else 0
            score -= 8 if report["self_signed"] else 0
            options.append({
                "domain": domain, "cert_path": cpath, "key_path": key_path, "score": score,
                "days_left": report["days_left"], "issuer": report["issuer"],
                "self_signed": report["self_signed"],
                "publicly_trusted": report["trust"]["publicly_trusted"],
                "used_by": used_by + (["dashboard"] if is_dashboard else []),
                "in_marzban_hosts": domain in hosts or bool(matched_hosts),
            })
    options.sort(key=lambda o: (-o["score"], o["domain"]))
    return options


# ------------------------------------------------------------------ legacy standalone Hysteria 2 import
LEGACY_NAMES = ("hysteria2_config.yaml", "hysteria2_config.yml", "hysteria2_config.json")


def find_legacy(data_dir: str) -> Optional[str]:
    for name in LEGACY_NAMES:
        path = os.path.join(data_dir, name)
        if os.path.isfile(path):
            return path
    return None


def load_legacy(data_dir: str) -> Optional[dict]:
    path = find_legacy(data_dir)
    if not path:
        return None
    try:
        import yaml
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def legacy_summary(data_dir: str) -> dict:
    """What an existing standalone Hysteria 2 config contains (no secrets)."""
    cfg = load_legacy(data_dir)
    if cfg is None:
        return {"found": False}
    listen = str(cfg.get("listen", ""))
    port = listen.rpartition(":")[2]
    auth = cfg.get("auth") if isinstance(cfg.get("auth"), dict) else {}
    users = list((auth.get("userpass") or {}).keys()) if auth.get("type") == "userpass" else []
    return {
        "found": True, "file": os.path.basename(find_legacy(data_dir) or ""),
        "port": int(port) if port.isdigit() else None, "auth_type": auth.get("type"),
        "users": users, "tls": "acme" if cfg.get("acme") else ("files" if cfg.get("tls") else "none"),
        "obfs": (cfg.get("obfs") or {}).get("type") if isinstance(cfg.get("obfs"), dict) else None,
        "masquerade": (cfg.get("masquerade") or {}).get("type") if isinstance(cfg.get("masquerade"), dict) else None,
    }


def _map_cert_path(path: str, data_dir: str) -> str:
    """A path from the old server -> the same file restored below the data directory (matched by file name)."""
    if path and os.path.isfile(path):
        return path
    base = os.path.basename(path or "")
    if base:
        for f in _walk_files(data_dir):
            if os.path.basename(f) == base:
                return f
    return path


def legacy_to_native(cfg: dict, data_dir: str, fallback_cert: Optional[dict]) -> dict:
    """Prepare an old standalone config for parse_native(strict=False)."""
    n = {k: v for k, v in cfg.items() if k not in ("auth", "trafficStats", "outbounds", "acl", "tcpForwarding", "udpForwarding")}
    n["auth"] = {"type": "http"}  # accounts are Marzban users from now on
    if isinstance(n.get("quic"), dict):      # a client-side option; the server ignores it, but it must not stop the import
        n["quic"] = {k: v for k, v in n["quic"].items() if k != "keepAlivePeriod"}
    listen = str(n.get("listen", ":8443"))
    host, _, port = listen.rpartition(":")
    if host.strip("[]") not in ("", "0.0.0.0") and not _is_v4(host.strip("[]")):
        n["listen"] = f":{port}"  # IPv6 is disabled by design
    if isinstance(n.get("tls"), dict):
        tl = dict(n["tls"])
        for k in ("cert", "key"):
            if tl.get(k):
                tl[k] = _map_cert_path(tl[k], data_dir)
        tl.pop("clientCA", None)
        if not (os.path.isfile(tl.get("cert", "")) and os.path.isfile(tl.get("key", ""))) and fallback_cert:
            tl["cert"], tl["key"] = fallback_cert["cert_path"], fallback_cert["key_path"]
        n["tls"] = tl
    elif not n.get("acme") and fallback_cert:
        n["tls"] = {"cert": fallback_cert["cert_path"], "key": fallback_cert["key_path"]}
    return n


def _is_v4(v: str) -> bool:
    import ipaddress
    try:
        return ipaddress.ip_address(v).version == 4
    except ValueError:
        return False


def import_legacy_users(cfg: dict) -> dict:
    """Give Marzban users that exist in the old userpass list their old password, so their existing client
    configs (which authenticate as "name:password") keep working. Reports names only, never passwords."""
    from sqlalchemy import func

    from app.db import GetDB
    from app.db.models import Proxy, User
    from app.hysteria2.users import secret_in_use
    from app.models.proxy import Hysteria2Settings as UserH2
    from app.models.proxy import ProxyTypes

    auth = cfg.get("auth") if isinstance(cfg.get("auth"), dict) else {}
    report = {"auth_type": auth.get("type"), "imported": [], "already_had": [], "not_in_marzban": [], "invalid_password": [],
              "note": ""}
    if auth.get("type") == "password":
        report["note"] = ("The old config used ONE shared password; it cannot be mapped to per-user accounts. "
                          "Give each user their new Hysteria 2 link (dashboard -> user -> Hysteria 2).")
        return report
    if auth.get("type") == "http":
        report["note"] = "The old config authenticated against an external HTTP service; nothing to import."
        return report
    if auth.get("type") != "userpass":
        return report
    with GetDB() as db:
        for name, password in (auth.get("userpass") or {}).items():
            user = db.query(User).filter(func.lower(User.username) == str(name).lower()).first()
            if not user:
                report["not_in_marzban"].append(name)
                continue
            if db.query(Proxy).filter(Proxy.user_id == user.id, Proxy.type == ProxyTypes.Hysteria2).first():
                report["already_had"].append(user.username)
                continue
            try:
                pw = UserH2(password=str(password)).password
            except Exception:
                report["invalid_password"].append(user.username)
                continue
            if secret_in_use(db, pw):
                report["invalid_password"].append(user.username)
                continue
            db.add(Proxy(user_id=user.id, type=ProxyTypes.Hysteria2, settings={"password": pw}))
            report["imported"].append(user.username)
        db.commit()
    return report


_OUT: Optional[str] = None


def emit(obj) -> None:
    """Print the result and, when --out is set, also write it to a file the installer reads."""
    text = json.dumps(obj, indent=2)
    print(text)
    if _OUT:
        with open(_OUT, "w", encoding="utf-8") as fh:
            fh.write(text + "\n")


def _udp_port_busy(port: int) -> bool:
    for family, addr in ((socket.AF_INET, "0.0.0.0"),):
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as s:
                s.bind((addr, port))
        except OSError as exc:
            if exc.errno in (98, 48, 10048):  # EADDRINUSE
                return True
    return False


def _run_migrations() -> None:
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    subprocess.run(["alembic", "upgrade", "head"], cwd=root, check=True)


def apply(args) -> int:
    args.port_explicit = bool(args.port)
    if not args.port:
        legacy_port = (legacy_summary(args.data_dir).get("port") if not args.no_legacy else None)
        args.port = legacy_port or 8443
    _run_migrations()
    from app.hysteria2 import store
    from app.hysteria2.schema import Hysteria2Settings
    from app.hysteria2.service import ConfigRejected, service

    existing = store.load_settings()
    if existing.model_dump() != Hysteria2Settings().model_dump() and not args.force:
        emit({"status": "kept", "message": "Hysteria 2 settings already exist in the database; left unchanged"})
        return 0

    if _udp_port_busy(args.port):
        emit({"status": "port_busy", "message": f"UDP port {args.port} is already in use on this host"})
        return 3

    options = scan(args.data_dir)
    if args.domain:
        options = [o for o in options if o["domain"].lower() == args.domain.lower()]
    chosen = options[0] if options else None
    if args.cert and args.key:
        rep = certmod.inspect_pair(args.cert, args.key, args.domain or None)
        if rep["errors"]:
            emit({"status": "bad_certificate", "errors": rep["errors"]})
            return 2
        chosen = {"domain": args.domain or (rep.get("san_dns") or [""])[0], "cert_path": args.cert, "key_path": args.key,
                  "self_signed": rep["self_signed"]}

    if (not chosen or not chosen["domain"]) and not args.no_legacy:
        lg = load_legacy(args.data_dir) or {}
        doms = (lg.get("acme") or {}).get("domains") if isinstance(lg.get("acme"), dict) else None
        if doms:  # the old server used automatic certificates: keep that, no certificate files needed
            chosen = {"domain": str(doms[0]), "cert_path": "", "key_path": "", "self_signed": False, "acme_only": True}
    if not chosen or not chosen["domain"]:
        settings = Hysteria2Settings.model_validate({"enabled": False, "network": {"udp_port": args.port}})
        store.save_settings(settings)
        emit({"status": "no_certificate", "message":
                          "No usable certificate/domain found; Hysteria 2 left disabled. Configure it in the dashboard."})
        return 2

    domain = chosen["domain"]
    tls_base = ({"mode": "acme", "sni": domain, "cert_hostname": domain, "acme": {"domains": [domain]}}
                if chosen.get("acme_only") else
                {"mode": "manual", "sni": domain, "cert_hostname": domain,
                 "cert_path": chosen["cert_path"], "key_path": chosen["key_path"]})
    settings = Hysteria2Settings.model_validate({
        "enabled": True, "network": {"udp_port": args.port, "public_domain": domain}, "tls": tls_base})
    legacy = None if args.no_legacy else load_legacy(args.data_dir)
    legacy_info: dict = {}
    if legacy:
        from app.hysteria2 import native
        try:
            settings, warns = native.parse_native(
                legacy_to_native(legacy, args.data_dir, None if chosen.get("acme_only") else chosen), settings, strict=False)
            settings.enabled = True
            if args.port_explicit:
                settings.network.udp_port = args.port
            dropped = [f"{k}: not managed by this panel, not imported"
                       for k in ("outbounds", "acl", "tcpForwarding", "udpForwarding") if k in legacy]
            legacy_info = {"imported_settings": True, "warnings": dropped + warns}
        except native.NativeConfigError as exc:
            legacy_info = {"imported_settings": False, "errors": exc.errors}
            legacy = None
    if getattr(args, "obfs", False) and settings.obfs.type.value == "none":
        from app.hysteria2 import quick as quickmod
        settings.obfs.type = type(settings.obfs.type)("salamander")
        settings.obfs.password = quickmod.random_password()
    settings = _rehost(settings)
    try:
        service.validate(settings)
    except ConfigRejected as exc:
        settings.enabled = False
        store.save_settings(settings)
        emit({"status": "rejected", "message": str(exc), "domain": domain})
        return 2
    store.save_settings(settings)
    users = import_legacy_users(legacy) if legacy else {}
    emit({"status": "configured", "domain": domain, "port": settings.network.udp_port,
          "cert_path": settings.tls.cert_path, "key_path": settings.tls.key_path,
          "self_signed": bool(chosen.get("self_signed")), "legacy": legacy_info, "users": users})
    return 0


def _rehost(settings):
    """The single-server fields were edited after validation: derive the first host from them again."""
    from app.hysteria2.schema import Hysteria2Settings
    data = settings.model_dump(mode="json")
    data["hosts"], data["hosts_managed"] = [], False
    return Hysteria2Settings.model_validate(data)


def quick(args) -> int:
    """Blitz-style: SNI (+ port) only. Self-signed pinned certificate, Salamander obfuscation, camouflage proxy."""
    _run_migrations()
    from app.hysteria2 import quick as quickmod
    from app.hysteria2 import store
    from app.hysteria2.schema import Hysteria2Settings
    from app.hysteria2.service import ConfigRejected, service

    existing = store.load_settings()
    if existing.model_dump() != Hysteria2Settings().model_dump() and not args.force:
        emit({"status": "kept", "message": "Hysteria 2 settings already exist in the database; left unchanged"})
        return 0
    host = args.public_ip or quickmod.detect_public_ipv4()
    if not host:
        emit({"status": "need_public_ip", "message": "could not detect the public IPv4 of this server"})
        return 2
    try:
        settings = quickmod.build(existing, sni=args.sni, port=args.port or None, public_host=host,
                                  obfs=not args.no_obfs, masquerade=not args.no_masquerade, binary=service.binary)
    except quickmod.QuickSetupError as exc:
        emit({"status": "rejected", "message": str(exc)})
        return 2
    try:
        service.validate(settings)
    except ConfigRejected as exc:
        settings.enabled = False
        store.save_settings(settings)
        emit({"status": "rejected", "message": str(exc)})
        return 2
    store.save_settings(settings)
    emit({"status": "configured", "mode": "quick", **quickmod.summary(settings)})
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.hysteria2.bootstrap")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--data-dir", default="/var/lib/marzban")
    s.add_argument("--out", default="")
    lg = sub.add_parser("legacy")
    lg.add_argument("--data-dir", default="/var/lib/marzban")
    lg.add_argument("--out", default="")
    q = sub.add_parser("quick")
    q.add_argument("--data-dir", default="/var/lib/marzban")
    q.add_argument("--sni", default="bts.com")
    q.add_argument("--port", type=int, default=0)
    q.add_argument("--public-ip", default="")
    q.add_argument("--no-obfs", action="store_true")
    q.add_argument("--no-masquerade", action="store_true")
    q.add_argument("--force", action="store_true")
    q.add_argument("--out", default="")
    a = sub.add_parser("apply")
    a.add_argument("--data-dir", default="/var/lib/marzban")
    a.add_argument("--port", type=int, default=0, help="UDP port (default: the port of an imported legacy config, else 8443)")
    a.add_argument("--no-legacy", action="store_true", help="do not import hysteria2_config.yaml")
    a.add_argument("--domain", default="")
    a.add_argument("--cert", default="")
    a.add_argument("--key", default="")
    a.add_argument("--force", action="store_true")
    a.add_argument("--obfs", action="store_true", help="enable Salamander obfuscation with a random password")
    a.add_argument("--out", default="")
    args = p.parse_args(argv)
    global _OUT
    _OUT = args.out or None
    if args.cmd == "legacy":
        emit(legacy_summary(args.data_dir))
        return 0
    if args.cmd == "quick":
        return quick(args)
    if args.cmd == "scan":
        emit(scan(args.data_dir))
        return 0
    return apply(args)


if __name__ == "__main__":
    sys.exit(main())
