"""Marzban <-> Hysteria 2 user bridge: credential cache used by the auth backend.

Marzban's user table stays the single source of truth for status / expiry / data limit. The
Hysteria 2 server asks this module (through the loopback auth server) whether a presented
secret may connect *right now*, so a disabled / expired / limited / deleted user can never
open a new session, and ``kick`` removes sessions that are already open.
"""
import hmac
import time
from dataclasses import dataclass
from threading import Lock, RLock
from typing import Dict, Optional

from sqlalchemy.orm import Session

from app.db import GetDB
from app.db.models import Proxy, User
from app.models.proxy import ProxyTypes
from app.models.user import UserStatus

CACHE_TTL = 5.0
MIN_RELOAD_GAP = 0.3


@dataclass(frozen=True)
class Account:
    user_id: int
    username: str
    status: UserStatus
    expire: Optional[int]
    data_limit: Optional[int]
    used_traffic: int
    secret: str

    @property
    def identity(self) -> str:
        # Returned to hysteria as the client "id"; the Traffic Stats API keys by it.
        return identity_of(self.user_id, self.username)

    def allowed(self, now: Optional[float] = None) -> bool:
        now = now or time.time()
        if self.status not in (UserStatus.active, UserStatus.on_hold):
            return False
        if self.status == UserStatus.active and self.expire and self.expire < now:
            return False
        if self.data_limit and self.used_traffic >= self.data_limit:
            return False
        return True


def identity_of(user_id: int, username: str = "") -> str:
    """Hysteria client id. Must be free of '.' and case-insensitive-safe: in static userpass mode hysteria's
    config loader (viper) splits map keys on '.' and lowercases them. The numeric user id is the stable key
    (usernames can be renamed/uppercase), so the username is deliberately not part of it."""
    return f"u{user_id}"


class AccountCache:
    def __init__(self):
        self._lock = RLock()
        self._load_lock = RLock()   # one load at a time: an older snapshot must never overwrite a newer one
        # guards the three dicts, _gen and _patches; innermost lock: nothing else is ever acquired while holding it
        self._swap = Lock()
        self._loaded_at = 0.0
        self._by_secret: Dict[str, Account] = {}
        self._by_identity: Dict[str, Account] = {}
        self._by_username: Dict[str, Account] = {}
        self._dirty = True
        self._gen = 0          # bumped by every invalidate(): a load that started before one must not clear the dirty flag
        self._refreshing = False
        self._patches: Dict[int, tuple] = {}   # user id -> (generation, Account | None) changed since the last full load

    def put(self, user_id: int, acc: Optional[Account]) -> Optional[Account]:
        """Make one user's new state effective for the very next login (revoke, disable, renew) without waiting for a
        reload. Returns the account that was cached before."""
        with self._swap:
            self._gen += 1
            self._dirty = True
            self._patches[user_id] = (self._gen, acc)
            by_s, by_i, by_n = dict(self._by_secret), dict(self._by_identity), dict(self._by_username)
            old = self._patch(by_s, by_i, by_n, user_id, acc)
            self._by_secret, self._by_identity, self._by_username = by_s, by_i, by_n
            return old

    @staticmethod
    def _patch(by_s, by_i, by_n, user_id: int, acc: Optional[Account]) -> Optional[Account]:
        old = by_i.pop(identity_of(user_id), None)
        if old is not None:
            if by_s.get(old.secret) is not None and by_s[old.secret].user_id == user_id:
                del by_s[old.secret]
            if by_n.get(old.username.lower()) is not None and by_n[old.username.lower()].user_id == user_id:
                del by_n[old.username.lower()]
        if acc is not None:
            by_s[acc.secret] = by_i[acc.identity] = by_n[acc.username.lower()] = acc
        return old

    def invalidate(self):
        with self._swap:
            self._dirty = True
            self._gen += 1

    def _load(self):
        with self._load_lock:
            self._load_locked()

    def _load_locked(self):
        gen = self._gen
        by_secret, by_identity, by_username = {}, {}, {}
        with GetDB() as db:
            rows = (
                db.query(Proxy.settings, User.id, User.username, User.status, User.expire,
                         User.data_limit, User.used_traffic)
                .join(User, Proxy.user_id == User.id)
                .filter(Proxy.type == ProxyTypes.Hysteria2)
                .all()
            )
        for settings, uid, username, status, expire, limit, used in rows:
            secret = (settings or {}).get("password")
            if not secret:
                continue
            acc = Account(uid, username, status, expire, limit, used or 0, secret)
            by_secret[secret] = acc
            by_identity[acc.identity] = acc
            by_username[username.lower()] = acc
        with self._swap:
            for uid, (changed_at, acc) in list(self._patches.items()):
                if changed_at > gen:                  # changed while this (older) snapshot was being read
                    self._patch(by_secret, by_identity, by_username, uid, acc)
                else:
                    del self._patches[uid]
            self._by_secret, self._by_identity, self._by_username = by_secret, by_identity, by_username
            self._loaded_at = time.monotonic()
            if gen == self._gen:
                self._dirty = False

    def _refresh_in_background(self):
        try:
            self._load()
        except Exception:
            pass  # keep serving the previous snapshot; the next call tries again
        finally:
            self._refreshing = False

    def _fresh(self, need_sync: bool = False):
        """Authentication must never queue behind the database:
        * first load: synchronous (nothing to serve yet);
        * after a change (``invalidate``): ONE background thread reloads while everybody keeps being answered from the
          current snapshot -- a burst of panel edits / policy toggles can no longer stall every connecting client;
          ``need_sync`` (an unknown secret, i.e. a brand-new account) is the only case that waits, and at most every 0.3 s;
        * after the TTL: same background refresh."""
        now = time.monotonic()
        age = now - self._loaded_at
        if self._loaded_at == 0.0 or (need_sync and self._dirty and age > MIN_RELOAD_GAP):
            with self._lock:
                if self._loaded_at == 0.0 or (self._dirty and time.monotonic() - self._loaded_at > MIN_RELOAD_GAP):
                    self._load()
        elif ((self._dirty and age > MIN_RELOAD_GAP) or age > CACHE_TTL) and not self._refreshing:
            with self._lock:
                if not self._refreshing:
                    self._refreshing = True
                    import threading
                    threading.Thread(target=self._refresh_in_background, name="hy2-accounts", daemon=True).start()

    def add_usage(self, per_user: Dict[int, int]) -> None:
        """Reflect just-recorded traffic in the cached accounts, so the limit check stays current without reloading
        every Hysteria 2 account from the database on each stats tick."""
        if not per_user:
            return
        import dataclasses
        with self._swap:
            for user_id, extra in per_user.items():
                identity = identity_of(user_id)
                acc = self._by_identity.get(identity)
                if acc is None or not extra:
                    continue
                new = dataclasses.replace(acc, used_traffic=(acc.used_traffic or 0) + extra)  # Account is frozen
                self._by_identity[identity] = new
                self._by_secret[new.secret] = new
                self._by_username[new.username.lower()] = new

    def by_secret(self, secret: str) -> Optional[Account]:
        self._fresh()
        acc = self._by_secret.get(secret)
        if (acc is None or not acc.allowed()) and self._dirty:
            self._fresh(need_sync=True)          # just created, renewed or re-enabled: don't answer from the old copy
            acc = self._by_secret.get(secret)
        if acc is None and ":" in secret:
            # clients migrated from a standalone Hysteria `userpass` setup authenticate as "username:password"
            name, _, password = secret.partition(":")
            # ... and links issued while the panel ran in static user list mode carry "u<id>:password"
            for cand in (self._by_username.get(name.lower()), self._by_identity.get(name.lower())):
                if cand is not None and hmac.compare_digest(cand.secret.encode(), password.encode()):
                    acc = cand
                    break
        return acc

    def by_identity(self, identity: str) -> Optional[Account]:
        self._fresh()
        acc = self._by_identity.get(identity)
        if acc is None and self._dirty:
            self._fresh(need_sync=True)
            acc = self._by_identity.get(identity)
        return acc

    def current(self, user_id: int) -> Optional[Account]:
        """One user read straight from the database (never the cached snapshot): used before kicking somebody."""
        with GetDB() as db:
            row = (
                db.query(Proxy.settings, User.id, User.username, User.status, User.expire,
                         User.data_limit, User.used_traffic)
                .join(User, Proxy.user_id == User.id)
                .filter(Proxy.type == ProxyTypes.Hysteria2, User.id == user_id)
                .first()
            )
        if row is None:
            return None
        settings, uid, username, status, expire, limit, used = row
        secret = (settings or {}).get("password")
        return Account(uid, username, status, expire, limit, used or 0, secret) if secret else None

    def all(self) -> Dict[str, Account]:
        self._fresh()
        return dict(self._by_identity)

    def count(self) -> int:
        self._fresh()
        return len(self._by_identity)


cache = AccountCache()


def secret_in_use(db: Session, secret: str, exclude_user_id: Optional[int] = None) -> bool:
    """Credentials must be unique across users: the secret alone identifies the account."""
    for proxy in db.query(Proxy.user_id, Proxy.settings).filter(Proxy.type == ProxyTypes.Hysteria2).all():
        if exclude_user_id is not None and proxy.user_id == exclude_user_id:
            continue
        if (proxy.settings or {}).get("password") == secret:
            return True
    return False
