import hashlib
import hmac
import ipaddress
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Mapping, Optional, Tuple

from sqlalchemy import case, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import GetDB
from app.db.models import DeviceEvent, DeviceLimitConfig, User, UserDevice

from .ratelimit import limiter
from .schema import DeviceLimitSettings

log = logging.getLogger("uvicorn.error")

HWID_RE = re.compile(r"^[A-Za-z0-9=\-]{10,64}$")   # the format used by HWID-capable clients
TOUCH_INTERVAL = 60  # seconds: a device is re-written at most this often (subscription polling must stay cheap)
NO_STORE = {"cache-control": "no-store, private"}
LIMIT_HEADERS = {"x-hwid-max-devices-reached": "true", "x-hwid-limit": "true"}  # v2RayTun / Happ compatibility

_cache: Dict[str, object] = {"settings": None, "secret": None, "at": 0.0}
_cache_lock = threading.Lock()
_user_locks: Dict[int, threading.Lock] = {}
_user_locks_guard = threading.Lock()


# ------------------------------------------------------------------ settings
def _row(db: Session) -> DeviceLimitConfig:
    row = db.query(DeviceLimitConfig).first()
    if row is None:
        row = DeviceLimitConfig(id=1, data=DeviceLimitSettings().model_dump(), secret=secrets.token_hex(32))
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            row = db.query(DeviceLimitConfig).first()
    elif not row.secret:
        row.secret = secrets.token_hex(32)
        db.commit()
    return row


def _load() -> Tuple[DeviceLimitSettings, str]:
    with GetDB() as db:
        row = _row(db)
        d = dict(row.data or {})
        if "count_by" not in d:        # saved by an older edition (<1.7): move an untouched install into observation mode
            if not d.get("enabled", False) and d.get("default_limit", 3) == 3:
                d["enabled"], d["default_limit"] = True, 0
            d["count_by"] = "hwid"
            row.data = d
            db.commit()
        try:
            s = DeviceLimitSettings.model_validate(row.data or {})
        except Exception:
            log.warning("device-limit: stored settings invalid, using defaults")
            s = DeviceLimitSettings()
        return s, row.secret


_SETTINGS_TTL = 30.0          # seconds; save_settings() refreshes at once, other workers pick changes up within the TTL
_refresh_lock = threading.Lock()


def _store(settings: DeviceLimitSettings, secret: str) -> None:
    with _cache_lock:             # only the swap is locked - NEVER database I/O (that deadlocked the connection pool under load)
        _cache["settings"], _cache["secret"], _cache["at"] = settings, secret, time.monotonic()


def _refresh() -> None:
    try:
        _store(*_load())
    except Exception as exc:      # e.g. migration not applied yet: keep what we have
        log.warning("device-limit: settings unavailable (%s)", exc)
    finally:
        try:
            _refresh_lock.release()
        except RuntimeError:
            pass


def peek_settings() -> DeviceLimitSettings:
    """Cached settings, NEVER touches the database (safe inside response serialisation / while a session is open)."""
    return _cache["settings"] or DeviceLimitSettings()   # type: ignore[return-value]


def get_settings(fresh: bool = False) -> DeviceLimitSettings:
    cur = _cache["settings"]
    stale = time.monotonic() - float(_cache["at"]) > _SETTINGS_TTL  # type: ignore[arg-type]
    if cur is not None and not fresh and not stale:
        return cur                # type: ignore[return-value]
    if cur is not None and not fresh:
        # stale-while-revalidate: answer from the cache now, one thread reloads in the background
        if _refresh_lock.acquire(blocking=False):
            threading.Thread(target=_refresh, daemon=True, name="dl-settings").start()
        return cur                # type: ignore[return-value]
    try:                          # cold start or forced: load without holding any shared lock
        _store(*_load())
    except Exception as exc:
        log.warning("device-limit: settings unavailable (%s)", exc)
        return cur or DeviceLimitSettings()   # type: ignore[return-value]
    return _cache["settings"]     # type: ignore[return-value]


def _secret() -> str:
    get_settings()
    return str(_cache["secret"] or "")


def save_settings(new: DeviceLimitSettings) -> DeviceLimitSettings:
    with GetDB() as db:
        row = _row(db)
        row.data = new.model_dump()
        db.commit()
    return get_settings(fresh=True)


# ------------------------------------------------------------------ limit resolution
def effective_limit(user_limit: Optional[int], admin_limit: Optional[int],
                    s: Optional[DeviceLimitSettings] = None, group_limit: Optional[int] = None) -> Tuple[int, str]:
    """(limit, source); 0 = unlimited. user > group > admin > global default; capped by max_limit."""
    s = s or peek_settings()
    if user_limit is not None:
        limit, source = user_limit, "user"
    elif group_limit is not None:
        limit, source = group_limit, "group"
    elif admin_limit is not None:
        limit, source = admin_limit, "admin"
    else:
        limit, source = s.default_limit, "default"
    if limit == 0 and not s.allow_unlimited:
        limit = s.max_limit
    if limit > s.max_limit:
        limit = s.max_limit
    return limit, source


def limit_for(dbuser, s: Optional[DeviceLimitSettings] = None) -> Tuple[int, str]:
    """Effective limit of an ORM user (user > group > admin > default)."""
    return effective_limit(dbuser.device_limit, dbuser.admin.device_limit if dbuser.admin else None, s,
                           dbuser.group.device_limit if getattr(dbuser, "group", None) is not None else None)


def validate_limit_value(value: Optional[int], s: Optional[DeviceLimitSettings] = None) -> None:
    s = s or get_settings()
    if value is None:
        return
    if value < 0:
        raise ValueError("device limit cannot be negative")
    if value == 0 and not s.allow_unlimited:
        raise ValueError("unlimited devices are not allowed (Settings -> Device Limit)")
    if value > s.max_limit:
        raise ValueError(f"device limit cannot exceed the maximum of {s.max_limit}")


# ------------------------------------------------------------------ identity
def hash_hwid(user_id: int, hwid: str) -> str:
    """HMAC-SHA256(server secret, "<user_id>:<hwid>"): the raw hardware id is never stored and a database leak does not
    reveal ids that could be replayed against another panel."""
    return hmac.new(_secret().encode(), f"{user_id}:{hwid}".encode(), hashlib.sha256).hexdigest()


def normalize_hwid(raw: Optional[str]) -> Optional[str]:
    raw = (raw or "").strip()
    return raw if HWID_RE.match(raw) else None


def _clean(value: Optional[str], n: int) -> Optional[str]:
    if not value:
        return None
    return re.sub(r"[\x00-\x1f\x7f]", "", value).strip()[:n] or None


def ip_key(ip: Optional[str]) -> Optional[str]:
    """Canonical identity of a client address: IPv4 as is, IPv6 by its /64 (a host rotates the lower 64 bits), else None."""
    try:
        a = ipaddress.ip_address((ip or "").strip().split("%")[0])
    except ValueError:
        return None
    if a.is_unspecified or a.is_multicast:
        return None
    if a.version == 6:
        if a.ipv4_mapped:
            return str(a.ipv4_mapped)
        return str(ipaddress.ip_network(f"{a}/64", strict=False).network_address) + "/64"
    return str(a)


def resolve_client_ip(peer: str, forwarded_for: str, s: Optional[DeviceLimitSettings] = None) -> str:
    """The real client address. X-Forwarded-For is believed only when the TCP peer is one of ``trusted_proxies``; the chain
    is then read from the right and the first address that is NOT a trusted proxy is the client (a client cannot forge it)."""
    s = s or get_settings()
    nets = []
    for c in s.trusted_proxies:
        try:
            nets.append(ipaddress.ip_network(c, strict=False))
        except ValueError:
            pass

    def trusted(addr: str) -> bool:
        try:
            a = ipaddress.ip_address(addr)
        except ValueError:
            return False
        if a.version == 6 and a.ipv4_mapped:      # dual-stack sockets report 127.0.0.1 as ::ffff:127.0.0.1
            a = a.ipv4_mapped
        return any(a in n for n in nets if n.version == a.version)

    peer = (peer or "").strip()
    if not forwarded_for or not trusted(peer):
        return peer[:45]
    chain = [x.strip() for x in forwarded_for.split(",") if x.strip()]
    for addr in reversed(chain):
        if not trusted(addr):
            try:
                ipaddress.ip_address(addr)
            except ValueError:
                return peer[:45]
            return addr[:45]
    return (chain[0] if chain else peer)[:45]


def _device_type(platform: Optional[str]) -> str:
    p = (platform or "").lower()
    if any(x in p for x in ("android", "ios", "iphone", "ipad", "harmony")):
        return "mobile"
    if any(x in p for x in ("windows", "mac", "linux", "darwin")):
        return "desktop"
    return "unknown"


def describe(headers: Mapping[str, str]) -> Dict[str, Optional[str]]:
    platform = _clean(headers.get("x-device-os"), 64)
    model = _clean(headers.get("x-device-model"), 128)
    ua = _clean(headers.get("user-agent"), 255)
    name = model or (f"{platform} device" if platform else None) or (ua.split("/")[0] if ua else None)
    return {"name": _clean(name, 128), "platform": platform, "os_version": _clean(headers.get("x-ver-os"), 64),
            "model": model, "client": ua, "device_type": _device_type(platform)}


# ------------------------------------------------------------------ events
def log_event(db: Session, type_: str, *, user=None, user_id=None, username=None, device_id=None,
              actor: Optional[str] = None, ip: Optional[str] = None, detail: Optional[str] = None,
              commit: bool = True) -> None:
    db.add(DeviceEvent(type=type_, user_id=user.id if user is not None else user_id,
                       username=user.username if user is not None else username, device_id=device_id,
                       actor=(actor or "system")[:34], ip=(ip or "")[:45] or None, detail=(detail or "")[:255] or None))
    if commit:
        db.commit()
    log.info("device-limit: %s user=%s actor=%s %s", type_, user.username if user is not None else username,
             actor or "system", detail or "")


# ------------------------------------------------------------------ the subscription check
@dataclass
class Decision:
    allowed: bool
    status: int = 200
    reason: str = "ok"
    message: str = ""
    headers: Dict[str, str] = field(default_factory=dict)


ALLOW = Decision(True)


def _user_lock(user_id: int) -> threading.Lock:
    with _user_locks_guard:
        if len(_user_locks) > 50000:
            _user_locks.clear()
        return _user_locks.setdefault(user_id, threading.Lock())


def counts_towards_limit(cutoff: datetime):
    """SQL condition: a device uses a slot unless it is blocked, or it is an IP identity not seen within the IP window."""
    return (UserDevice.blocked.is_(False)) & or_(func.coalesce(UserDevice.device_type, "") != "ip", UserDevice.last_seen >= cutoff)


def ip_cutoff(s: Optional[DeviceLimitSettings] = None) -> datetime:
    s = s or get_settings()
    return datetime.utcnow() - timedelta(hours=s.ip_window_hours)


def count_devices(db: Session, user_id: int) -> int:
    return db.query(func.count(UserDevice.id)).filter(UserDevice.user_id == user_id,
                                                       counts_towards_limit(ip_cutoff())).scalar() or 0


def is_strict(s: Optional[DeviceLimitSettings] = None) -> bool:
    s = s or get_settings()
    return bool(s.enabled and s.count_by == "hwid" and s.missing_hwid_policy == "deny")


# ------------------------------------------------------------------ gateway keys (external subscription services)
KEY_PREFIX = "mdl"


def _keys(db: Session) -> list:
    return list(_row(db).gateway_keys or [])


def create_gateway_key(name: str) -> Dict:
    """Returns the key ONCE (only its SHA-256 is stored). Format: mdl_<id>_<secret>."""
    kid, sec = secrets.token_hex(4), secrets.token_urlsafe(32)
    with GetDB() as db:
        row = _row(db)
        keys = list(row.gateway_keys or [])
        if len(keys) >= 20:
            raise ValueError("too many gateway keys (max 20); delete unused ones")
        keys.append({"id": kid, "name": (name or "gateway")[:64], "hash": hashlib.sha256(sec.encode()).hexdigest(),
                     "created_at": datetime.utcnow().isoformat(), "last_used": None})
        row.gateway_keys = keys
        db.commit()
    return {"id": kid, "name": name, "key": f"{KEY_PREFIX}_{kid}_{sec}"}


def list_gateway_keys() -> List[Dict]:
    with GetDB() as db:
        return [{k: v for k, v in x.items() if k != "hash"} for x in _keys(db)]


def delete_gateway_key(kid: str) -> bool:
    with GetDB() as db:
        row = _row(db)
        keys = list(row.gateway_keys or [])
        left = [k for k in keys if k["id"] != kid]
        if len(left) == len(keys):
            return False
        row.gateway_keys = left
        db.commit()
    return True


def authenticate_gateway_key(raw: str) -> Optional[str]:
    """Name of the key when valid, else None (constant-time comparison; last_used refreshed at most once a minute)."""
    try:
        prefix, kid, sec = (raw or "").split("_", 2)
    except ValueError:
        return None
    if prefix != KEY_PREFIX:
        return None
    digest = hashlib.sha256(sec.encode()).hexdigest()
    with GetDB() as db:
        row = _row(db)
        keys = list(row.gateway_keys or [])
        for k in keys:
            if k["id"] == kid and hmac.compare_digest(k["hash"], digest):
                last = k.get("last_used")
                if not last or (datetime.utcnow() - datetime.fromisoformat(last)).total_seconds() > 60:
                    k["last_used"] = datetime.utcnow().isoformat()
                    row.gateway_keys = keys
                    db.commit()
                return k["name"]
    return None


def check_subscription(db: Session, dbuser: User, headers: Mapping[str, str], client_ip: str = "") -> Decision:
    """Called before a subscription is returned. Registers the device on first sight, refuses a new device when the
    limit is full, refuses blocked devices. Never raises: a failure here must not take the subscription endpoint down
    (it fails open and is logged)."""
    s = get_settings()
    if not s.enabled:
        return ALLOW
    try:
        return _check(db, dbuser, headers, client_ip, s)
    except Exception as exc:
        db.rollback()
        log.error("device-limit: check failed for %s, allowing: %s", dbuser.username, exc)
        return ALLOW


def _identity(headers: Mapping[str, str], ip: str, s: DeviceLimitSettings) -> Tuple[str, Optional[str]]:
    """("hwid"|"ip", value) according to ``count_by``; value None = this request cannot be counted."""
    if s.count_by != "ip":
        hw = normalize_hwid(headers.get("x-hwid"))
        if hw:
            return "hwid", hw
    if s.count_by in ("ip", "hwid_then_ip"):
        k = ip_key(ip)
        if k:
            return "ip", k
    return "hwid", None


def _check(db: Session, dbuser: User, headers: Mapping[str, str], ip: str, s: DeviceLimitSettings) -> Decision:
    kind, ident = _identity(headers, ip, s)
    if ident is None:
        if s.count_by == "hwid" and s.missing_hwid_policy == "deny":
            log_event(db, "rejected", user=dbuser, actor="client", ip=ip, detail="no valid x-hwid header")
            return Decision(False, 404, "hwid_required", "This client did not send a device id (x-hwid)", dict(NO_STORE))
        return ALLOW  # unmanaged client: it cannot be counted (in hwid mode the IP is deliberately not an identity)

    uid = dbuser.id
    digest = hash_hwid(uid, ident if kind == "hwid" else "ip:" + ident)  # a hwid never contains ":", so the two cannot collide
    now = datetime.utcnow()
    limit, _ = limit_for(dbuser, s)

    def meta_for() -> Dict[str, Optional[str]]:
        m = describe(headers)
        if kind == "ip":
            m["name"], m["device_type"] = f"IP {ident}", "ip"
        return m

    dev = db.query(UserDevice).filter(UserDevice.user_id == uid, UserDevice.device_hash == digest).first()
    if dev is not None:
        if dev.blocked:
            log_event(db, "rejected", user=dbuser, device_id=dev.id, actor="client", ip=ip, detail="device is blocked")
            return Decision(False, 403, "device_blocked", "This device is blocked", {**LIMIT_HEADERS, **NO_STORE})
        stale_ip = kind == "ip" and dev.last_seen < ip_cutoff(s)   # an old address coming back needs a free slot again
        if stale_ip and limit and count_devices(db, uid) >= limit:
            log_event(db, "limit_exceeded", user=dbuser, device_id=dev.id, actor="client", ip=ip, detail=f"limit {limit} reached")
            return Decision(False, 403, "limit_reached", "Device limit reached", {**LIMIT_HEADERS, **NO_STORE})
        if stale_ip or (now - dev.last_seen).total_seconds() >= TOUCH_INTERVAL:
            dev.last_seen, dev.last_ip = now, ip[:45] or dev.last_ip
            for k, v in meta_for().items():
                if v and not (kind == "ip" and k == "name" and dev.name == v):
                    setattr(dev, k, v)
            db.commit()
        return ALLOW

    # ---- a device we have not seen: registration
    if s.registration_policy == "admin_only":
        log_event(db, "rejected", user=dbuser, actor="client", ip=ip, detail="new device, registration is admin-only")
        return Decision(False, 403, "registration_closed", "New devices must be added by an administrator", {**LIMIT_HEADERS, **NO_STORE})
    # per-IP: every attempt counts (cheap spam guard). per-user: only SUCCESSFUL registrations count, so someone who
    # holds a leaked token cannot lock the real owner out by spamming refused attempts.
    if not limiter.hit(("ip", ip), s.rate_new_per_ip_per_min, 60) or \
            limiter.count(("user", uid), 3600) >= s.rate_new_per_user_per_hour:
        return Decision(False, 429, "rate_limited", "Too many new-device attempts, try again later", dict(NO_STORE))

    with _user_lock(uid):
        # serialise concurrent registrations of the same account (and take the row lock on MySQL/PostgreSQL)
        db.commit()   # end the open snapshot first: on MySQL (REPEATABLE READ) the count below must see other workers' inserts
        db.query(User.id).filter(User.id == uid).with_for_update().first()
        if limit and count_devices(db, uid) >= limit:
            db.rollback()
            log_event(db, "limit_exceeded", user=dbuser, actor="client", ip=ip, detail=f"limit {limit} reached")
            return Decision(False, 403, "limit_reached", "Device limit reached", {**LIMIT_HEADERS, **NO_STORE})
        meta = meta_for()
        if kind == "hwid" and not meta.get("model") and not meta.get("platform"):
            meta["name"] = f"{meta.get('name') or 'Device'} #{digest[:4]}"  # tell apart devices of the same app
        new = UserDevice(user_id=uid, device_hash=digest, first_seen=now, last_seen=now, last_ip=ip[:45] or None,
                         source="subscription", blocked=False, **meta)
        db.add(new)
        try:
            db.flush()
        except IntegrityError:  # another worker registered the same device a moment ago: it is simply known now
            db.rollback()
            return ALLOW
        if limit and count_devices(db, uid) > limit:  # concurrent registrations from other processes
            db.rollback()
            log_event(db, "limit_exceeded", user=dbuser, actor="client", ip=ip, detail=f"limit {limit} reached (race)")
            return Decision(False, 403, "limit_reached", "Device limit reached", {**LIMIT_HEADERS, **NO_STORE})
        log_event(db, "registered", user=dbuser, device_id=new.id, actor="client", ip=ip,
                  detail=(meta.get("name") or "")[:100], commit=False)
        db.commit()
        limiter.hit(("user", uid), 10 ** 9, 3600)
    return ALLOW


# ------------------------------------------------------------------ admin operations
def add_device_manually(db: Session, dbuser: User, hwid: str, name: Optional[str], actor: str) -> UserDevice:
    h = normalize_hwid(hwid)
    if h is None:
        raise ValueError("device id must be 10-64 characters: letters, digits, '=' or '-'")
    limit, _ = limit_for(dbuser)
    with _user_lock(dbuser.id):
        digest = hash_hwid(dbuser.id, h)
        if db.query(UserDevice.id).filter(UserDevice.user_id == dbuser.id, UserDevice.device_hash == digest).first():
            raise ValueError("this device is already registered")
        if limit and count_devices(db, dbuser.id) >= limit:
            raise ValueError("device limit reached")
        now = datetime.utcnow()
        dev = UserDevice(user_id=dbuser.id, device_hash=digest, name=_clean(name, 128) or "Added by admin",
                         device_type="unknown", first_seen=now, last_seen=now, source="admin", blocked=False)
        db.add(dev)
        db.flush()
        log_event(db, "registered", user=dbuser, device_id=dev.id, actor=actor, detail="added manually", commit=False)
        db.commit()
        return dev


def serialize_device(d: UserDevice, s: Optional[DeviceLimitSettings] = None) -> Dict:
    s = s or get_settings()
    active = (datetime.utcnow() - d.last_seen) <= timedelta(hours=s.active_window_hours)
    return {"id": d.id, "name": d.name, "device_type": d.device_type, "platform": d.platform, "os_version": d.os_version,
            "model": d.model, "client": d.client, "first_seen": d.first_seen, "last_seen": d.last_seen,
            "last_ip": d.last_ip, "blocked": bool(d.blocked), "source": d.source,
            "state": "blocked" if d.blocked else ("active" if active else "idle")}


# ------------------------------------------------------------------ housekeeping (scheduled)
def housekeeping() -> Dict[str, int]:
    s = get_settings()
    removed = pruned = 0
    with GetDB() as db:
        if s.enabled and s.removal_policy == "inactive_days":
            cutoff = datetime.utcnow() - timedelta(days=s.inactive_days)
            for d in db.query(UserDevice).filter(UserDevice.last_seen < cutoff).limit(1000).all():
                log_event(db, "removed", user_id=d.user_id, device_id=d.id, actor="system",
                          detail=f"inactive for more than {s.inactive_days} days", commit=False)
                db.delete(d)
                removed += 1
        # IP identities pile up (mobile networks change address): forget the ones not seen for a week (blocked ones stay)
        ip_cut = datetime.utcnow() - timedelta(hours=max(s.ip_window_hours, 168))
        for d in db.query(UserDevice).filter(UserDevice.device_type == "ip", UserDevice.blocked.is_(False),
                                             UserDevice.last_seen < ip_cut).limit(5000).all():
            db.delete(d)
            removed += 1
        pruned = db.query(DeviceEvent).filter(
            DeviceEvent.created_at < datetime.utcnow() - timedelta(days=s.history_retention_days)).delete(
            synchronize_session=False)
        db.commit()
    return {"removed": removed, "events_pruned": pruned}
