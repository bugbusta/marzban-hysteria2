"""Old usernames after a rename, so subscription links that were already handed out keep working.

Stored in panel_settings (key ``username_aliases``): {old_username_lowercase: user_id}. A real user always wins over an alias.
"""
import logging
from datetime import datetime, timezone
from typing import Optional

from app.db.models import PanelSetting

log = logging.getLogger("uvicorn.error")
KEY = "username_aliases"
SINCE = "username_since"      # {name: {"t": unix time of the rename INTO this name, "prev": user id that had it before}}


def remember(db, old: str, user_id: int) -> None:
    row = db.get(PanelSetting, KEY)
    data = dict(row.value or {}) if row else {}
    data[old.lower()] = user_id
    if row is None:
        db.add(PanelSetting(key=KEY, value=data))
    else:
        row.value = data
    db.commit()


def taken(db, name: str, user_id: int) -> None:
    """``user_id`` was renamed to ``name``. Links issued under that name BEFORE this moment belong to whoever had the name
    then (or to nobody): they must never open the new owner's subscription."""
    name = name.lower()
    row = db.get(PanelSetting, KEY)
    aliases = dict(row.value or {}) if row else {}
    prev = aliases.pop(name, None)
    if prev is not None:
        row.value = aliases
    if prev is None or int(prev) != int(user_id):         # going back to one's own old name changes nothing
        since = db.get(PanelSetting, SINCE)
        data = dict(since.value or {}) if since else {}
        data[name] = {"t": int(datetime.utcnow().replace(tzinfo=timezone.utc).timestamp()), "prev": prev}
        if since is None:
            db.add(PanelSetting(key=SINCE, value=data))
        else:
            since.value = data
    db.commit()


def user_of_link(db, payload: dict):
    """The user a subscription token belongs to, or None. The only place that answers this question."""
    from app.db import crud
    if not payload:
        return None
    name, issued = payload["username"], payload["created_at"]
    user = crud.get_user(db, name)
    if user is None:
        uid = resolve(db, name)                            # the link carries the name the user had before a rename
        user = crud.get_user_by_id(db, uid) if uid else None
    else:
        row = db.get(PanelSetting, SINCE)
        entry = (row.value or {}).get(name.lower()) if row else None
        if entry and issued < datetime.utcfromtimestamp(entry["t"]):
            user = crud.get_user_by_id(db, int(entry["prev"])) if entry.get("prev") else None
    if user is None or user.created_at > issued:
        return None
    if user.sub_revoked_at and user.sub_revoked_at > issued:
        return None
    return user


def resolve(db, name: str) -> Optional[int]:
    try:
        row = db.get(PanelSetting, KEY)
        v = (row.value or {}).get((name or "").lower()) if row else None
        return int(v) if v is not None else None
    except Exception as exc:
        log.debug("user alias lookup failed: %s", exc)
        return None
