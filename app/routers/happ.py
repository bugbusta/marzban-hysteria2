"""Happ settings (Provider ID, directive lines) and a preview of what a user's subscription would carry."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import selectinload

from app.db import Session, get_db
from app.db.models import User
from app.groups import service as groups
from app.routers.groups import Selection, _ids
from app.models.admin import Admin
from app.subscription import happ
from app.utils import responses

router = APIRouter(tags=["Happ"], prefix="/api/happ", responses={401: responses._401})


def _view(st: happ.HappSettings) -> dict:
    eff = happ.effective(st)
    return {"settings": st.model_dump(), "effective": eff, "default_directives": happ.DEFAULT_DIRECTIVES,
            "personal_variables": happ.PERSONAL_VARIABLES}



@router.get("")
def get_happ(db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    return _view(happ.load(db))


@router.put("")
def put_happ(body: happ.HappSettings, db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """provider_id null = the value from .env, directives null = the built-in defaults, "" = no extra lines."""
    out = _view(happ.save(db, body))
    from app.google_api import settings as gs
    gs.touch_refresh("happ-settings")
    return out


@router.get("/preview")
def preview(username: Optional[str] = Query(None, max_length=34), group_id: Optional[int] = Query(None, ge=0),
            db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """The lines and headers a subscription would start with right now, for one user or for a group."""
    from app.db.models import UserGroup
    grp = None
    sample = {"USERNAME": "example", "GROUP": "", "DATA_USAGE": "0 B", "DATA_LIMIT": "∞", "DATA_LEFT": "∞",
              "DAYS_LEFT": "∞", "EXPIRE_DATE": "∞", "JALALI_EXPIRE_DATE": "∞", "TIME_LEFT": "∞",
              "STATUS_EMOJI": "✅", "STATUS_TEXT": "Active"}
    if username:
        u = db.query(User).options(selectinload(User.group)).filter(User.username == username).first()
        if u is None or (not admin.is_sudo and u.admin and u.admin.username != admin.username):
            raise HTTPException(404, "user not found")
        grp = u.group
        sample["USERNAME"] = u.username
    elif group_id:
        grp = db.get(UserGroup, group_id)
        if grp is None:
            raise HTTPException(404, "group not found")
    if grp is not None:
        sample["GROUP"] = grp.name
    b = groups.effective_branding(grp, groups.load_global(db))
    return {
        "lines": happ.body_lines(grp.branding if grp is not None else None),
        "title": happ.personalize(b["title"] or "", sample),
        "announce": happ.personalize(b["announce"] or "", sample),
        "support_url": b["support_url"],
        "update_interval": b["update_interval"],
    }


BULK_FIELDS = ("title", "announce", "support_url", "web_page_url", "update_interval", "happ_lines")


class BulkBody(Selection):
    """Fields present in ``look`` are written to every selected user: text = use it, "" (or 0 for the interval) = hide it,
    null = remove this user's own value so the group / global one applies again. Fields left out are untouched."""
    look: groups.Branding = groups.Branding()
    reset_all: bool = False          # remove every personal override of the selected users
    dry_run: bool = False


@router.post("/bulk")
def bulk(body: BulkBody, db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)):
    """Give the selected users (a list of usernames, or everything matching the table filter) their own Happ look."""
    ids = _ids(db, admin, body)
    touched = [f for f in BULK_FIELDS if f in body.look.model_fields_set]
    if not body.reset_all and not touched:
        raise HTTPException(422, "nothing to change: set at least one field or reset_all")
    if body.dry_run:
        return {"matched": len(ids), "fields": touched, "reset_all": body.reset_all, "dry_run": True}
    changed = 0
    for i in range(0, len(ids), 500):
        for u in db.query(User).filter(User.id.in_(ids[i:i + 500])).all():
            cur = {} if body.reset_all else dict(u.sub_branding or {})
            for f in ([] if body.reset_all else touched):
                v = getattr(body.look, f)
                if v is None:
                    cur.pop(f, None)
                else:
                    cur[f] = v
            new = cur or None
            if new != u.sub_branding:
                u.sub_branding = new
                changed += 1
        db.commit()
    if changed:
        from app.google_api import settings as gs
        gs.touch_refresh("happ-bulk")
    return {"matched": len(ids), "changed": changed, "fields": touched, "reset_all": body.reset_all}
