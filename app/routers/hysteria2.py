import io
import os
import secrets
from typing import Dict, List, Optional

import qrcode
import yaml
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError

from app.db import Session, get_db
from app.db.models import Hysteria2UserStats, Proxy
from app.dependencies import get_validated_user
from app.hysteria2 import bootstrap, certs, cleanup, diagnostics, hosts as hostmod, links, manage, native, provision, quick, store
from app.hysteria2.schema import HostTLS, Hysteria2Host, Hysteria2Settings, ObfsType
from app.hysteria2.service import Hysteria2Error, service
from app.hysteria2.stats import sync_stats
from app.hysteria2.users import cache, identity_of, secret_in_use
from app.models.admin import Admin
from app.models.proxy import Hysteria2Settings as UserHysteria2Settings
from app.models.proxy import ProxyTypes
from app.utils import responses

router = APIRouter(
    tags=["Hysteria2"], prefix="/api/hysteria2", responses={401: responses._401, 403: responses._403}
)

MASK = "********"


def _err(exc: Exception, code: int = 400):
    raise HTTPException(status_code=code, detail=str(exc))


def _validation_detail(exc: ValidationError) -> List[Dict[str, str]]:
    out = []
    for e in exc.errors(include_url=False, include_context=False):
        out.append({"path": ".".join(str(p) for p in e["loc"]),
                    "message": str(e["msg"]).removeprefix("Value error, ")})
    return out


def _redacted(settings: Hysteria2Settings) -> dict:
    data = settings.model_dump(mode="json")
    data.pop("hosts", None)          # hosts have their own endpoints
    # DNS-01 provider credentials are write-only through the API
    if data["tls"]["acme"].get("dns_config"):
        data["tls"]["acme"]["dns_config"] = {k: MASK for k in data["tls"]["acme"]["dns_config"]}
    return data


def _deep_merge(base: dict, patch: dict):
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        elif isinstance(v, str) and v == MASK:
            continue  # unchanged secret echoed back by the UI
        else:
            base[k] = v


def _apply(new: Hysteria2Settings) -> Dict:
    try:
        return manage.apply_settings(new)
    except manage.ManageError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail)


# ---------------------------------------------------------------- status / global settings
@router.get("/status")
def get_status(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Process state per instance, listen addresses, TLS/auth mode, accounts, last sync/stats, last error."""
    return service.status()


@router.get("/settings")
def get_settings(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Server-wide options (everything except the hosts)."""
    return {"settings": _redacted(store.load_settings()), "capabilities": service.binary_info()}


@router.put("/settings")
def put_settings(payload: dict, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Server-wide options. Validated (schema + the real hysteria binary), applied, health-checked; rolled back on failure."""
    payload = {k: v for k, v in payload.items() if k not in ("hosts", "hosts_managed")}
    with service._lock:
        current = store.load_settings()
        merged = current.model_dump(mode="json")
        if not current.hosts_managed:
            # Never edited on the Hosts screen: the single-server fields (network/tls/obfs/masquerade) still describe the
            # server, so scripts and older clients that PUT them keep working (the first host is derived again).
            merged["hosts"] = []
        _deep_merge(merged, payload)
        try:
            new = Hysteria2Settings.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_validation_detail(exc))
        status = _apply(new)
    return {"settings": _redacted(store.load_settings()), "status": status}


class QuickSetupBody(BaseModel):
    sni: str = quick.DEFAULT_SNI
    port: Optional[int] = Field(None, ge=1, le=65535)
    public_host: str = ""
    obfs: bool = True
    masquerade: bool = True


@router.post("/quick-setup")
def quick_setup(body: QuickSetupBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    """One-step single-server setup (installer / scripts): only an SNI (+ optional port) is needed. Pinned self-signed
    certificate, Salamander obfuscation, camouflage proxy, detected public IPv4. Refused once hosts are managed on the
    Hosts screen: add a host there instead."""
    with service._lock:
        current = store.load_settings()
        if current.hosts_managed:
            raise HTTPException(status_code=409, detail="Hosts are managed on the Hosts screen: add a Hysteria 2 host there")
        host = body.public_host.strip() or quick.detect_public_ipv4()
        try:
            running_port = hostmod.active(current)[0].listen_port if hostmod.active(current) and service.is_running() else None
            new = quick.build(current, sni=body.sni, port=body.port, public_host=host or "", obfs=body.obfs,
                              masquerade=body.masquerade, binary=service.binary, running_port=running_port)
        except quick.QuickSetupError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_validation_detail(exc))
        status = _apply(new)
    saved = store.load_settings()
    return {"settings": _redacted(saved), "status": status, "client": quick.summary(saved)}


# ---------------------------------------------------------------- hosts
def _hosts_view(with_hint: bool = False) -> Dict:
    s = store.load_settings()
    status = service.status()
    insts = {i["port"]: i for i in status["instances"]}
    states = hostmod.host_states()
    out = []
    for h in s.hosts:
        d = h.model_dump(mode="json")
        inst = insts.get(h.listen_port) if (not h.is_disabled and h.address and s.enabled) else None
        d.update({
            "listen_port": h.listen_port, "client_port": h.client_port,
            "effective_tls": hostmod.effective_mode(h).value,
            "running": bool(inst and inst["running"]),
            "tls_health": inst["tls"] if inst else None,
            "provision": states.get(h.id),
        })
        out.append(d)
    res = {"hosts": out, "enabled": s.enabled, "status": {k: status[k] for k in (
        "enabled", "running", "all_running", "hosts_active", "last_error") }}
    if with_hint:
        res["public_ip_hint"] = quick.cached_public_ipv4()
    return res


@router.get("/hosts")
def get_hosts(hint: bool = False, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Every Hysteria 2 host with its live state: running, certificate health and the last automatic-certificate run."""
    return _hosts_view(with_hint=hint)


class HostsBody(BaseModel):
    hosts: List[dict] = Field(..., max_length=100)
    force_acme: bool = False


_MANAGED = ("auto_acme", "cert_path", "key_path", "pin_sha256")


def _server_port_of(raw: dict) -> int:
    return int(raw.get("server_port") or raw.get("port") or 8443)


def _prepare_hosts(current: Hysteria2Settings, raw_hosts: List[dict]) -> List[dict]:
    """Turn what the dashboard sent into host dicts: unknown/computed keys dropped, managed values carried over from the
    stored host, and the automatic-certificate flag reset for every instance whose hosts changed (it is requested again)."""
    allowed = set(Hysteria2Host.model_fields)
    known = {(h.address, h.listen_port, h.tls_mode.value) for h in current.hosts}   # an exact copy changes nothing
    prepared: List[dict] = []
    for raw in raw_hosts:
        raw = {k: v for k, v in raw.items() if k in allowed}
        for k in ("port", "server_port"):
            if raw.get(k) in ("", 0):
                raw[k] = None
        if not raw.get("id"):
            raw["id"] = secrets.token_hex(4)
        old = hostmod.find(current, raw["id"])
        if old is not None and (raw.get("tls_mode") or "auto") != "manual":
            for k in _MANAGED:
                raw[k] = getattr(old, k)
        if (raw.get("tls_mode") or "auto") != "auto":
            raw["auto_acme"] = False
        key = ((raw.get("address") or "").strip().lower(), _server_port_of(raw), raw.get("tls_mode") or "auto")
        raw["_changed"] = key not in known if old is None else (
            (old.address, old.listen_port, old.tls_mode.value) != key and key not in known)
        prepared.append(raw)
    changed_ports = {_server_port_of(r) for r in prepared if r.pop("_changed") and not r.get("is_disabled")}
    for r in prepared:
        if _server_port_of(r) in changed_ports:
            r["auto_acme"] = False
    return prepared


@router.put("/hosts")
def put_hosts(body: HostsBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Replace the host list. Validated, applied (only instances that changed restart), then the certificate request for
    new/changed hosts runs in the background (see each host's ``provision`` state)."""
    with service._lock:
        current = store.load_settings()
        data = current.model_dump(mode="json")
        data["hosts"] = _prepare_hosts(current, body.hosts)
        data["hosts_managed"] = True
        if not hostmod.active(current) and any(not h.get("is_disabled") and h.get("address") for h in data["hosts"]):
            data["enabled"] = True            # first working host: switch the server on
        try:
            new = Hysteria2Settings.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=_validation_detail(exc))
        if not body.force_acme:
            try:
                manage.acme_precheck(new, current)
            except manage.ManageError as exc:
                raise HTTPException(status_code=exc.status, detail=exc.detail)
        _apply(new)
        saved = store.load_settings()
        hostmod.drop_host_states(h.id for h in saved.hosts)
        ports = provision.needs_provisioning(current, saved) if saved.enabled else []
        for port in ports:
            for h in hostmod.groups(saved).get(port, []):
                hostmod.set_host_state(h.id, phase="queued", message="Certificate check queued…", checks=[])
    for port in ports:
        provision.queue(port)
    return _hosts_view()


@router.post("/hosts/{host_id}/check")
def check_host(host_id: str, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Run the certificate / port-forward check again for this host's instance (in the background)."""
    s = store.load_settings()
    h = hostmod.find(s, host_id)
    if h is None:
        raise HTTPException(status_code=404, detail="host not found")
    if h.is_disabled or not h.address or not s.enabled:
        raise HTTPException(status_code=409, detail="enable the host (and Hysteria 2) first")
    for m in hostmod.groups(s).get(h.listen_port, []):
        hostmod.set_host_state(m.id, phase="queued", message="Certificate check queued…", checks=[])
    provision.queue(h.listen_port, force=True)
    return _hosts_view()


# ---------------------------------------------------------------- lifecycle
@router.post("/start")
def start(admin: Admin = Depends(Admin.check_sudo_admin)):
    try:
        service.start()
    except Hysteria2Error as exc:
        _err(exc, 500)
    return service.status()


@router.post("/stop")
def stop(admin: Admin = Depends(Admin.check_sudo_admin)):
    service.stop()
    return service.status()


@router.post("/restart")
def restart(admin: Admin = Depends(Admin.check_sudo_admin)):
    try:
        service.restart()
    except manage.ConfigRejected as exc:
        raise HTTPException(status_code=422, detail=f"Configuration rejected, processes left unchanged: {exc}")
    except Hysteria2Error as exc:
        _err(exc, 500)
    return service.status()


@router.post("/sync")
def sync_users(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Re-read Marzban users, enforce account state on live sessions and pull traffic counters."""
    from datetime import datetime
    cache.invalidate()
    result = sync_stats()
    store.update_state(last_sync={"at": datetime.utcnow().isoformat() + "Z", "accounts": cache.count()})
    if service.is_running() and service.status()["auth_mode"] == "userpass":
        try:
            service.rewrite_userpass_if_needed()
        except Hysteria2Error as exc:
            _err(exc, 500)
    return {"accounts": cache.count(), **result}


@router.get("/logs")
def get_logs(limit: int = 200, admin: Admin = Depends(Admin.check_sudo_admin)):
    return {"lines": service.logs(min(max(limit, 1), 500))}


@router.get("/config/preview")
def preview_config(admin: Admin = Depends(Admin.check_sudo_admin)):
    """The generated hysteria YAML of every instance, with secrets masked."""
    out = []
    for port, cfg in service.build_configs(store.load_settings()).items():
        native.mask_config(cfg)
        out.append({"port": port, "yaml": yaml.safe_dump(cfg, sort_keys=False)})
    return {"instances": out}


# ---------------------------------------------------------------- certificates
class CertUpload(BaseModel):
    certificate: str = Field(..., max_length=262144)
    private_key: str = Field(..., max_length=262144)
    name: str = Field("server", max_length=40)


@router.get("/certificates")
def get_certificates(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Subject / issuer / SANs / expiry / key match / chain / permissions / renewal status, per instance."""
    s = store.load_settings()
    out = []
    for port, (grp, eff) in hostmod.plan(s).items():
        out.append({"port": port, "hosts": [h.id for h in grp], **certs.certificate_report(eff, hostmod.acme_dir(port))})
    return {"instances": out, "last_check": store.load_state().get("cert_check")}


@router.post("/certificates/inspect")
def inspect_certificate(payload: dict, admin: Admin = Depends(Admin.check_sudo_admin)):
    cert_path, key_path = payload.get("cert_path"), payload.get("key_path")
    if not cert_path:
        raise HTTPException(status_code=422, detail="cert_path is required")
    return certs.inspect_pair(cert_path, key_path, expect_name=payload.get("expect_name"))


@router.post("/certificates/upload")
def upload_certificate(body: CertUpload, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Stores a validated pair on the persistent volume; returns paths + diagnostics (no settings change)."""
    try:
        paths = certs.save_uploaded(body.certificate, body.private_key, body.name)
    except certs.CertError as exc:
        _err(exc, 422)
    return {**paths, "report": certs.inspect_pair(paths["cert_path"], paths["key_path"])}


def _marzban_data_dir() -> str:
    return os.environ.get("MARZBAN_DATA_DIR") or os.path.dirname(os.path.normpath(store.data_dir())) or "/var/lib/marzban"


@router.get("/certificates/discover")
def discover_certificates(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Certificates already present on this server (Xray, HAProxy/certbot files in the Marzban data dir) that a host
    could use as "Custom certificate". Only metadata is returned, never key material."""
    try:
        options = bootstrap.scan(_marzban_data_dir())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"scan failed: {exc}")
    return {"data_dir": _marzban_data_dir(), "options": options}


@router.post("/certificates/cleanup")
def cleanup_certificates(dry_run: bool = True, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Delete certificate material nothing uses and that is older than 7 days. Runs by itself every week;
    ``dry_run=true`` (default) only lists what would go."""
    return cleanup.run(dry_run=dry_run)


@router.get("/certificates/cleanup")
def last_cleanup(admin: Admin = Depends(Admin.check_sudo_admin)):
    return {"last": store.load_state().get("last_cleanup")}


# ---------------------------------------------------------------- diagnostics
@router.get("/diagnostics")
def run_diagnostics(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Read-only: UDP/TCP usage, firewall detection, DNS, IPv4. Never edits the firewall."""
    return diagnostics.run_all(store.load_settings())


# ---------------------------------------------------------------- per-user operations
def _require_user_proxy(db: Session, dbuser) -> Proxy:
    proxy = db.query(Proxy).filter(Proxy.user_id == dbuser.id, Proxy.type == ProxyTypes.Hysteria2).first()
    if proxy is None:
        raise HTTPException(status_code=404, detail="Hysteria 2 is not enabled for this user")
    return proxy


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _entries(host_id: Optional[str] = None):
    s = store.load_settings()
    entries = hostmod.client_entries(s) if s.enabled else []
    if host_id:
        entries = [e for e in entries if e[0].id == host_id]
        if not entries:
            raise HTTPException(status_code=404, detail="host not found or not active")
    return s, entries


def _remark(host: Hysteria2Host, dbuser) -> str:
    """Same variables as Marzban's own hosts: {SERVER_IP} {USERNAME} {DATA_USAGE} {DATA_LEFT} {DATA_LIMIT} {DAYS_LEFT}
    {EXPIRE_DATE} {JALALI_EXPIRE_DATE} {TIME_LEFT} {STATUS_TEXT} {STATUS_EMOJI} {PROTOCOL} {TRANSPORT} ..."""
    try:
        from app.subscription.share import setup_format_variables
        fv = dict(setup_format_variables(dict(vars(dbuser))))
    except Exception:
        fv = {"USERNAME": dbuser.username}
    fv.update({"PROTOCOL": "Hysteria2", "TRANSPORT": "udp"})
    return host.remark.format_map(_Safe(fv))


def _links_for(dbuser, proxy: Proxy) -> List[dict]:
    _s, entries = _entries()
    out = []
    for host, eff in entries:
        try:
            link = links.build_link(proxy.settings["password"], eff, _remark(host, dbuser))
        except ValueError:
            continue
        out.append({"host_id": host.id, "name": host.remark.replace("{USERNAME}", "").strip(" -|[]") or host.address,
                    "address": host.address, "port": host.client_port, "link": link})
    return out


@router.get("/users/{username}")
def user_info(dbuser=Depends(get_validated_user), db: Session = Depends(get_db)):
    """Connection links (one per host), credential presence and live/stored statistics for one user."""
    proxy = _require_user_proxy(db, dbuser)
    stats = db.query(Hysteria2UserStats).filter_by(user_id=dbuser.id).first()
    ident = identity_of(dbuser.id, dbuser.username)
    online = 0
    if service.is_running():
        try:
            online = int(service.fetch_online().get(ident, 0))
        except Exception:
            online = 0
    s = store.load_settings()
    user_links = _links_for(dbuser, proxy) if s.enabled else []
    problem = None if user_links else ("no_host" if not hostmod.active(s) else "disabled")
    return {
        "username": dbuser.username,
        "links": user_links,
        "link": user_links[0]["link"] if user_links else None,
        "link_problem": problem,
        "server_enabled": bool(s.enabled),
        "server_running": service.is_running(),
        "upload": stats.upload if stats else 0,
        "download": stats.download if stats else 0,
        "total": (stats.upload + stats.download) if stats else 0,
        "last_activity": stats.last_activity.isoformat() + "Z" if stats and stats.last_activity else None,
        "online_connections": online,
        "identity": ident,
    }


@router.get("/users/{username}/qrcode")
def user_qrcode(host: Optional[str] = None, dbuser=Depends(get_validated_user), db: Session = Depends(get_db)):
    proxy = _require_user_proxy(db, dbuser)
    _s, entries = _entries(host)
    if not entries:
        raise HTTPException(status_code=404, detail="no active Hysteria 2 host")
    h, eff = entries[0]
    img = qrcode.make(links.build_link(proxy.settings["password"], eff, _remark(h, dbuser)), box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)      # PNG with and without Pillow (its absence made format="PNG" an error)
    return Response(content=buf.getvalue(), media_type="image/png")


@router.get("/users/{username}/client-config")
def user_client_config(host: Optional[str] = None, dbuser=Depends(get_validated_user), db: Session = Depends(get_db)):
    """A ready-to-run official `hysteria client` YAML for this user (and host)."""
    proxy = _require_user_proxy(db, dbuser)
    _s, entries = _entries(host)
    if not entries:
        raise HTTPException(status_code=404, detail="no active Hysteria 2 host")
    _h, s = entries[0]
    addr = s.network.client_host()
    server = f"[{addr}]" if ":" in addr else addr
    cfg = {"server": f"{server}:{s.network.client_facing_port()}", "auth": links.client_auth(proxy.settings["password"], s),
           "tls": {}, "socks5": {"listen": "127.0.0.1:1080"}, "http": {"listen": "127.0.0.1:8080"}}
    sni = links.effective_sni(s)
    if sni:
        cfg["tls"]["sni"] = sni
    pin = links._trust_pin(s)
    if s.tls.mode.value == "self_signed" or pin or s.tls.allow_insecure:
        cfg["tls"]["insecure"] = True
        if pin:
            cfg["tls"]["pinSHA256"] = links.format_pin(pin)
    if s.obfs.type != ObfsType.none:
        cfg["obfs"] = {"type": s.obfs.type.value, s.obfs.type.value: {"password": s.obfs.password}}
    if not cfg["tls"]:
        cfg.pop("tls")
    return Response(content=yaml.safe_dump(cfg, sort_keys=False), media_type="application/x-yaml",
                    headers={"Content-Disposition": f'attachment; filename="{dbuser.username}-hysteria2.yaml"'})


@router.post("/users/{username}/revoke")
def revoke_credential(dbuser=Depends(get_validated_user), db: Session = Depends(get_db)):
    """Issue a new unique secret and drop the user's live sessions. The old secret stops working at once."""
    proxy = _require_user_proxy(db, dbuser)
    for _ in range(5):
        fresh = UserHysteria2Settings()
        if not secret_in_use(db, fresh.password):
            break
    else:  # pragma: no cover - 128 bits of randomness
        raise HTTPException(status_code=500, detail="could not generate a unique credential")
    proxy.settings = fresh.dict(no_obj=True)
    db.commit()
    cache.invalidate()
    from app.hysteria2 import hooks
    hooks.on_user_changed(dbuser)
    hooks._kick_async(identity_of(dbuser.id, dbuser.username))
    user_links = _links_for(dbuser, proxy)
    return {"link": user_links[0]["link"] if user_links else None, "links": user_links}


@router.post("/users/{username}/kick")
def kick_user(dbuser=Depends(get_validated_user), db: Session = Depends(get_db)):
    """Disconnect the user's current sessions. Clients may reconnect unless the account is blocked in Marzban."""
    _require_user_proxy(db, dbuser)
    if not service.is_running():
        raise HTTPException(status_code=409, detail="Hysteria 2 is not running")
    ident = identity_of(dbuser.id, dbuser.username)
    try:
        was_online = int(service.fetch_online().get(ident, 0))
        service.kick([ident])
    except Exception as exc:
        _err(exc, 502)
    return {"kicked": ident, "connections_before": was_online}


@router.get("/online")
def online(admin: Admin = Depends(Admin.check_sudo_admin)):
    if not service.is_running():
        return {"online": {}}
    try:
        raw = service.fetch_online()
    except Exception as exc:
        _err(exc, 502)
    out = {}
    for ident, count in raw.items():
        acc = cache.by_identity(ident)
        out[acc.username if acc else ident] = count
    return {"online": out}
