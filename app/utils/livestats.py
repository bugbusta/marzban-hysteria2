"""Who is connected right now.

Marzban's old "online" figure was "seen in the last 24 hours" - it never answered "how many people are using the VPN at
this moment". Every traffic recorder of the panel (Xray main core, every node, Hysteria 2) stamps ``users.online_at`` when
it sees bytes from a user, so a user is *online now* when that stamp is newer than a few polling intervals. Hysteria 2 also
reports its open sessions directly; a person who is connected but idle there is counted as well.
"""
import logging
import time
from datetime import datetime, timedelta
from typing import Dict, Optional, Set

from sqlalchemy.orm import Session

from app.db.models import User
from config import HYSTERIA2_ENABLED, HYSTERIA2_STATS_INTERVAL, JOB_RECORD_USER_USAGES_INTERVAL, ONLINE_NOW_SECONDS

log = logging.getLogger("uvicorn.error")


def window_seconds() -> int:
    """Long enough that a user who is really transferring is never missed between two recordings, short enough to be 'now'."""
    interval = JOB_RECORD_USER_USAGES_INTERVAL
    try:
        import tuning
        interval = int(tuning.RUNTIME["intervals"].get("JOB_RECORD_USER_USAGES_INTERVAL", interval))
    except Exception:
        pass
    longest = max(interval, HYSTERIA2_STATS_INTERVAL if HYSTERIA2_ENABLED else 0)
    return max(int(ONLINE_NOW_SECONDS), 3 * longest)


def _hysteria2_users() -> Set[int]:
    """Users with an open Hysteria 2 session (idle ones included). Never raises: Hysteria 2 problems must not hide the rest."""
    if not HYSTERIA2_ENABLED:
        return set()
    try:
        from app.hysteria2.service import service
        from app.hysteria2.users import cache
        if not service.is_running():
            return set()
        ids: Set[int] = set()
        for identity, n in service.fetch_online().items():
            acc = cache.by_identity(identity)
            if acc is not None and int(n) > 0 and acc.allowed():
                ids.add(acc.user_id)
        return ids
    except Exception as exc:
        log.debug("livestats: hysteria2 online list unavailable: %s", exc)
        return set()


def online_now(db: Session, admin_id: Optional[int] = None) -> Dict[str, int]:
    """admin_id None = every user (sudo admin); otherwise only that admin's users."""
    window = window_seconds()
    cutoff = datetime.utcnow() - timedelta(seconds=window)
    q = db.query(User.id).filter(User.online_at.isnot(None), User.online_at >= cutoff)
    if admin_id is not None:
        q = q.filter(User.admin_id == admin_id)
    seen = {uid for (uid,) in q.all()}
    h2 = _hysteria2_users()
    if h2 and admin_id is not None:
        h2 = {uid for (uid,) in db.query(User.id).filter(User.id.in_(list(h2)), User.admin_id == admin_id).all()}
    return {"online_now": len(seen | h2), "online_now_hysteria2": len(h2), "online_window_seconds": window}


def status_counts(db: Session, admin_id: Optional[int] = None) -> Dict[str, int]:
    """One grouped query instead of one COUNT per status (the dashboard asks every few seconds)."""
    from sqlalchemy import func
    q = db.query(User.status, func.count(User.id))
    if admin_id is not None:
        q = q.filter(User.admin_id == admin_id)
    out: Dict[str, int] = {}
    for status, n in q.group_by(User.status).all():
        out[getattr(status, "value", str(status))] = int(n)
    return out


class Ttl:
    """Tiny single-flight cache: concurrent callers for one key wait for the one computation instead of each hitting the
    database (several open dashboards, or a slow remote client that retries, must not multiply the work)."""

    def __init__(self, ttl: float):
        import threading
        self.ttl, self._data, self._locks, self._g = ttl, {}, {}, threading.Lock()

    def get(self, key, fn):
        now = time.monotonic()
        hit = self._data.get(key)
        if hit and now - hit[0] < self.ttl:
            return hit[1]
        with self._g:
            lock = self._locks.setdefault(key, __import__("threading").Lock())
        with lock:
            hit = self._data.get(key)
            if hit and time.monotonic() - hit[0] < self.ttl:
                return hit[1]
            value = fn()
            self._data[key] = (time.monotonic(), value)
            if len(self._data) > 64:                       # keys are admin names: bounded, but never let it grow
                for k in sorted(self._data, key=lambda k: self._data[k][0])[:16]:
                    self._data.pop(k, None)
            return value
