from datetime import datetime, timedelta
from typing import Literal, List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, or_

from app.db import Session, get_db
from app.db import crud
from app.db.models import Admin as DBAdmin
from app.db.models import DeviceEvent, User, UserDevice, UserGroup
from app.dependencies import get_validated_sub, get_validated_user
from app.device_limit.ratelimit import limiter
from app.utils.jwt import get_subscription_payload
from app.device_limit import service
from app.device_limit.schema import DeviceLimitSettings
from app.models.admin import Admin
from app.models.user import UserStatus
from config import XRAY_SUBSCRIPTION_PATH

router = APIRouter(tags=["Device Limit"], prefix="/api", responses={401: {"description": "Unauthorized"}})
# user-facing (subscription token) endpoints: mounted BEFORE the subscription router so /{token}/devices is not
# swallowed by its /{token}/{client_type} route
sub_router = APIRouter(tags=["Device Limit"], prefix=f"/{XRAY_SUBSCRIPTION_PATH}")


def client_ip(request: Request) -> str:
    """The client's address. X-Forwarded-For counts only when it comes from a trusted proxy (Settings: trusted_proxies);
    otherwise a client could send its own header and look like a different (or always the same) address."""
    peer = request.client.host if request.client else ""
    return service.resolve_client_ip(peer, request.headers.get("x-forwarded-for", ""))


def _admin_allowed(admin: Admin) -> None:
    if not admin.is_sudo and not service.get_settings().admin_management_enabled:
        raise HTTPException(status_code=403, detail="Device management by non-sudo admins is disabled")


class LimitBody(BaseModel):
    device_limit: Optional[int] = Field(None, ge=0, le=1000)


class AddDeviceBody(BaseModel):
    device_id: str
    name: Optional[str] = Field(None, max_length=128)


class BatchDevice(BaseModel):
    device_id: str = Field(..., max_length=256)
    name: Optional[str] = Field(None, max_length=128)


class BatchBody(BaseModel):
    """Several devices of ONE user in one call: add many, or block / unblock / remove the selected ones."""
    action: Literal["add", "block", "unblock", "remove"]
    devices: List[BatchDevice] = Field(default_factory=list, max_items=100)      # for "add"
    device_ids: List[int] = Field(default_factory=list, max_items=200)           # for the others (row ids)


OverviewFilter = Literal["all", "with_devices", "no_devices", "multi", "over", "at_limit", "unlimited", "custom"]


class BulkBody(BaseModel):
    """Select users (names, a whole group, or everything matching the Users-tab filter) and change their limit."""
    action: Literal["set_limit", "reset_devices", "enforce"] = "set_limit"   # enforce = keep limits, only apply over_limit_action
    usernames: Optional[List[str]] = Field(None, max_length=5000)
    all_users: bool = False
    admin: Optional[str] = None
    status: Optional[UserStatus] = None
    group_id: Optional[int] = Field(None, ge=0)   # only members of this group (0 = users without a group)
    select_matching: bool = False                 # use search / filter / status / admin below, like the Users tab
    search: Optional[str] = Field(None, max_length=64)
    filter: OverviewFilter = "all"
    device_limit: Optional[int] = Field(None, ge=0, le=1000)  # null = back to inherited
    # what to do with users that are over their (new) limit: nothing, block their extra devices, or disable the user
    over_limit_action: Literal["none", "block_extra", "disable_user"] = "none"
    keep: Literal["recent", "oldest"] = "recent"  # block_extra keeps the most recently seen / the first registered devices
    dry_run: bool = False                         # only report what would happen


class VerifyBody(BaseModel):
    """What an external subscription service forwards for ONE subscription request of ONE client."""
    token: Optional[str] = Field(None, max_length=2048)      # the user's subscription token (preferred) ...
    username: Optional[str] = Field(None, max_length=34)     # ... or the username
    hwid: Optional[str] = Field(None, max_length=256)        # the client's x-hwid header, verbatim
    device_os: Optional[str] = Field(None, max_length=64)    # x-device-os
    os_version: Optional[str] = Field(None, max_length=64)   # x-ver-os
    model: Optional[str] = Field(None, max_length=128)       # x-device-model
    user_agent: Optional[str] = Field(None, max_length=255)  # the client's user-agent
    client_ip: Optional[str] = Field(None, max_length=45)    # the client's address as seen by the service


def gateway_or_sudo(request: Request, x_gateway_key: Optional[str] = Header(None),
                    db: Session = Depends(get_db)) -> str:
    """Caller of /verify: a gateway key (scoped to this endpoint) or a sudo admin token."""
    if x_gateway_key:
        name = service.authenticate_gateway_key(x_gateway_key)
        if not name:
            if limiter.hit(("badkey", client_ip(request)), 10, 60):   # never let anonymous callers write unlimited event rows
                service.log_event(db, "rejected", actor="gateway", ip=client_ip(request), detail="invalid gateway key")
            raise HTTPException(status_code=401, detail="Invalid gateway key")
        who = f"gateway:{name}"
    else:
        auth = request.headers.get("authorization", "")
        admin = Admin.get_admin(auth[7:], db) if auth.lower().startswith("bearer ") else None
        if not admin or not admin.is_sudo:
            raise HTTPException(status_code=401, detail="Gateway key or sudo admin token required")
        who = f"admin:{admin.username}"
    if not limiter.hit(("verify", who), 1200, 60):
        raise HTTPException(status_code=429, detail="Too many verification requests")
    return who


@router.post("/device-limit/verify")
def verify(body: VerifyBody, request: Request, db: Session = Depends(get_db), caller: str = Depends(gateway_or_sudo)):
    """Server-to-server device check for an external subscription service (the Google-APIs based one).

    The service forwards the client's ``x-hwid`` (+ optional device headers and the client's IP) BEFORE it converts /
    returns any subscription. The decision is the same one the built-in /sub endpoint takes (same table, same limits),
    so a device registered here is known there and vice versa. The HTTP status of this call is 200 for every decision;
    401/404/429 only mean the call itself failed. Fail CLOSED on any non-200."""
    if body.token:
        payload = get_subscription_payload(body.token)
        from app.utils import user_alias
        dbuser = user_alias.user_of_link(db, payload)
        if dbuser is None:
            raise HTTPException(status_code=404, detail="Not Found")
    elif body.username:
        dbuser = crud.get_user(db, body.username)
        if not dbuser:
            raise HTTPException(status_code=404, detail="Not Found")
    else:
        raise HTTPException(status_code=400, detail="token or username is required")

    s = service.get_settings()
    headers = {k: v for k, v in {"x-hwid": body.hwid, "x-device-os": body.device_os, "x-ver-os": body.os_version,
                                 "x-device-model": body.model, "user-agent": body.user_agent}.items() if v}
    ip = (body.client_ip or "")[:45] or client_ip(request)
    d = service.check_subscription(db, dbuser, headers, ip)
    limit, source = service.limit_for(dbuser, s)
    return {"allowed": d.allowed, "status": d.status, "reason": d.reason, "message": d.message,
            "headers": {**d.headers, "cache-control": "no-store, private"},
            "enabled": s.enabled, "strict": service.is_strict(s), "limit": limit, "limit_source": source,
            "count": service.count_devices(db, dbuser.id), "user_status": dbuser.status.value,
            "username": dbuser.username}


@router.get("/device-limit/gateway-keys")
def list_keys(admin: Admin = Depends(Admin.check_sudo_admin)):
    return {"keys": service.list_gateway_keys()}


class KeyBody(BaseModel):
    name: str = Field("gateway", min_length=1, max_length=64)


@router.post("/device-limit/gateway-keys")
def create_key(body: KeyBody, admin: Admin = Depends(Admin.check_sudo_admin), db: Session = Depends(get_db)):
    """The key is shown ONCE; only its SHA-256 is stored."""
    try:
        created = service.create_gateway_key(body.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    service.log_event(db, "settings_changed", actor=admin.username, detail=f"gateway key created: {body.name} ({created['id']})")
    return created


@router.delete("/device-limit/gateway-keys/{key_id}")
def delete_key(key_id: str, admin: Admin = Depends(Admin.check_sudo_admin), db: Session = Depends(get_db)):
    if not service.delete_gateway_key(key_id):
        raise HTTPException(status_code=404, detail="Key not found")
    service.log_event(db, "settings_changed", actor=admin.username, detail=f"gateway key deleted: {key_id}")
    return {"deleted": key_id}


# ------------------------------------------------------------------ settings / meta
@router.get("/device-limit/settings")
def get_settings(admin: Admin = Depends(Admin.get_current)):
    return service.get_settings(fresh=True).model_dump()


@router.put("/device-limit/settings")
def put_settings(payload: dict, admin: Admin = Depends(Admin.check_sudo_admin)):
    from pydantic import ValidationError
    merged = service.get_settings(fresh=True).model_dump()
    merged.update(payload or {})
    try:
        new = DeviceLimitSettings.model_validate(merged)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=[{"path": ".".join(map(str, e["loc"])), "message": e["msg"]}
                                                    for e in exc.errors(include_url=False, include_context=False)])
    old = service.get_settings(fresh=True)
    saved = service.save_settings(new)
    from app.db import GetDB
    with GetDB() as db:
        changes = ", ".join(f"{k}: {getattr(old, k)} -> {v}" for k, v in saved.model_dump().items()
                            if getattr(old, k) != v)
        if changes:
            service.log_event(db, "settings_changed", actor=admin.username, detail=changes)
    return saved.model_dump()


@router.get("/device-limit/capabilities")
def capabilities(admin: Admin = Depends(Admin.get_current)):
    """What can really identify a device, per protocol (verified against how each protocol authenticates)."""
    return {
        "identification": "x-hwid header on the subscription request (Happ, v2RayTun, Koala Clash, FlClashX, Incy ...)",
        "ip_used_as_identity": False,
        "enforced_at": "subscription delivery",
        "protocols": {
            "vmess": {"device_id": False, "note": "UUID only; a device that never refreshes its subscription keeps working"},
            "vless": {"device_id": False, "note": "UUID only"},
            "trojan": {"device_id": False, "note": "password only"},
            "shadowsocks": {"device_id": False, "note": "password only"},
            "hysteria2": {"device_id": False, "note": "the auth backend receives the password and the client address, no device id"},
        },
        "subscription_clients_without_hwid": "not counted (missing_hwid_policy=allow) or refused (deny)",
    }


@router.get("/device-limit/stats")
def stats(db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    s = service.get_settings()
    own = None if admin.is_sudo else db.query(DBAdmin.id).filter(DBAdmin.username == admin.username).scalar()
    dq = db.query(func.count(UserDevice.id)).join(User, User.id == UserDevice.user_id)
    uq = db.query(User.id)
    if own is not None:
        dq, uq = dq.filter(User.admin_id == own), uq.filter(User.admin_id == own)
    total_devices = dq.scalar() or 0
    blocked = dq.filter(UserDevice.blocked.is_(True)).scalar() or 0
    users_with = (db.query(func.count(func.distinct(UserDevice.user_id))).join(User, User.id == UserDevice.user_id)
                  .filter(User.admin_id == own) if own is not None else
                  db.query(func.count(func.distinct(UserDevice.user_id)))).scalar() or 0
    since24, since7 = datetime.utcnow() - timedelta(hours=24), datetime.utcnow() - timedelta(days=7)
    eq = db.query(func.count(DeviceEvent.id)).filter(DeviceEvent.type == "limit_exceeded")
    if own is not None:
        eq = eq.filter(DeviceEvent.user_id.in_(uq.subquery().select()))
    at_limit = 0
    if s.enabled:
        for uid, lim, alim, glim, cnt in (db.query(User.id, User.device_limit, DBAdmin.device_limit, UserGroup.device_limit, User.device_count)
                                    .outerjoin(DBAdmin, DBAdmin.id == User.admin_id)
                                    .outerjoin(UserGroup, UserGroup.id == User.group_id)
                                    .filter(User.status == UserStatus.active, User.device_count > 0,
                                            *([User.admin_id == own] if own is not None else [])).all()):
            limit, _ = service.effective_limit(lim, alim, s, glim)
            if limit and cnt >= limit:
                at_limit += 1
    return {"enabled": s.enabled, "total_devices": total_devices, "blocked_devices": blocked,
            "users_with_devices": users_with, "users_at_limit": at_limit,
            "limit_exceeded_24h": eq.filter(DeviceEvent.created_at >= since24).scalar() or 0,
            "limit_exceeded_7d": eq.filter(DeviceEvent.created_at >= since7).scalar() or 0}


@router.get("/device-limit/events")
def events(username: Optional[str] = None, type: Optional[str] = None, limit: int = Query(100, ge=1, le=500),
           offset: int = Query(0, ge=0), db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    q = db.query(DeviceEvent)
    if not admin.is_sudo:
        own = db.query(DBAdmin.id).filter(DBAdmin.username == admin.username).scalar()
        q = q.filter(DeviceEvent.user_id.in_(db.query(User.id).filter(User.admin_id == own)))
    if username:
        q = q.filter(DeviceEvent.username == username)
    if type:
        q = q.filter(DeviceEvent.type == type)
    total = q.count()
    rows = q.order_by(DeviceEvent.id.desc()).offset(offset).limit(limit).all()
    return {"total": total, "events": [
        {"id": e.id, "created_at": e.created_at, "type": e.type, "username": e.username, "device_id": e.device_id,
         "actor": e.actor, "ip": e.ip, "detail": e.detail} for e in rows]}


@router.put("/device-limit/admins/{username}")
def set_admin_limit(username: str, body: LimitBody, db: Session = Depends(get_db),
                    admin: Admin = Depends(Admin.check_sudo_admin)):
    dbadmin = crud.get_admin(db, username)
    if not dbadmin:
        raise HTTPException(status_code=404, detail="Admin not found")
    try:
        service.validate_limit_value(body.device_limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    old = dbadmin.device_limit
    dbadmin.device_limit = body.device_limit
    db.commit()
    service.log_event(db, "limit_changed", username=f"admin:{username}", actor=admin.username,
                      detail=f"admin default {old} -> {body.device_limit}")
    return {"username": username, "device_limit": dbadmin.device_limit}


def _scope(db: Session, admin: Admin):
    return None if admin.is_sudo else db.query(DBAdmin.id).filter(DBAdmin.username == admin.username).scalar()


def _overview_query(db: Session, s: DeviceLimitSettings, own, search: Optional[str], status: Optional[str],
                    admin_name: Optional[str], filt: str, group_id: Optional[int] = None):
    """One row per user: counted devices, total, recently active, effective limit and where it comes from."""
    now = datetime.utcnow()
    per = (db.query(UserDevice.user_id.label("uid"), func.count(UserDevice.id).label("total"),
                    func.sum(case((service.counts_towards_limit(service.ip_cutoff(s)), 1), else_=0)).label("counted"),
                    func.sum(case((and_(UserDevice.blocked.is_(False),
                                        UserDevice.last_seen >= now - timedelta(hours=s.active_window_hours)), 1),
                                  else_=0)).label("active"),
                    func.max(UserDevice.last_seen).label("seen"))
           .group_by(UserDevice.user_id).subquery())
    raw = func.coalesce(User.device_limit, UserGroup.device_limit, DBAdmin.device_limit, s.default_limit)
    if s.allow_unlimited:
        eff = case((raw > s.max_limit, s.max_limit), else_=raw)
    else:
        eff = case((raw == 0, s.max_limit), (raw > s.max_limit, s.max_limit), else_=raw)
    source = case((User.device_limit.isnot(None), "user"), (UserGroup.device_limit.isnot(None), "group"),
                  (DBAdmin.device_limit.isnot(None), "admin"), else_="default")
    counted = func.coalesce(per.c.counted, 0)
    q = (db.query(User.id.label("id"), User.username.label("username"), User.status.label("status"),
                  DBAdmin.username.label("admin"), User.device_limit.label("user_limit"), eff.label("eff"),
                  UserGroup.name.label("group_name"), User.group_id.label("group_id"),
                  source.label("source"), counted.label("counted"), func.coalesce(per.c.total, 0).label("total"),
                  func.coalesce(per.c.active, 0).label("active"), per.c.seen.label("seen"))
         .outerjoin(DBAdmin, DBAdmin.id == User.admin_id).outerjoin(UserGroup, UserGroup.id == User.group_id)
         .outerjoin(per, per.c.uid == User.id))
    if group_id is not None:                      # 0 = users without a group
        q = q.filter(User.group_id.is_(None) if group_id == 0 else User.group_id == group_id)
    if own is not None:
        q = q.filter(User.admin_id == own)
    if search:
        q = q.filter(User.username.ilike("%" + search.replace("%", "").replace("_", "\\_") + "%", escape="\\"))
    if status:
        q = q.filter(User.status == status)
    if admin_name:
        q = q.filter(DBAdmin.username == admin_name)
    flt = {"with_devices": func.coalesce(per.c.total, 0) > 0, "no_devices": func.coalesce(per.c.total, 0) == 0,
           "multi": counted > 1, "over": and_(eff > 0, counted > eff), "at_limit": and_(eff > 0, counted == eff),
           "unlimited": eff == 0, "custom": User.device_limit.isnot(None)}.get(filt)
    if flt is not None:
        q = q.filter(flt)
    return q, {"counted": counted, "eff": eff, "seen": per.c.seen}


@router.get("/device-limit/overview")
def overview(search: Optional[str] = Query(None, max_length=64), status: Optional[UserStatus] = None,
             admin_name: Optional[str] = Query(None, alias="admin", max_length=34), filter: OverviewFilter = "all",
             group_id: Optional[int] = Query(None, ge=0),
             sort: Literal["devices", "username", "limit", "seen"] = "devices", desc: bool = True,
             offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
             db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """Every user with the number of devices seen on their subscription (the first-run view), filterable and pageable."""
    s = service.get_settings()
    own = _scope(db, admin)
    q, cols = _overview_query(db, s, own, search, status.value if status else None, admin_name, filter, group_id)
    total = q.order_by(None).count()
    key = {"devices": cols["counted"], "username": User.username, "limit": cols["eff"], "seen": cols["seen"]}[sort]
    q = q.order_by(key.desc() if desc else key.asc(), User.username.asc())
    items = []
    for r in q.offset(offset).limit(limit).all():
        items.append({"username": r.username, "status": r.status.value if hasattr(r.status, "value") else r.status,
                      "admin": r.admin, "group_id": r.group_id, "group": r.group_name, "device_limit": r.user_limit, "effective_limit": int(r.eff or 0),
                      "limit_source": r.source, "devices": int(r.counted or 0), "devices_total": int(r.total or 0),
                      "active": int(r.active or 0), "last_seen": r.seen,
                      "over": bool(r.eff and (r.counted or 0) > r.eff)})
    # summary of the whole scope (not of the current page/filter): what the first-run screen shows
    allq, _ = _overview_query(db, s, own, None, None, None, "all")
    hist = {"0": 0, "1": 0, "2": 0, "3": 0, "4+": 0}
    users = with_dev = devices = over = multi = 0
    for r in allq.all():
        n = int(r.counted or 0)
        users += 1
        devices += n
        with_dev += 1 if int(r.total or 0) else 0
        multi += 1 if n > 1 else 0
        over += 1 if (r.eff and n > r.eff) else 0
        hist["4+" if n >= 4 else str(n)] += 1
    since = datetime.utcnow() - timedelta(hours=24)
    ev = db.query(DeviceEvent.type, func.count(DeviceEvent.id)).filter(DeviceEvent.created_at >= since,
                                                                       DeviceEvent.type.in_(["registered", "removed", "limit_exceeded"]))
    if own is not None:
        ev = ev.filter(DeviceEvent.user_id.in_(db.query(User.id).filter(User.admin_id == own)))
    ev = dict(ev.group_by(DeviceEvent.type).all())
    return {"total": total, "offset": offset, "items": items,
            "summary": {"users": users, "users_with_devices": with_dev, "devices": devices, "multi_device_users": multi,
                        "over_limit_users": over, "histogram": hist, "enabled": s.enabled, "count_by": s.count_by,
                        "default_limit": s.default_limit, "observing": bool(s.enabled and s.default_limit == 0),
                        "joined_24h": int(ev.get("registered", 0)), "left_24h": int(ev.get("removed", 0)),
                        "refused_24h": int(ev.get("limit_exceeded", 0))}}


def _selected_ids(db: Session, s: DeviceLimitSettings, admin: Admin, body: BulkBody) -> List[int]:
    own = _scope(db, admin)
    if body.select_matching:
        q, _ = _overview_query(db, s, own, body.search, body.status.value if body.status else None, body.admin, body.filter, body.group_id)
        return [r.id for r in q.all()]
    q = db.query(User)
    if own is not None:
        q = q.filter(User.admin_id == own)
    if body.usernames:
        q = q.filter(User.username.in_(body.usernames))
    if body.admin:
        q = q.filter(User.admin.has(DBAdmin.username == body.admin))
    if body.status:
        q = q.filter(User.status == body.status)
    if body.group_id is not None:
        q = q.filter(User.group_id.is_(None) if body.group_id == 0 else User.group_id == body.group_id)
    return [u for (u,) in q.with_entities(User.id).all()]


def _disable_user(db: Session, dbuser: User, actor: str, detail: str) -> bool:
    from app import xray
    if dbuser.status in (UserStatus.disabled, UserStatus.expired, UserStatus.limited):
        return False
    crud.update_user_status(db, dbuser, UserStatus.disabled)
    try:
        xray.operations.remove_user(dbuser)
    except Exception:    # the core may be stopped; the status change is what matters (the core reload re-reads it)
        pass
    service.log_event(db, "disabled", user=dbuser, actor=actor, detail=detail)
    return True


@router.post("/device-limit/bulk")
def bulk(body: BulkBody, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """Set (or clear) the device limit of many users at once, optionally stopping the ones that are over it.
    ``dry_run`` returns the same report without changing anything."""
    _admin_allowed(admin)
    s = service.get_settings()
    try:
        if body.action == "set_limit":
            service.validate_limit_value(body.device_limit, s)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if (body.search or body.filter != "all") and not body.select_matching:
        raise HTTPException(status_code=422, detail="search / filter only apply together with select_matching=true")
    if body.select_matching and (body.usernames or body.all_users):
        raise HTTPException(status_code=422, detail="select_matching cannot be combined with usernames / all_users")
    if not (body.usernames or body.all_users or body.admin or body.status or body.select_matching or body.group_id is not None):
        raise HTTPException(status_code=400, detail="Select users (usernames, all_users, admin, status or select_matching)")
    ids = _selected_ids(db, s, admin, body)

    if body.action == "reset_devices":
        if body.dry_run:
            n = sum(db.query(func.count(UserDevice.id)).filter(UserDevice.user_id.in_(ids[i:i + 500])).scalar() or 0
                    for i in range(0, len(ids), 500))
            return {"dry_run": True, "updated": len(ids), "devices_removed": n, "over_count": 0, "over": []}
        removed = 0
        for i in range(0, len(ids), 500):
            removed += db.query(UserDevice).filter(UserDevice.user_id.in_(ids[i:i + 500])).delete(synchronize_session=False)
        db.commit()
        service.log_event(db, "reset", actor=admin.username, username=f"bulk:{len(ids)}",
                          detail=f"{removed} devices of {len(ids)} users removed")
        return {"updated": len(ids), "devices_removed": removed, "device_limit": None, "over_count": 0, "over": []}

    # what would the limit be afterwards, and who is over it?
    new_user_limit = body.device_limit if body.action == "set_limit" else None
    over: List[dict] = []
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        counts = dict(db.query(UserDevice.user_id, func.count(UserDevice.id))
                      .filter(UserDevice.user_id.in_(chunk), service.counts_towards_limit(service.ip_cutoff(s)))
                      .group_by(UserDevice.user_id).all())
        for u in db.query(User).filter(User.id.in_(chunk)).all():
            ul = new_user_limit if body.action == "set_limit" else u.device_limit
            lim, _ = service.effective_limit(ul, u.admin.device_limit if u.admin else None, s, u.group.device_limit if u.group else None)
            n = counts.get(u.id, 0)
            if lim and n > lim:
                over.append({"id": u.id, "username": u.username, "devices": n, "limit": lim})
    report = {"over_count": len(over), "over": [{k: v for k, v in o.items() if k != "id"} for o in over[:100]]}
    if body.dry_run:
        return {"dry_run": True, "updated": len(ids), "device_limit": body.device_limit, **report}

    if body.action == "set_limit":
        for i in range(0, len(ids), 500):
            db.query(User).filter(User.id.in_(ids[i:i + 500])).update({"device_limit": body.device_limit},
                                                                       synchronize_session=False)
        db.commit()
        service.log_event(db, "limit_changed", actor=admin.username, username=f"bulk:{len(ids)}",
                          detail=f"{len(ids)} users -> {body.device_limit if body.device_limit is not None else 'inherit'}")
    stopped = 0
    if body.over_limit_action != "none":
        for o in over:
            u = db.query(User).filter(User.id == o["id"]).first()
            if u is None:
                continue
            if body.over_limit_action == "disable_user":
                stopped += 1 if _disable_user(db, u, admin.username, f"{o['devices']} devices, limit {o['limit']}") else 0
            else:
                devs = [d for d in db.query(UserDevice).filter(UserDevice.user_id == u.id,
                                                               service.counts_towards_limit(service.ip_cutoff(s))).all()]
                devs.sort(key=(lambda d: d.last_seen) if body.keep == "recent" else (lambda d: d.first_seen),
                          reverse=body.keep == "recent")
                for d in devs[o["limit"]:]:
                    d.blocked = True
                    service.log_event(db, "blocked", user=u, device_id=d.id, actor=admin.username,
                                      detail=f"over limit {o['limit']} (bulk)", commit=False)
                    stopped += 1
                db.commit()
    return {"updated": len(ids), "device_limit": body.device_limit, "stopped": stopped, **report}


# ------------------------------------------------------------------ per-user device management (admin)
def _listing(db: Session, dbuser: User) -> dict:
    s = service.get_settings()
    limit, source = service.limit_for(dbuser, s)
    devs = db.query(UserDevice).filter(UserDevice.user_id == dbuser.id).order_by(UserDevice.last_seen.desc()).all()
    return {"enabled": s.enabled, "username": dbuser.username, "device_limit": dbuser.device_limit,
            "effective_limit": limit, "source": source,
            "count": service.count_devices(db, dbuser.id),
            "devices": [service.serialize_device(d, s) for d in devs]}


@router.get("/user/{username}/devices")
def list_devices(dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db)):
    return _listing(db, dbuser)


@router.post("/user/{username}/devices")
def add_device(body: AddDeviceBody, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
               admin: Admin = Depends(Admin.get_current)):
    _admin_allowed(admin)
    try:
        service.add_device_manually(db, dbuser, body.device_id, body.name, admin.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _listing(db, dbuser)


def _get_device(db: Session, dbuser: User, device_id: int) -> UserDevice:
    dev = db.query(UserDevice).filter(UserDevice.id == device_id, UserDevice.user_id == dbuser.id).first()
    if not dev:
        raise HTTPException(status_code=404, detail="Device not found")
    return dev


@router.delete("/user/{username}/devices/{device_id}")
def delete_device(device_id: int, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                  admin: Admin = Depends(Admin.get_current)):
    _admin_allowed(admin)
    dev = _get_device(db, dbuser, device_id)
    name = dev.name
    db.delete(dev)
    db.commit()
    service.log_event(db, "removed", user=dbuser, device_id=device_id, actor=admin.username, detail=name)
    return _listing(db, dbuser)


@router.post("/user/{username}/devices/{device_id}/block")
def block_device(device_id: int, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                 admin: Admin = Depends(Admin.get_current)):
    _admin_allowed(admin)
    dev = _get_device(db, dbuser, device_id)
    dev.blocked = True
    db.commit()
    service.log_event(db, "blocked", user=dbuser, device_id=device_id, actor=admin.username, detail=dev.name)
    return _listing(db, dbuser)


@router.post("/user/{username}/devices/{device_id}/unblock")
def unblock_device(device_id: int, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                   admin: Admin = Depends(Admin.get_current)):
    _admin_allowed(admin)
    dev = _get_device(db, dbuser, device_id)
    limit, _ = service.limit_for(dbuser)
    if limit and service.count_devices(db, dbuser.id) >= limit:
        raise HTTPException(status_code=400, detail="Device limit reached: remove another device first")
    dev.blocked = False
    db.commit()
    service.log_event(db, "unblocked", user=dbuser, device_id=device_id, actor=admin.username, detail=dev.name)
    return _listing(db, dbuser)


@router.post("/user/{username}/devices/batch")
def batch_devices(body: BatchBody, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                  admin: Admin = Depends(Admin.get_current)):
    """Many devices at once. Every item is processed on its own: one bad item never blocks the others."""
    _admin_allowed(admin)
    ok, failed = 0, []
    if body.action == "add":
        if not body.devices:
            raise HTTPException(status_code=400, detail="No devices given")
        seen = set()
        for item in body.devices:
            key = item.device_id.strip()
            if key in seen:
                failed.append({"item": key, "error": "duplicate in the list"})
                continue
            seen.add(key)
            try:
                service.add_device_manually(db, dbuser, key, item.name, admin.username)
                ok += 1
            except ValueError as exc:
                db.rollback()
                failed.append({"item": key, "error": str(exc)})
    else:
        if not body.device_ids:
            raise HTTPException(status_code=400, detail="No devices selected")
        rows = {d.id: d for d in db.query(UserDevice).filter(UserDevice.user_id == dbuser.id,
                                                              UserDevice.id.in_(body.device_ids)).all()}
        limit, _ = service.limit_for(dbuser)
        for did in dict.fromkeys(body.device_ids):
            dev = rows.get(did)
            if dev is None:
                failed.append({"item": str(did), "error": "device not found"})
                continue
            if body.action == "remove":
                name = dev.name
                db.delete(dev)
                db.flush()
                service.log_event(db, "removed", user=dbuser, device_id=did, actor=admin.username, detail=name, commit=False)
            elif body.action == "block":
                dev.blocked = True
                service.log_event(db, "blocked", user=dbuser, device_id=did, actor=admin.username, detail=dev.name, commit=False)
            else:  # unblock: the limit counts only unblocked devices, so unblocking can hit it
                if dev.blocked and limit and service.count_devices(db, dbuser.id) >= limit:
                    failed.append({"item": dev.name or str(did), "error": "device limit reached"})
                    continue
                dev.blocked = False
                db.flush()
                service.log_event(db, "unblocked", user=dbuser, device_id=did, actor=admin.username, detail=dev.name, commit=False)
            ok += 1
        db.commit()
    return {"ok": ok, "failed": failed, **_listing(db, dbuser)}


@router.delete("/user/{username}/devices")
def reset_devices(dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                  admin: Admin = Depends(Admin.get_current)):
    """Remove every device of the user (blocked ones included)."""
    _admin_allowed(admin)
    n = db.query(UserDevice).filter(UserDevice.user_id == dbuser.id).delete(synchronize_session=False)
    db.commit()
    service.log_event(db, "reset", user=dbuser, actor=admin.username, detail=f"{n} devices removed")
    return _listing(db, dbuser)


# ------------------------------------------------------------------ user-facing (authenticated by the subscription token)
def _user_mgmt() -> None:
    s = service.get_settings()
    if not (s.enabled and s.user_management_enabled):
        raise HTTPException(status_code=404, detail="Not Found")


@sub_router.get("/{token}/devices")
def my_devices(request: Request, dbuser: User = Depends(get_validated_sub), db: Session = Depends(get_db)):
    _user_mgmt()
    s = service.get_settings()
    limit, _ = service.limit_for(dbuser, s)
    devs = db.query(UserDevice).filter(UserDevice.user_id == dbuser.id).order_by(UserDevice.last_seen.desc()).all()
    return {"limit": limit, "count": service.count_devices(db, dbuser.id),
            # a user only sees their own devices; the stored hash / ip of other accounts never leave the server
            "devices": [{k: v for k, v in service.serialize_device(d, s).items() if k != "last_ip"} for d in devs]}


@sub_router.delete("/{token}/devices/{device_id}")
def remove_my_device(request: Request, device_id: int, dbuser: User = Depends(get_validated_sub),
                     db: Session = Depends(get_db)):
    _user_mgmt()
    dev = db.query(UserDevice).filter(UserDevice.id == device_id, UserDevice.user_id == dbuser.id).first()
    if not dev:
        raise HTTPException(status_code=404, detail="Device not found")
    if dev.blocked:
        raise HTTPException(status_code=403, detail="A blocked device can only be removed by an administrator")
    name = dev.name
    db.delete(dev)
    db.commit()
    service.log_event(db, "removed", user=dbuser, device_id=device_id, actor="user", ip=client_ip(request), detail=name)
    return {"removed": device_id}
