"""Automatic certificates for Xray TLS inbounds.

Operator experience: in the core JSON put the domain in ``tlsSettings.serverName`` and leave ``certificates`` empty (or write
``"certificateFile": "auto"``). The panel then
  * obtains a Let's Encrypt certificate for that domain (HTTP-01, TCP 80 on this server),
  * writes it to ``<data>/certs/<domain>/`` (inside the Marzban data volume: ``marzban backup`` carries it, a restore brings it back),
  * fills the file paths into the config handed to Xray (the saved JSON is never rewritten),
  * renews it before it expires and restarts the core when a certificate changed,
  * deletes certificates no inbound uses any more after a grace period (1 week / 1 month / never, configurable).
Until a real certificate exists a temporary self-signed one is served so Xray always starts. Explicit file paths in the JSON are never touched.
"""
import ipaddress
import logging
import os
import re
import shutil
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from config import AUTOCERT_DIR, AUTOCERT_DIRECTORY_URL, AUTOCERT_HTTP_PORT

from .acme_client import LETSENCRYPT, LETSENCRYPT_STAGING, AcmeClient, AcmeError

log = logging.getLogger("uvicorn.error")

KEY = "autocert"
DEFAULT_SETTINGS = {"enabled": True, "retention_days": 30, "renew_before_days": 30, "email": "", "staging": False}
DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
MIN_RETRY = 1800            # 30 min, doubles per failed attempt up to a day
_lock = threading.RLock()
_issue_lock = threading.Lock()
_pending: set = set()
_worker: Optional[threading.Thread] = None
_wake = threading.Event()
_restart_pending = {"v": False}


# ---------------------------------------------------------------- helpers
def now_ts() -> float:
    return time.time()


def valid_domain(d: str) -> bool:
    d = (d or "").strip().lower()
    if not DOMAIN_RE.match(d):
        return False
    try:
        ipaddress.ip_address(d)
        return False
    except ValueError:
        return True


def clean_domain(d: str) -> str:
    d = (d or "").strip().lower().rstrip(".")
    if not valid_domain(d):
        raise ValueError(f"'{d}' is not a valid domain name")
    return d


def cert_dir(domain: str) -> str:
    return os.path.join(AUTOCERT_DIR, domain)


def cert_paths(domain: str) -> Tuple[str, str]:
    d = cert_dir(domain)
    return os.path.join(d, "fullchain.pem"), os.path.join(d, "privkey.pem")


def _atomic(path: str, data: bytes, mode: int) -> None:
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    tmp = f"{path}.tmp-{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


# ---------------------------------------------------------------- registry (DB, so it is in every backup)
def _load() -> dict:
    from app.db import GetDB
    from app.db.models import PanelSetting
    with GetDB() as db:
        row = db.get(PanelSetting, KEY)
        val = dict(row.value) if row and row.value else {}
    val.setdefault("domains", {})
    val["settings"] = {**DEFAULT_SETTINGS, **(val.get("settings") or {})}
    return val


def _save(data: dict) -> None:
    from app.db import GetDB
    from app.db.models import PanelSetting
    with GetDB() as db:
        row = db.get(PanelSetting, KEY)
        if row is None:
            db.add(PanelSetting(key=KEY, value=data))
        else:
            row.value = data
        db.commit()


def load() -> dict:
    with _lock:
        return _load()


def update_settings(patch: dict) -> dict:
    with _lock:
        data = _load()
        s = data["settings"]
        if "enabled" in patch:
            s["enabled"] = bool(patch["enabled"])
        if "retention_days" in patch:
            s["retention_days"] = max(0, min(365, int(patch["retention_days"])))
        if "renew_before_days" in patch:
            s["renew_before_days"] = max(5, min(60, int(patch["renew_before_days"])))
        if "email" in patch:
            email = (patch["email"] or "").strip()
            if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                raise ValueError("invalid e-mail address")
            s["email"] = email
        if "staging" in patch:
            s["staging"] = bool(patch["staging"])
        _save(data)
        return s


# ---------------------------------------------------------------- reading what is on disk
def inspect(domain: str) -> dict:
    """Facts about the files of a domain (never trusts the registry for validity)."""
    full, key = cert_paths(domain)
    info = {"files": os.path.isfile(full) and os.path.isfile(key), "temporary": False, "expires_at": None,
            "days_left": None, "issuer": None, "covers": False}
    if not info["files"]:
        return info
    try:
        with open(full, "rb") as f:
            chain = x509.load_pem_x509_certificates(f.read())
        leaf = chain[0]
        exp = leaf.not_valid_after_utc
        info.update(
            temporary=leaf.issuer == leaf.subject,
            expires_at=exp.isoformat(), days_left=(exp - datetime.now(timezone.utc)).days,
            issuer=leaf.issuer.rfc4514_string()[:120],
        )
        try:
            names = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
        except x509.ExtensionNotFound:
            names = []
        info["covers"] = domain in names
    except Exception as exc:
        info["error"] = str(exc)[:200]
        info["files"] = False
    return info


def _make_temporary(domain: str) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domain)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=90))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain)]), critical=False)
            .sign(key, hashes.SHA256()))
    full, kp = cert_paths(domain)
    _atomic(kp, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()), 0o600)
    _atomic(full, cert.public_bytes(serialization.Encoding.PEM), 0o644)


# ---------------------------------------------------------------- finding domains in a core config
def _wants_auto(tls: dict) -> Tuple[bool, Optional[str]]:
    """(needs automatic certificate, domain hint from "auto:<domain>")."""
    certs = tls.get("certificates")
    if not certs:
        return True, None
    hint = None
    for c in certs if isinstance(certs, list) else []:
        if not isinstance(c, dict):
            return False, None
        for k in ("certificateFile", "keyFile"):
            v = c.get(k)
            if isinstance(v, str) and v.strip().lower().startswith("auto"):
                if ":" in v:
                    hint = v.split(":", 1)[1].strip().lower() or hint
                return True, hint
        if not any(c.get(k) for k in ("certificateFile", "keyFile", "certificate", "key")):
            return True, hint
    return False, None


def detect(config: dict) -> List[dict]:
    """TLS inbounds that ask for an automatic certificate: [{"tag", "domain", "tls": <tlsSettings dict>}]."""
    out = []
    for inbound in (config.get("inbounds") or []) if isinstance(config, dict) else []:
        stream = inbound.get("streamSettings") or {}
        if not isinstance(stream, dict) or stream.get("security") != "tls":
            continue
        tls = stream.get("tlsSettings")
        if not isinstance(tls, dict):
            continue
        want, hint = _wants_auto(tls)
        if not want:
            continue
        domain = (hint or tls.get("serverName") or "").strip().lower()
        if valid_domain(domain):
            out.append({"tag": inbound.get("tag"), "domain": domain, "tls": tls})
    return out


# ---------------------------------------------------------------- applying to the config Xray receives
def apply(config) -> set:
    """Called while the in-memory core config is built. Never raises into the caller's startup path (callers wrap it),
    never blocks on the network: it only makes sure files exist, rewrites paths and queues work."""
    found = detect(config)
    if not found:
        return set()
    with _lock:
        data = _load()
        enabled = data["settings"]["enabled"]
        domains = set()
        for item in found:
            domain = item["domain"]
            full, key = cert_paths(domain)
            info = inspect(domain)
            if not info["files"] or not info["covers"]:
                _make_temporary(domain)
            item["tls"]["certificates"] = [{"certificateFile": full, "keyFile": key}]
            domains.add(domain)
        ts = now_ts()
        for domain in domains:
            rec = data["domains"].setdefault(domain, {"source": "json", "pinned": False, "added_at": ts, "attempts": 0})
            rec["last_used_at"] = ts
            if _needs_issue(domain, rec, data["settings"]):
                _pending.add(domain)
        _save(data)
    if enabled and _pending:
        kick()
    return domains


def _needs_issue(domain: str, rec: dict, settings: dict) -> bool:
    if not settings["enabled"]:
        return False
    info = inspect(domain)
    if not info["files"] or info["temporary"]:
        return True
    return info["days_left"] is not None and info["days_left"] <= settings["renew_before_days"]


# ---------------------------------------------------------------- queue / worker
def kick() -> None:
    global _worker
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_loop, name="autocert", daemon=True)
            _worker.start()
    _wake.set()


def _loop() -> None:
    time.sleep(8)                         # panel start-up first (DB, core) - certificates are never urgent
    while True:
        _wake.wait(60)
        _wake.clear()
        try:
            with _lock:
                todo = sorted(_pending)
            for domain in todo:
                with _lock:
                    _pending.discard(domain)
                issue(domain)
        except Exception as exc:
            log.exception("autocert worker error: %s", exc)
        with _lock:
            if not _pending:
                return


def request(domains: List[str], source: str = "manual", force: bool = False) -> List[str]:
    out = []
    with _lock:
        data = _load()
        ts = now_ts()
        for d in domains:
            d = clean_domain(d)
            rec = data["domains"].setdefault(d, {"source": source, "pinned": False, "added_at": ts, "attempts": 0})
            rec["last_used_at"] = rec.get("last_used_at") or ts
            if force:
                rec["next_retry"] = 0
            _pending.add(d)
            out.append(d)
        _save(data)
    kick()
    return out


def dns_check(domain: str) -> Optional[str]:
    """None when fine, else the reason the CA could not validate this name."""
    try:
        ips = sorted({r[4][0] for r in socket.getaddrinfo(domain, None, socket.AF_INET)})
    except socket.gaierror:
        return f"{domain} has no IPv4 (A) record yet: create it, wait a few minutes, then try again."
    try:
        from app.hysteria2 import quick
        mine = quick.cached_public_ipv4()
    except Exception:
        mine = None
    if mine and mine not in ips:
        return f"{domain} points to {', '.join(ips)}, but this server is {mine}. Fix the A record first."
    return None


def issue(domain: str, skip_dns: bool = False) -> bool:
    with _issue_lock:
        with _lock:
            data = _load()
            rec = data["domains"].get(domain)
            if rec is None:
                return False
            settings = data["settings"]
            if now_ts() < rec.get("next_retry", 0):
                return False
        problem = None if skip_dns else dns_check(domain)
        try:
            if problem:
                raise AcmeError(problem)
            url = AUTOCERT_DIRECTORY_URL or (LETSENCRYPT_STAGING if settings["staging"] else LETSENCRYPT)
            account = os.path.join(AUTOCERT_DIR, "_account", "staging.pem" if settings["staging"] else "account.pem")
            client = AcmeClient(url, account, settings["email"])
            fullchain, key_pem = client.obtain([domain], AUTOCERT_HTTP_PORT)
            full, kp = cert_paths(domain)
            _atomic(kp, key_pem.encode(), 0o600)
            _atomic(full, fullchain.encode(), 0o644)
        except Exception as exc:
            msg = str(exc) if isinstance(exc, AcmeError) else f"unexpected error: {exc}"
            with _lock:
                data = _load()
                rec = data["domains"].get(domain)
                if rec is not None:
                    rec["attempts"] = int(rec.get("attempts", 0)) + 1
                    rec["last_error"] = msg[:400]
                    rec["last_attempt"] = now_ts()
                    rec["next_retry"] = now_ts() + min(86400, MIN_RETRY * 2 ** (rec["attempts"] - 1))
                    _save(data)
            log.warning("autocert: %s failed: %s", domain, msg)
            return False
        with _lock:
            data = _load()
            rec = data["domains"].setdefault(domain, {"source": "manual", "pinned": False, "added_at": now_ts()})
            rec.update(attempts=0, last_error=None, next_retry=0, issued_at=now_ts())
            used = domain in _domains_in_use()
            _save(data)
        log.info("autocert: certificate for %s issued", domain)
        if used:
            restart_core_soon()
        return True


# ---------------------------------------------------------------- core restart after a change
def restart_core_soon(delay: float = 5.0) -> None:
    """One restart for any number of certificates that changed within a few seconds."""
    with _lock:
        if _restart_pending["v"]:
            return
        _restart_pending["v"] = True

    def _go():
        time.sleep(delay)
        with _lock:
            _restart_pending["v"] = False
        try:
            from app import xray
            cfg = xray.config.include_db_users()
            xray.core.restart(cfg)
            for node_id, node in list(xray.nodes.items()):
                if node.connected:
                    xray.operations.restart_node(node_id, cfg)
            log.info("autocert: core restarted to load renewed certificates")
        except Exception as exc:
            log.warning("autocert: core restart failed: %s", exc)

    threading.Thread(target=_go, name="autocert-restart", daemon=True).start()


# ---------------------------------------------------------------- usage / maintenance
def _saved_config() -> dict:
    try:
        import commentjson
        from config import XRAY_JSON
        with open(XRAY_JSON) as f:
            return commentjson.loads(f.read())
    except Exception:
        return {}


def _domains_in_use() -> set:
    return {i["domain"] for i in detect(_saved_config())}


def used_by() -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for i in detect(_saved_config()):
        out.setdefault(i["domain"], []).append(i["tag"])
    return out


def maintenance() -> dict:
    """Daily: mark domains in use, renew what is due, delete what nothing used for the grace period."""
    result = {"renewed": [], "deleted": []}
    with _lock:
        data = _load()
        settings = data["settings"]
        in_use = _domains_in_use()
        ts = now_ts()
        for d in in_use:
            data["domains"].setdefault(d, {"source": "json", "pinned": False, "added_at": ts, "attempts": 0})["last_used_at"] = ts
        for d, rec in list(data["domains"].items()):
            keep = rec.get("pinned") or d in in_use
            if not keep and settings["retention_days"] > 0 and \
                    ts - float(rec.get("last_used_at") or rec.get("added_at") or ts) > settings["retention_days"] * 86400:
                shutil.rmtree(cert_dir(d), ignore_errors=True)
                data["domains"].pop(d)
                result["deleted"].append(d)
            elif keep and _needs_issue(d, rec, settings):
                _pending.add(d)
                result["renewed"].append(d)
        _save(data)
    if _pending:
        kick()
    return result


def delete(domain: str) -> None:
    domain = clean_domain(domain)
    if domain in _domains_in_use():
        raise ValueError("this domain is used by an inbound in the core JSON: remove it there first")
    with _lock:
        data = _load()
        data["domains"].pop(domain, None)
        _save(data)
    shutil.rmtree(cert_dir(domain), ignore_errors=True)


def set_pinned(domain: str, pinned: bool) -> None:
    domain = clean_domain(domain)
    with _lock:
        data = _load()
        if domain not in data["domains"]:
            raise ValueError("unknown domain")
        data["domains"][domain]["pinned"] = bool(pinned)
        _save(data)


def overview() -> dict:
    with _lock:
        data = _load()
    usage = used_by()
    rows = []
    for d, rec in sorted(data["domains"].items()):
        info = inspect(d)
        if info["files"] and not info["temporary"] and info["covers"]:
            state = "issued" if (info["days_left"] or 0) > 0 else "expired"
        elif info["files"]:
            state = "temporary"
        else:
            state = "missing"
        rows.append({
            "domain": d, "state": state, "pinned": bool(rec.get("pinned")), "source": rec.get("source"),
            "in_use": d in usage, "inbounds": usage.get(d, []), "pending": d in _pending,
            "expires_at": info["expires_at"], "days_left": info["days_left"], "issuer": info["issuer"],
            "last_error": rec.get("last_error"), "next_retry": rec.get("next_retry") or None,
            "last_used_at": rec.get("last_used_at"), "path": cert_dir(d),
        })
    return {"settings": data["settings"], "domains": rows, "http_port": AUTOCERT_HTTP_PORT,
            "http_port_free": _port_free(AUTOCERT_HTTP_PORT)}


def _port_free(port: int) -> Optional[bool]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0", port))
        return True
    except PermissionError:
        return None
    except OSError:
        return False
