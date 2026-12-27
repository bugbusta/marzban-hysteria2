"""User groups: shared device limit, protocols and subscription branding; bulk assignment and bulk protocol changes."""
from typing import List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func
from sqlalchemy.orm import selectinload

from app.db import Session, get_db
from app.db.models import Admin as DBAdmin
from app.db.models import Proxy, User, UserGroup
from app.groups import service
from app.models.admin import Admin
from app.models.user import UserStatus

router = APIRouter(tags=["Group"], prefix="/api/groups", responses={401: {"description": "Unauthorized"}})

CHUNK = 200


class GroupBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    description: Optional[str] = Field(None, max_length=255)
    device_limit: Optional[int] = Field(None, ge=0, le=1000)      # null = inherit; 0 = unlimited
    protocols: Optional[List[str]] = None                          # null = the group does not manage protocols
    branding: Optional[service.Branding] = None

    @field_validator("name")
    @classmethod
    def _name(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("name must not be empty")
        return v

    @field_validator("protocols")
    @classmethod
    def _protocols(cls, v):
        return None if v is None else [p.value for p in service.parse_protocols(v)]


class Selection(BaseModel):
    usernames: Optional[List[str]] = Field(None, max_length=5000)
    all_users: bool = False
    admin: Optional[str] = None
    status: Optional[UserStatus] = None
    group_id: Optional[int] = Field(None, ge=0)     # members of this group (0 = users without a group)
    select_matching: bool = False
    search: Optional[str] = Field(None, max_length=64)

    def check(self):
        if not (self.usernames or self.all_users or self.admin or self.status or self.select_matching
                or self.group_id is not None):
            raise HTTPException(422, "select users: usernames, group_id, admin, status, select_matching or all_users=true")
        if self.usernames and (self.all_users or self.select_matching):
            raise HTTPException(422, "ambiguous selection: use either usernames or a filter")


class AssignBody(Selection):
    target_group_id: Optional[int] = Field(None, ge=1)    # null = remove from any group
    apply_protocols: bool = True                          # make members match the target group's protocol list
    clear_user_limits: bool = False                       # drop members' personal device limits so the group's limit applies
    dry_run: bool = False


class ProtocolsBody(Selection):
    """add / remove / set use ``protocols``; "change" adds and removes several protocols in ONE step (add + remove lists)."""
    action: Literal["add", "remove", "set", "change"]
    protocols: List[str] = Field(default_factory=list, max_length=8)
    add: List[str] = Field(default_factory=list, max_length=8)
    remove: List[str] = Field(default_factory=list, max_length=8)
    dry_run: bool = False


class ApplyBody(BaseModel):
    dry_run: bool = False


def _sudo_only(admin: Admin):
    if not admin.is_sudo:
        raise HTTPException(403, "only sudo admins can manage groups")


def _group(db: Session, gid: int) -> UserGroup:
    g = db.get(UserGroup, gid)
    if g is None:
        raise HTTPException(404, "group not found")
    return g


def _out(g: UserGroup, members: int) -> dict:
    return {"id": g.id, "name": g.name, "description": g.description, "device_limit": g.device_limit,
            "protocols": g.protocols, "branding": service.Branding(**(g.branding or {})).model_dump(),
            "members": members, "created_at": g.created_at}


def _ids(db: Session, admin: Admin, sel: Selection) -> List[int]:
    from app.routers.device_limit import BulkBody, _selected_ids
    from app.device_limit import service as ds
    sel.check()
    fields = {k: getattr(sel, k) for k in Selection.model_fields}
    body = BulkBody(**fields)
    return _selected_ids(db, ds.get_settings(), admin, body)


def _users(db: Session, ids: List[int]):
    return (db.query(User).options(selectinload(User.proxies), selectinload(User.group))
            .filter(User.id.in_(ids)).all())


# ------------------------------------------------------------------ CRUD
@router.get("")
def list_groups(db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    counts = dict(db.query(User.group_id, func.count(User.id)).group_by(User.group_id).all())
    out = [_out(g, counts.get(g.id, 0)) for g in db.query(UserGroup).order_by(UserGroup.name).all()]
    return {"groups": out, "ungrouped": counts.get(None, 0), "template_variables": service.TEMPLATE_VARIABLES}


@router.post("", status_code=201)
def create_group(body: GroupBody, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    if db.query(UserGroup.id).filter(func.lower(UserGroup.name) == body.name.lower()).first():
        raise HTTPException(409, "a group with this name already exists")
    g = UserGroup(name=body.name, description=body.description, device_limit=body.device_limit,
                  protocols=body.protocols, branding=body.branding.model_dump() if body.branding else None)
    db.add(g)
    db.commit()
    return _out(g, 0)


@router.put("/{group_id}")
def update_group(group_id: int, body: GroupBody, db: Session = Depends(get_db),
                 admin: Admin = Depends(Admin.check_sudo_admin)):
    g = _group(db, group_id)
    clash = db.query(UserGroup.id).filter(func.lower(UserGroup.name) == body.name.lower(), UserGroup.id != g.id).first()
    if clash:
        raise HTTPException(409, "a group with this name already exists")
    g.name, g.description, g.device_limit, g.protocols = body.name, body.description, body.device_limit, body.protocols
    g.branding = body.branding.model_dump() if body.branding else None
    db.commit()
    from app.google_api import settings as gs
    gs.touch_refresh("happ-group")
    return _out(g, db.query(func.count(User.id)).filter(User.group_id == g.id).scalar() or 0)


@router.delete("/{group_id}")
def delete_group(group_id: int, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    g = _group(db, group_id)
    n = db.query(User).filter(User.group_id == g.id).update({User.group_id: None}, synchronize_session=False)
    db.delete(g)
    db.commit()
    return {"deleted": group_id, "members_released": n}


# ------------------------------------------------------------------ assignment and protocols
def available_protocols() -> List[service.ProxyTypes]:
    """Protocols this server can really serve: an Xray inbound exists, or Hysteria 2 is part of this panel."""
    from app import xray
    from config import HYSTERIA2_ENABLED
    return [p for p in service.ProxyTypes
            if (HYSTERIA2_ENABLED if p == service.ProxyTypes.Hysteria2 else xray.config.inbounds_by_protocol.get(p))]


def _require_available(add) -> None:
    missing = [p.value for p in add if p not in available_protocols()]
    if missing:
        raise HTTPException(422, "no inbound for: " + ", ".join(missing) + " (add one in the core settings first)")


def _apply(db: Session, users, add, remove, dry: bool, bg: BackgroundTasks) -> dict:
    """One decision per user, saved in chunks. The running cores are updated after the answer was sent: with thousands of
    users that part takes a while and must neither block the request nor hold the database."""
    changed, skipped, errors, ids, pending = [], [], [], [], 0
    for u in users:
        have = {p.type for p in u.proxies}
        add_l = [t for t in add if t not in have]
        rem_l = [t for t in remove if t in have]
        if not add_l and not rem_l:
            skipped.append(u.username)
            continue
        if not (have | set(add_l)) - set(rem_l):
            errors.append({"username": u.username, "error": "would leave the user without any protocol"})
            continue
        changed.append({"username": u.username, "added": [t.value for t in add_l], "removed": [t.value for t in rem_l]})
        if not dry:
            service.sync_protocols(db, u, add_l, rem_l)
            ids.append(u.id)
            pending += 1
            if pending >= CHUNK:
                db.commit()
                pending = 0
    if pending:
        db.commit()
    if ids:
        bg.add_task(service.push_ids_to_cores, ids)
    return {"changed": len(changed), "unchanged": len(skipped), "errors": errors[:200], "failed": len(errors),
            "sample": changed[:50], "dry_run": dry}


@router.post("/assign")
def assign(body: AssignBody, bg: BackgroundTasks, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """Move the selected users into a group (or out of any group with target_group_id=null)."""
    grp = _group(db, body.target_group_id) if body.target_group_id else None
    if body.clear_user_limits and not admin.is_sudo:
        from app.device_limit import service as ds
        body.clear_user_limits = ds.get_settings().admin_management_enabled
    ids = _ids(db, admin, body)
    users = _users(db, ids)
    moved = sum(1 for u in users if u.group_id != (grp.id if grp else None))
    drop = [u for u in users if body.clear_user_limits and grp is not None and grp.device_limit is not None
            and u.device_limit is not None]
    result = {"selected": len(users), "moved": moved, "dry_run": body.dry_run, "protocols": None,
              "limits_cleared": len(drop)}
    if body.dry_run:
        if grp and body.apply_protocols and grp.protocols:
            result["protocols"] = _apply(db, users, *_diff(users, grp), True, bg)
        return result
    for u in users:
        u.group_id = grp.id if grp else None
    for u in drop:
        u.device_limit = None
    db.commit()
    from app.google_api import feed as _feed
    _feed.record_ids(u.id for u in users)         # group branding (Happ lines) follows the group
    if grp and body.apply_protocols and grp.protocols:
        for u in users:
            db.refresh(u)
        result["protocols"] = _apply(db, users, *_diff(users, grp), False, bg)
    return result


def _diff(users, grp: UserGroup):
    # a protocol whose inbound was removed from the server since is skipped, not an error for the whole group
    want = [p for p in service.parse_protocols(grp.protocols or []) if p in available_protocols()]
    keep = service.parse_protocols(grp.protocols or [])
    return want, [t for t in service.ProxyTypes if t not in keep]


@router.post("/protocols")
def protocols(body: ProtocolsBody, bg: BackgroundTasks, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """Add, remove or set VPN protocols for many users at once. Example: action=add, protocols=["hysteria2"],
    all_users=true enables Hysteria 2 for every existing user in one call."""
    try:
        plist = service.parse_protocols(body.protocols)
        add, remove = service.parse_protocols(body.add), service.parse_protocols(body.remove)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    if body.action == "change":
        if not add and not remove:
            raise HTTPException(422, "choose at least one protocol to add or remove")
        if set(add) & set(remove):
            raise HTTPException(422, "a protocol cannot be added and removed at the same time")
    elif not plist:
        raise HTTPException(422, "protocols must not be empty")
    elif body.action == "remove":
        add, remove = [], plist
    else:
        add, remove = plist, ([t for t in service.ProxyTypes if t not in plist] if body.action == "set" else [])
    _require_available(add)
    users = _users(db, _ids(db, admin, body))
    res = _apply(db, users, add, remove, body.dry_run, bg)
    res["selected"] = len(users)
    return res


@router.post("/protocols/summary")
def protocols_summary(body: Selection, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """How many of the selected users have each protocol, and whether this server can serve it."""
    ids = _ids(db, admin, body)
    have = {}
    for i in range(0, len(ids), 500):
        for t, n in (db.query(Proxy.type, func.count(func.distinct(Proxy.user_id)))
                     .filter(Proxy.user_id.in_(ids[i:i + 500])).group_by(Proxy.type).all()):
            have[t] = have.get(t, 0) + n
    usable = available_protocols()
    return {"selected": len(ids), "protocols": [{"name": p.value, "users": have.get(p, 0), "available": p in usable}
                                                 for p in service.ProxyTypes]}


@router.post("/{group_id}/apply")
def apply_group(group_id: int, body: ApplyBody, bg: BackgroundTasks, db: Session = Depends(get_db),
                admin: Admin = Depends(Admin.get_current)):
    """Make every member match the group's protocol list."""
    g = _group(db, group_id)
    if not g.protocols:
        raise HTTPException(422, "this group does not manage protocols (its protocol list is empty)")
    users = _users(db, _ids(db, admin, Selection(group_id=g.id)))
    res = _apply(db, users, *_diff(users, g), body.dry_run, bg)
    res["selected"] = len(users)
    return res


# ------------------------------------------------------------------ global branding
@router.get("/branding/global")
def get_global(admin: Admin = Depends(Admin.get_current)):
    from config import SUB_PROFILE_TITLE, SUB_SUPPORT_URL, SUB_UPDATE_INTERVAL
    return {"branding": service.global_branding().model_dump(),
            "defaults": {"title": SUB_PROFILE_TITLE, "support_url": SUB_SUPPORT_URL,
                         "update_interval": SUB_UPDATE_INTERVAL, "announce": "", "remark_template": ""}}


@router.put("/branding/global")
def put_global(body: service.Branding, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """null = built-in default (env), "" = hide, text = use it (update_interval 0 hides the header)."""
    out = service.save_global(db, body).model_dump()
    from app.google_api import settings as gs
    gs.touch_refresh("happ-global")
    return out


@router.get("/branding/preview")
def preview(username: str = Query(..., max_length=34), db: Session = Depends(get_db),
            admin: Admin = Depends(Admin.get_current)):
    """What this user's subscription headers and config names would use right now."""
    u = db.query(User).options(selectinload(User.group)).filter(User.username == username).first()
    if u is None or (not admin.is_sudo and u.admin and u.admin.username != admin.username):
        raise HTTPException(404, "user not found")
    return service.effective_branding(u.group, service.load_global(db))
