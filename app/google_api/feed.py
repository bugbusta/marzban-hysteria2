"""In-memory change feed for the Google API bot ("smart sync").

The bot used to find out about panel changes only by re-reading every user on a timer. Now the panel *tells* it what changed:
a user was added / edited / removed, a host or the core config changed, the Happ look changed. The bot asks ``/api/google-api/poll``
every few seconds; the call is answered from memory (no database access) unless there is something new.

Only changes that can alter a subscription file are recorded - status, expiry, data limit, username, group, protocols (proxies),
hosts. Traffic counters and "last online" stamps change every few seconds and are deliberately ignored.
Changes are published AFTER the transaction commits (a rolled-back change is never announced, and the bot can never read stale data).
The feed lives in the panel process: the bot notices a restart through ``boot_id`` and simply does one full pass.
"""
import logging
import secrets
import threading
import time
from collections import deque
from typing import Dict, Iterable, List, Optional, Set, Tuple

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

log = logging.getLogger("uvicorn.error")

BOOT_ID = secrets.token_hex(6)
_lock = threading.Lock()
_seq = 0
_items: "deque[Tuple[int, str, Optional[int], Optional[str]]]" = deque(maxlen=4000)   # (seq, kind, user_id, username)
_events_hint = 0            # bumped when an access event is logged: lets poll() skip the events query when idle
_installed = False

USER_ATTRS = ("username", "status", "expire", "data_limit", "group_id", "on_hold_expire_duration", "on_hold_timeout")
KINDS = ("user", "all", "delete", "events")


def _push(kind: str, uid: Optional[int] = None, uname: Optional[str] = None) -> None:
    global _seq, _events_hint
    with _lock:
        _seq += 1
        if kind == "events":
            _events_hint = _seq
            return
        _items.append((_seq, kind, uid, uname))


def record(kind: str, user_id: Optional[int] = None, username: Optional[str] = None) -> None:
    """Public helper for code that changes data without the ORM (bulk UPDATEs): record(\"all\") or record(\"user\", id)."""
    try:
        _push(kind, user_id, username)
    except Exception:
        pass


def record_ids(ids: Iterable[int]) -> None:
    ids = list(ids)
    if len(ids) > 200:
        record("all")
    else:
        for i in ids:
            record("user", i)


def current() -> Tuple[int, int]:
    with _lock:
        return _seq, _events_hint


def read(since: int) -> Dict:
    """Everything after ``since``: {seq, reset, all, deleted, user_ids}. ``reset`` = the caller is too far behind -> full pass."""
    with _lock:
        seq = _seq
        if since >= seq:
            return {"seq": seq, "reset": False, "all": False, "deleted": False, "user_ids": []}
        reset = bool(_items) and since != 0 and _items[0][0] > since + 1     # entries the caller never saw were dropped
        all_, deleted, ids = False, False, []
        seen: Set[int] = set()
        for s, kind, uid, _name in _items:
            if s <= since:
                continue
            if kind == "all":
                all_ = True
            elif kind == "delete":
                deleted = True
            elif uid is not None and uid not in seen:
                seen.add(uid)
                ids.append(uid)
        if len(ids) > 300:                      # a big batch: cheaper to do one full pass
            all_ = True
        return {"seq": seq, "reset": reset, "all": all_, "deleted": deleted, "user_ids": ids}


# ------------------------------------------------------------------ SQLAlchemy hooks
def _pending(session: Session) -> Dict:
    return session.info.setdefault("gapi_pending", {"user": set(), "all": False, "delete": False, "events": False})


def _changed(obj, attrs) -> bool:
    st = inspect(obj)
    return any(st.attrs[a].history.has_changes() for a in attrs if a in st.attrs)


def install() -> None:
    """Idempotent; called once at import time of the app."""
    global _installed
    if _installed:
        return
    _installed = True
    from app.db.models import (AccessEvent, Proxy, ProxyHost, ProxyInbound, User, UserGroup)

    @event.listens_for(Session, "after_flush")
    def _after_flush(session: Session, _ctx):
        try:
            p = None
            for obj in session.new:
                if isinstance(obj, User):
                    p = p or _pending(session)
                    p["user"].add(obj.id)
                elif isinstance(obj, Proxy):
                    p = p or _pending(session)
                    if obj.user_id:
                        p["user"].add(obj.user_id)
                elif isinstance(obj, (ProxyHost, ProxyInbound)):
                    p = p or _pending(session)
                    p["all"] = True
                elif isinstance(obj, AccessEvent):
                    p = p or _pending(session)
                    p["events"] = True
            for obj in session.dirty:
                if isinstance(obj, User):
                    if session.is_modified(obj, include_collections=False) and _changed(obj, USER_ATTRS):
                        p = p or _pending(session)
                        p["user"].add(obj.id)
                elif isinstance(obj, Proxy):
                    if session.is_modified(obj) and obj.user_id:
                        p = p or _pending(session)
                        p["user"].add(obj.user_id)
                elif isinstance(obj, (ProxyHost, ProxyInbound)):
                    p = p or _pending(session)
                    p["all"] = True
                elif isinstance(obj, UserGroup):
                    p = p or _pending(session)
                    p["all"] = True                       # branding / protocols of a group touch every member
            for obj in session.deleted:
                if isinstance(obj, User):
                    p = p or _pending(session)
                    p["delete"] = True
                elif isinstance(obj, Proxy):
                    p = p or _pending(session)
                    if obj.user_id:
                        p["user"].add(obj.user_id)
                elif isinstance(obj, (ProxyHost, ProxyInbound, UserGroup)):
                    p = p or _pending(session)
                    p["all"] = True
        except Exception as exc:                          # observing must never break a write
            log.debug("google-api feed: flush hook skipped: %s", exc)

    @event.listens_for(Session, "after_commit")
    def _after_commit(session: Session):
        try:
            p = session.info.pop("gapi_pending", None)
            if not p:
                return
            if p["all"]:
                _push("all")
            if p["delete"]:
                _push("delete")
            if p["events"]:
                _push("events")
            for uid in p["user"]:
                if uid:
                    _push("user", uid)
        except Exception as exc:
            log.debug("google-api feed: commit hook skipped: %s", exc)

    @event.listens_for(Session, "after_rollback")
    def _after_rollback(session: Session):
        session.info.pop("gapi_pending", None)

    @event.listens_for(Session, "after_soft_rollback")
    def _after_soft_rollback(session: Session, _prev):
        session.info.pop("gapi_pending", None)
