"""Hooks called by the existing Marzban user lifecycle (create/update/remove/reset/status change).

Everything here is best-effort and exception-safe: a Hysteria 2 problem must never break an
operation on VMess/VLESS/Trojan/Shadowsocks users.
"""
import logging
import threading
import time
from typing import Optional

from app.db import GetDB
from app.db.models import Hysteria2UserStats

from . import store
from .schema import AuthMode
from .service import service
from .users import cache, identity_of

log = logging.getLogger("uvicorn.error")

_userpass_dirty_since: Optional[float] = None


def _kick_async(identity: str):
    def run():
        try:
            if service.is_running():
                service.kick([identity])
        except Exception as exc:
            log.warning("hysteria2: kick %s failed: %s", identity, exc)
    threading.Thread(target=run, daemon=True).start()


def mark_userpass_dirty():
    global _userpass_dirty_since
    try:
        if store.load_settings().auth_mode == AuthMode.userpass:
            _userpass_dirty_since = _userpass_dirty_since or time.time()
    except Exception:
        pass


def flush_userpass_if_dirty(debounce: float = 20.0):
    """Static userpass has no hot reload; batch user changes into one restart."""
    global _userpass_dirty_since
    if _userpass_dirty_since and time.time() - _userpass_dirty_since >= debounce:
        _userpass_dirty_since = None
        try:
            cache.invalidate()
            service.rewrite_userpass_if_needed()
        except Exception as exc:
            log.error("hysteria2: userpass resync failed: %s", exc)


def on_user_changed(dbuser) -> None:
    """User created / modified / status changed."""
    try:
        mark_userpass_dirty()
        # ask the database, not the cache: a stale "expired/limited" copy would disconnect a just-renewed user
        acc = cache.current(dbuser.id)
        old = cache.put(dbuser.id, acc)       # effective before the kick: the old secret cannot log in again
        if acc is None or not acc.allowed() or (old is not None and old.secret != acc.secret):
            # not allowed any more, or the Hysteria 2 credential was removed: drop open sessions
            _kick_async(identity_of(dbuser.id, dbuser.username))
    except Exception as exc:
        log.warning("hysteria2: on_user_changed failed: %s", exc)


def on_user_removed(user_id: int, username: str) -> None:
    try:
        cache.put(user_id, None)
        mark_userpass_dirty()
        _kick_async(identity_of(user_id, username))
        with GetDB() as db:
            db.query(Hysteria2UserStats).filter_by(user_id=user_id).delete()
            db.commit()
    except Exception as exc:
        log.warning("hysteria2: on_user_removed failed: %s", exc)


def on_usage_reset(user_id: int) -> None:
    try:
        with GetDB() as db:
            row = db.query(Hysteria2UserStats).filter_by(user_id=user_id).first()
            if row:
                row.upload = row.download = 0
                db.commit()
        cache.invalidate()
    except Exception as exc:
        log.warning("hysteria2: on_usage_reset failed: %s", exc)
