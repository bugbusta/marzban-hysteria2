"""Google API section: settings (panel <-> Telegram bot), bot status, user index for the bot, mirror of the bot's database,
and the access policy (active-time timer + hour/day schedule) of users and groups.

Who may do what
  * settings, secrets, mirror, heartbeat, group policy: sudo admins (the bot logs in as one)
  * a user's own access policy: the admin that owns the user (or any sudo admin), like every other /api/user/{username}/... route
"""
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.db import get_db
from app.db.models import AccessEvent, GoogleApiMirror, GroupAccessPolicy, User, UserAccessPolicy, UserGroup
from app.db.models import Admin as DBAdmin
from app.dependencies import get_validated_user
from app.google_api import CAPABILITIES, access
from app.google_api import settings as gs
from app.models.admin import Admin
from app.models.user import UserStatus

router = APIRouter(tags=["Google API"], prefix="/api", responses={401: {"description": "Unauthorized"}})


def _bad(exc: Exception) -> HTTPException:
    msg = exc.errors()[0]["msg"] if hasattr(exc, "errors") and exc.errors() else str(exc)
    loc = ".".join(str(x) for x in exc.errors()[0].get("loc", ())) if hasattr(exc, "errors") and exc.errors() else ""
    return HTTPException(422, f"{loc}: {msg.replace('Value error, ', '')}" if loc else msg.replace("Value error, ", ""))


# ====================================================================== settings
@router.get("/google-api/status")
def status(db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    s, rev, init = gs.load()
    hb = gs.load_heartbeat()
    online = None
    if hb and hb.get("seen_at"):
        try:
            online = (datetime.utcnow() - datetime.fromisoformat(hb["seen_at"])).total_seconds() < max(180, s.update_interval_minutes * 60 * 2)
        except ValueError:
            online = None
    return {
        "capabilities": CAPABILITIES, "enabled": s.enabled, "revision": rev, "initialized": init,
        "bot_configured": bool(s.bot_token and s.admin_ids), "bot_online": online, "heartbeat": hb,
        "mirror": {k: n for k, n in db.query(GoogleApiMirror.kind, func.count(GoogleApiMirror.id)).group_by(GoogleApiMirror.kind).all()},
        "access": {"users_with_policy": db.query(func.count(UserAccessPolicy.user_id)).scalar() or 0,
                   "stopped_by_engine": db.query(func.count(UserAccessPolicy.user_id)).filter(
                       UserAccessPolicy.auto_disabled_reason.isnot(None)).scalar() or 0},
    }


@router.get("/google-api/revision")
def get_revision(admin: Admin = Depends(Admin.check_sudo_admin)):
    s, rev, init = gs.load()
    return {"revision": rev, "enabled": s.enabled, "initialized": init}


@router.get("/google-api/settings")
def get_settings(reveal: bool = False, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Secrets are masked unless ``reveal=true`` (the bot needs them; the dashboard never asks)."""
    s, rev, init = gs.load(fresh=True)
    return {"revision": rev, "initialized": init, "settings": s.model_dump() if reveal else gs.masked(s)}


@router.put("/google-api/settings")
def put_settings(patch: Dict[str, Any] = Body(...), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Patch: only the keys you send change. A masked secret (********) or null keeps the stored value."""
    try:
        s, rev, changed = gs.save_patch(patch, actor=admin.username)
    except ValueError as exc:
        raise _bad(exc)
    return {"revision": rev, "changed": [c for c in changed if c not in gs.SECRET_FIELDS] + [f"{c}" for c in changed if c in gs.SECRET_FIELDS],
            "settings": gs.masked(s)}


class HeartbeatBody(BaseModel):
    version: Optional[str] = Field(None, max_length=32)
    host: Optional[str] = Field(None, max_length=64)
    last_sync_at: Optional[str] = Field(None, max_length=40)
    last_sync_added: Optional[int] = None
    last_sync_updated: Optional[int] = None
    last_sync_removed: Optional[int] = None
    last_sync_failed: Optional[int] = None
    total_users: Optional[int] = None
    db_path: Optional[str] = Field(None, max_length=255)
    db_users: Optional[int] = None
    gdrive_ok: Optional[bool] = None
    gdrive_error: Optional[str] = Field(None, max_length=300)
    marzban_ok: Optional[bool] = None
    paused: Optional[bool] = None
    panel_features: Optional[Dict[str, Any]] = None


@router.post("/google-api/heartbeat")
def heartbeat(body: HeartbeatBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    gs.save_heartbeat(body.model_dump(exclude_none=True))
    s, rev, init = gs.load()
    return {"revision": rev, "enabled": s.enabled}


# ====================================================================== what the bot needs from the panel
@router.get("/google-api/users-index")
def users_index(offset: int = Query(0, ge=0), limit: int = Query(2000, ge=1, le=5000),
                db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Light listing WITH user ids. The bot follows a user by id, so a rename done anywhere (panel, bot, API) keeps the
    Drive file and its link instead of looking like 'one user deleted, another created'."""
    rows = (db.query(User.id, User.username, User.status, User.expire, User.data_limit, User.used_traffic, User.group_id,
                     User.online_at, User.created_at, User.edit_at)
            .order_by(User.id).offset(offset).limit(limit).all())
    total = db.query(func.count(User.id)).scalar() or 0
    return {"total": total, "offset": offset, "users": [
        {"id": r[0], "username": r[1], "status": getattr(r[2], "value", r[2]), "expire": r[3], "data_limit": r[4],
         "used_traffic": r[5], "group_id": r[6], "online_at": r[7].isoformat() if r[7] else None,
         "created_at": r[8].isoformat() if r[8] else None} for r in rows]}


@router.get("/google-api/happ-lines")
def happ_lines_all(db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Happ lines for EVERY user in one call (what the bot puts at the top of the Drive files); empty when Happ is not configured."""
    from app.google_api import drive_lines
    s = gs.get()
    return {"active": bool(drive_lines.happ.active() and s.include_happ_headers), "branding": s.include_happ_branding,
            "usage": s.include_usage_info,
            "users": drive_lines.lines_for_all(db, s.include_happ_branding, s.include_happ_headers)}


@router.get("/google-api/happ-lines/{username}")
def happ_lines(username: str, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    from app.db import crud
    from app.google_api import drive_lines
    dbuser = crud.get_user(db, username)
    if not dbuser:
        raise HTTPException(404, "User not found")
    return {"username": dbuser.username, "lines": drive_lines.lines_for_user(dbuser, gs.get().include_happ_branding,
                                                                                   gs.get().include_happ_headers)}


@router.post("/google-api/refresh")
def request_refresh(reason: str = Query("manual", max_length=40), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Ask the bot to rewrite the Drive files now (the Happ dialog calls this after it saved)."""
    gs.touch_refresh(reason)
    return {"requested": True, "revision": gs.revision()}


@router.get("/google-api/poll")
async def poll(rev: int = Query(0, ge=0), feed: int = Query(0, ge=0), ev: int = Query(0, ge=0), boot: str = Query(""),
               wait: int = Query(0, ge=0, le=30), admin: Admin = Depends(Admin.check_sudo_admin)):
    """What changed since the bot last asked: settings revision, user/host/core changes (the 'smart sync' feed) and new
    access events. With ``wait`` it is a LONG poll: the request is held (no database, no thread) until something changes or
    ``wait`` seconds pass, so an idle system costs one request per ~25 s instead of one every 15 s, and changes still
    arrive at once."""
    import asyncio
    import time as _t
    from app.google_api import feed as fd
    deadline = _t.monotonic() + wait
    while True:
        s, revision, _init = gs.load()
        seq, ev_hint = fd.current()
        changed = boot != fd.BOOT_ID or revision != rev or ev_hint != ev or seq != feed
        if changed or _t.monotonic() >= deadline:
            break
        await asyncio.sleep(0.5)
    out: Dict[str, Any] = {"boot": fd.BOOT_ID, "revision": revision, "enabled": s.enabled, "seq": seq, "ev": ev_hint,
                           "settings_changed": revision != rev, "events_changed": ev_hint != ev,
                           "reset": boot != fd.BOOT_ID, "all": False, "deleted": False, "usernames": []}
    if boot != fd.BOOT_ID:
        return out                                       # panel restarted (or first call): the bot does one full pass
    ch = fd.read(feed)
    out.update(reset=ch["reset"], all=ch["all"], deleted=ch["deleted"])
    if ch["user_ids"] and not ch["all"]:
        from app.db import GetDB
        with GetDB() as db:
            rows = db.query(User.username).filter(User.id.in_(ch["user_ids"])).all()
        out["usernames"] = [r[0] for r in rows]
    return out


@router.get("/google-api/happ-preset")
def get_happ_preset(admin: Admin = Depends(Admin.get_current)):
    """The last values applied with the Happ bulk dialog: the dialog opens pre-filled with them instead of empty."""
    from app.db import GetDB
    from app.db.models import PanelSetting
    with GetDB() as db:
        row = db.get(PanelSetting, "happ_bulk_preset")
        return {"preset": dict(row.value) if row and row.value else None}


@router.put("/google-api/happ-preset")
def put_happ_preset(preset: Dict[str, Any] = Body(...), admin: Admin = Depends(Admin.check_sudo_admin)):
    from app.db import GetDB
    from app.db.models import PanelSetting
    clean = {}
    for k in ("title", "announce", "support_url", "web_page_url", "update_interval", "happ_lines"):
        v = preset.get(k)
        if isinstance(v, dict) and v.get("mode") in ("keep", "inherit", "hide", "custom"):
            clean[k] = {"mode": v["mode"], "text": str(v.get("text", ""))[:4000]}
    with GetDB() as db:
        row = db.get(PanelSetting, "happ_bulk_preset")
        if row is None:
            db.add(PanelSetting(key="happ_bulk_preset", value=clean))
        else:
            row.value = clean
        db.commit()
    return {"saved": True}


# ====================================================================== mirror of the bot's database
class MirrorItem(BaseModel):
    key: str = Field(..., min_length=1, max_length=128)
    user_id: Optional[int] = None
    data: Dict[str, Any]


class MirrorBody(BaseModel):
    items: List[MirrorItem] = Field(..., max_length=20000)
    replace: bool = False          # true: this is the FULL list, rows not in it are removed


KINDS = ("drive_link", "custom_link")


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise HTTPException(404, f"unknown mirror kind (use one of: {', '.join(KINDS)})")
    return kind


@router.put("/google-api/mirror/{kind}")
def mirror_put(kind: str, body: MirrorBody, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    kind = _kind(kind)
    existing = {r.key: r for r in db.query(GoogleApiMirror).filter(GoogleApiMirror.kind == kind).all()}
    added = updated = removed = 0
    keys = set()
    for it in body.items:
        keys.add(it.key)
        row = existing.get(it.key)
        if row is None:
            db.add(GoogleApiMirror(kind=kind, key=it.key, user_id=it.user_id, data=it.data))
            added += 1
        elif row.data != it.data or row.user_id != it.user_id:
            row.data, row.user_id = it.data, it.user_id
            updated += 1
    if body.replace and body.items:     # an empty "full list" is refused: a bot with an empty/new database must never wipe the mirror
        for k, row in existing.items():
            if k not in keys:
                db.delete(row)
                removed += 1
    db.commit()
    return {"added": added, "updated": updated, "removed": removed}


@router.delete("/google-api/mirror/{kind}/{key}")
def mirror_delete(kind: str, key: str, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    n = db.query(GoogleApiMirror).filter(GoogleApiMirror.kind == _kind(kind), GoogleApiMirror.key == key).delete()
    db.commit()
    return {"removed": n}


@router.get("/google-api/mirror/{kind}")
def mirror_get(kind: str, offset: int = Query(0, ge=0), limit: int = Query(5000, ge=1, le=20000),
               db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    kind = _kind(kind)
    q = db.query(GoogleApiMirror).filter(GoogleApiMirror.kind == kind)
    return {"total": q.count(), "items": [{"key": r.key, "user_id": r.user_id, "data": r.data,
                                           "updated_at": r.updated_at.isoformat() if r.updated_at else None}
                                          for r in q.order_by(GoogleApiMirror.id).offset(offset).limit(limit).all()]}


# ====================================================================== access policy
class ScheduleRule(BaseModel):
    days: List[int] = Field(default_factory=lambda: list(range(7)))
    start: str = "00:00"
    end: str = "24:00"


class ScheduleBody(BaseModel):
    enabled: bool = True
    tz: str = ""
    rules: List[ScheduleRule] = Field(default_factory=list)


class PolicyBody(BaseModel):
    """Every field you send changes; a field you leave out stays; an explicit null = inherit (user from group, group from nothing).
    timer_limit_seconds 0 = no limit (overrides the group)."""
    timer_limit_seconds: Optional[int] = Field(None, ge=0, le=access.MAX_TIMER_SECONDS)
    timer_reset: Optional[Literal["none", "daily", "weekly", "monthly"]] = None
    schedule: Optional[ScheduleBody] = None


def _apply_policy(row, body: PolicyBody) -> None:
    sent = body.model_fields_set
    if "timer_limit_seconds" in sent:
        row.timer_limit_seconds = body.timer_limit_seconds
    if "timer_reset" in sent:
        row.timer_reset = body.timer_reset
    if "schedule" in sent:
        try:
            row.schedule = access.validate_schedule(body.schedule.model_dump() if body.schedule is not None else None)
        except ValueError as exc:
            raise HTTPException(422, str(exc))


def _view(db: Session, dbuser: User) -> dict:
    own = db.get(UserAccessPolicy, dbuser.id)
    if own is not None and not access.same_user(own.user_created_at, dbuser.created_at):
        own = None
    grp = db.get(GroupAccessPolicy, dbuser.group_id) if dbuser.group_id else None
    v = access.state_view(own, grp, getattr(dbuser.status, "value", dbuser.status))
    v["username"] = dbuser.username
    v["policy"] = {"timer_limit_seconds": own.timer_limit_seconds if own else None,
                   "timer_reset": own.timer_reset if own else None,
                   "schedule": own.schedule if own else None}
    v["group"] = {"id": dbuser.group_id, "name": dbuser.group.name if dbuser.group_id and dbuser.group else None,
                  "policy": {"timer_limit_seconds": grp.timer_limit_seconds, "timer_reset": grp.timer_reset,
                             "schedule": grp.schedule} if grp else None}
    return v


def _drop(db: Session, row) -> None:
    if row in db.new:
        db.expunge(row)
    else:
        db.delete(row)


def _own_row(db: Session, dbuser: User) -> UserAccessPolicy:
    row = db.get(UserAccessPolicy, dbuser.id)
    if row is not None and not access.same_user(row.user_created_at, dbuser.created_at):
        db.delete(row)
        db.flush()
        row = None
    if row is None:
        row = UserAccessPolicy(user_id=dbuser.id, user_created_at=dbuser.created_at, timer_used_seconds=0,
                               timer_seen_at=dbuser.online_at)
        db.add(row)
    return row


def _settle(db: Session, dbuser: User, actor: str, what: str) -> None:
    access.invalidate()
    """Make a change take effect NOW instead of at the next engine pass."""
    access.log_event(db, "policy_changed", dbuser.id, dbuser.username, what, actor)
    db.commit()
    access.run(ids=[dbuser.id])
    db.expire_all()


@router.get("/user/{username}/access")
def get_access(dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db)):
    return _view(db, dbuser)


@router.put("/user/{username}/access")
def put_access(body: PolicyBody, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
               admin: Admin = Depends(Admin.get_current)):
    row = _own_row(db, dbuser)
    _apply_policy(row, body)
    if row.timer_limit_seconds is None and row.timer_reset is None and row.schedule is None and not row.timer_used_seconds \
            and not row.auto_disabled_reason:
        _drop(db, row)               # nothing left to remember
    _settle(db, dbuser, admin.username, "policy updated")
    return _view(db, dbuser)


class TimerBody(BaseModel):
    action: Literal["reset", "add", "set"]
    seconds: int = Field(0, ge=0, le=access.MAX_TIMER_SECONDS)


@router.post("/user/{username}/access/timer")
def timer_action(body: TimerBody, dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                 admin: Admin = Depends(Admin.get_current)):
    """reset: used time back to 0 · add: grant ``seconds`` more (reduces the used time) · set: used time = ``seconds``."""
    row = _own_row(db, dbuser)
    used = int(row.timer_used_seconds or 0)
    if body.action == "reset":
        row.timer_used_seconds = 0
    elif body.action == "add":
        row.timer_used_seconds = max(0, used - body.seconds)
    else:
        row.timer_used_seconds = body.seconds
    e = access.effective_policy(row, db.get(GroupAccessPolicy, dbuser.group_id) if dbuser.group_id else None)
    row.timer_period = access.period_id(e.timer_reset, datetime.utcnow(), access.policy_tz(e))
    _settle(db, dbuser, admin.username, f"timer {body.action} {body.seconds}s")
    return _view(db, dbuser)


@router.delete("/user/{username}/access")
def delete_access(dbuser: User = Depends(get_validated_user), db: Session = Depends(get_db),
                  admin: Admin = Depends(Admin.get_current)):
    """Remove the user's own policy (the group's policy, if any, applies again). A user the engine had stopped is started."""
    row = db.get(UserAccessPolicy, dbuser.id)
    if row is not None:
        row.timer_limit_seconds = row.timer_reset = row.schedule = None
        row.timer_used_seconds = 0
        db.commit()
        access.run(ids=[dbuser.id])
        db.expire_all()
        row = db.get(UserAccessPolicy, dbuser.id)
        if row is not None and not row.auto_disabled_reason:
            _drop(db, row)
        access.log_event(db, "policy_removed", dbuser.id, dbuser.username, "", admin.username)
        db.commit()
    return _view(db, dbuser)


# ---- groups
def _group(db: Session, gid: int) -> UserGroup:
    g = db.get(UserGroup, gid)
    if g is None:
        raise HTTPException(404, "Group not found")
    return g


def _group_view(db: Session, g: UserGroup) -> dict:
    p = db.get(GroupAccessPolicy, g.id)
    return {"group_id": g.id, "name": g.name,
            "policy": {"timer_limit_seconds": p.timer_limit_seconds if p else None,
                       "timer_reset": p.timer_reset if p else None, "schedule": p.schedule if p else None}}


@router.get("/groups/{group_id}/access")
def get_group_access(group_id: int, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    return _group_view(db, _group(db, group_id))


@router.put("/groups/{group_id}/access")
def put_group_access(group_id: int, body: PolicyBody, db: Session = Depends(get_db),
                     admin: Admin = Depends(Admin.check_sudo_admin)):
    g = _group(db, group_id)
    row = db.get(GroupAccessPolicy, g.id)
    if row is None:
        row = GroupAccessPolicy(group_id=g.id)
        db.add(row)
    _apply_policy(row, body)
    if row.timer_limit_seconds is None and row.timer_reset is None and row.schedule is None:
        _drop(db, row)
    access.log_event(db, "group_policy", None, None, f"group {g.name}", admin.username)
    db.commit()
    access.invalidate()
    ids = [i for (i,) in db.query(User.id).filter(User.group_id == g.id).all()]
    for i in range(0, len(ids), 500):
        access.run(ids=ids[i:i + 500])
    return _group_view(db, g)


# ---- overview / events / bulk
@router.get("/google-api/access/overview")
def access_overview(search: Optional[str] = Query(None, max_length=64), only_active: bool = False,
                    offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
                    db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """Users that have a policy of their own, or whose group has one."""
    gids = [g for (g,) in db.query(GroupAccessPolicy.group_id).filter(
        or_(GroupAccessPolicy.timer_limit_seconds.isnot(None), GroupAccessPolicy.schedule.isnot(None))).all()]
    uids = [u for (u,) in db.query(UserAccessPolicy.user_id).all()]
    conds = []
    if uids:
        conds.append(User.id.in_(uids))
    if gids:
        conds.append(User.group_id.in_(gids))
    if not conds:
        return {"total": 0, "users": []}
    q = db.query(User).filter(or_(*conds))
    if not admin.is_sudo:
        q = q.filter(User.admin.has(DBAdmin.username == admin.username))
    if search:
        q = q.filter(User.username.icontains(search, autoescape=True))
    if only_active:
        q = q.filter(User.id.in_([u for (u,) in db.query(UserAccessPolicy.user_id).filter(
            UserAccessPolicy.auto_disabled_reason.isnot(None)).all()] or [-1]))
    total = q.count()
    out = []
    for u in q.order_by(User.username).offset(offset).limit(limit).all():
        v = _view(db, u)
        out.append({"username": u.username, "status": v["state"]["status"], "group": v["group"]["name"],
                    "timer_limit_seconds": v["effective"]["timer_limit_seconds"], "timer_reset": v["effective"]["timer_reset"],
                    "timer_used_seconds": v["state"]["timer_used_seconds"],
                    "timer_remaining_seconds": v["state"]["timer_remaining_seconds"],
                    "schedule": v["effective"]["schedule"], "schedule_allowed_now": v["state"]["schedule_allowed_now"],
                    "auto_disabled_reason": v["state"]["auto_disabled_reason"]})
    return {"total": total, "users": out}


@router.get("/google-api/access/events")
def access_events(since_id: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=500), username: Optional[str] = None,
                  db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    q = db.query(AccessEvent).filter(AccessEvent.id > since_id)
    if username:
        q = q.filter(AccessEvent.username == username)
    rows = q.order_by(AccessEvent.id).limit(limit).all() if since_id else \
        list(reversed(q.order_by(AccessEvent.id.desc()).limit(limit).all()))
    last = db.query(func.max(AccessEvent.id)).scalar() or 0
    return {"last_id": last, "events": [{"id": r.id, "type": r.type, "username": r.username, "detail": r.detail,
                                         "actor": r.actor, "created_at": r.created_at.isoformat() + "Z"} for r in rows]}


class BulkPolicyBody(PolicyBody):
    usernames: Optional[List[str]] = Field(None, max_length=5000)
    group_id: Optional[int] = Field(None, ge=0)          # 0 = users without a group
    reset_timer: bool = False
    clear: bool = False                                   # remove the users' own policy


@router.post("/google-api/access/bulk")
def access_bulk(body: BulkPolicyBody, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    if not body.usernames and body.group_id is None:
        raise HTTPException(422, "select users: usernames or group_id")
    q = db.query(User)
    if not admin.is_sudo:
        q = q.filter(User.admin.has(DBAdmin.username == admin.username))
    if body.usernames:
        q = q.filter(User.username.in_(body.usernames))
    if body.group_id is not None:
        q = q.filter(User.group_id.is_(None) if body.group_id == 0 else User.group_id == body.group_id)
    users = q.all()
    n = 0
    for u in users:
        row = _own_row(db, u)
        if body.clear:
            row.timer_limit_seconds = row.timer_reset = row.schedule = None
        else:
            _apply_policy(row, body)
        if body.reset_timer:
            row.timer_used_seconds = 0
        n += 1
    access.log_event(db, "policy_bulk", None, None, f"{n} users", admin.username)
    db.commit()
    ids = [u.id for u in users]
    for i in range(0, len(ids), 500):
        access.run(ids=ids[i:i + 500])
    return {"updated": n}


# ---------------------------------------------------------------- hosts: the bot's "send an IP, hosts follow" feature
import ipaddress as _ip
import re as _re

_HOSTNAME = _re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")


def _clean_address(value: str) -> str:
    v = (value or "").strip().strip("[]")
    try:
        return str(_ip.ip_address(v))
    except ValueError:
        pass
    if _HOSTNAME.match(v) and "." in v and not _re.fullmatch(r"[\d.]+", v):
        return v.lower()
    raise HTTPException(status_code=422, detail="address must be an IPv4/IPv6 address or a domain name")


class HostAddressBody(BaseModel):
    keys: List[str] = Field(..., min_length=1, max_length=200)
    address: str


@router.get("/google-api/hosts")
def list_hosts(db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Flat list of every host the bot may re-address: Marzban (xray) hosts as ``x:<id>``, Hysteria 2 hosts as ``h:<id>``."""
    from app.db.models import ProxyHost as DBHost
    out = []
    for h in db.query(DBHost).order_by(DBHost.id).all():
        out.append({"key": f"x:{h.id}", "kind": "xray", "remark": h.remark, "address": h.address,
                    "tag": getattr(h, "inbound_tag", None) or "", "disabled": bool(h.is_disabled)})
    try:
        from app.hysteria2 import store as h2store
        for h in h2store.load_settings().hosts:
            out.append({"key": f"h:{h.id}", "kind": "hysteria2", "remark": h.remark, "address": h.address,
                        "tag": "Hysteria2", "disabled": bool(h.is_disabled)})
    except Exception:
        pass
    return {"hosts": out}


@router.post("/google-api/hosts/address")
def set_host_address(body: HostAddressBody, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Change only the ``address`` of the chosen hosts (everything else stays). Result lists what changed / failed per host."""
    address = _clean_address(body.address)
    from app.db.models import ProxyHost as DBHost
    changed, failed, same = [], [], []
    xkeys = [k for k in body.keys if k.startswith("x:")]
    hkeys = [k for k in body.keys if k.startswith("h:")]
    if xkeys:
        ids = []
        for k in xkeys:
            try:
                ids.append(int(k[2:]))
            except ValueError:
                failed.append({"key": k, "error": "bad key"})
        rows = {h.id: h for h in db.query(DBHost).filter(DBHost.id.in_(ids)).all()} if ids else {}
        dirty = False
        for i in ids:
            h = rows.get(i)
            if h is None:
                failed.append({"key": f"x:{i}", "error": "not found"})
            elif h.address == address:
                same.append(f"x:{i}")
            else:
                h.address = address
                changed.append(f"x:{i}")
                dirty = True
        if dirty:
            db.commit()
            from app import xray
            xray.hosts.update()
    if hkeys:
        from app.hysteria2 import store as h2store
        from app.routers import hysteria2 as h2r
        view = h2r._hosts_view()["hosts"]
        want = {k[2:] for k in hkeys}
        known = {h["id"] for h in view}
        for miss in want - known:
            failed.append({"key": f"h:{miss}", "error": "not found"})
        mod = False
        for h in view:
            if h["id"] in want:
                if (h.get("address") or "").lower() == address.lower():
                    same.append(f"h:{h['id']}")
                else:
                    h["address"] = address
                    changed.append(f"h:{h['id']}")
                    mod = True
        if mod:
            try:
                h2r.put_hosts(h2r.HostsBody(hosts=view, force_acme=True), admin)
            except HTTPException as exc:
                failed.extend({"key": k, "error": str(exc.detail)[:200]} for k in changed if k.startswith("h:"))
                changed = [k for k in changed if not k.startswith("h:")]
    return {"address": address, "changed": changed, "same": same, "failed": failed}


@router.get("/google-api/memory")
def memory_status(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Live memory of the panel process against its budget (for the System section)."""
    from app.utils import membudget
    return membudget.status()


@router.post("/google-api/memory/relieve")
def memory_relieve(admin: Admin = Depends(Admin.check_sudo_admin)):
    from app.utils import membudget
    freed = membudget.relieve(force=True)
    return {"freed_mb": round(freed, 1), **membudget.status()}
