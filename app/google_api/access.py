"""Access policy engine: an active-time budget (timer) and allowed hours/days (schedule) per user or per group.

Design rules
  * The timer counts ONLY while the user really moves traffic. Every traffic recorder (Xray, nodes, Hysteria 2) stamps
    ``users.online_at``; each new stamp is credited once. A pause longer than ``access_idle_gap_seconds`` is not counted,
    so the counter stops when use stops and continues when use resumes.
  * The engine only ever undoes what it did itself: it records ``auto_disabled_reason`` when it disables a user and only
    re-enables users carrying that mark. A user an administrator disabled by hand is never touched.
  * Everything stored is UTC; hours are evaluated in the policy's own time zone (default ``access_timezone``).
  * A failure for one user never stops the others, and nothing here can raise into the scheduler.
"""
import logging
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.db import GetDB
from app.db.models import AccessEvent, GroupAccessPolicy, User, UserAccessPolicy
from app.models.user import UserStatus
from config import JOB_RECORD_USER_USAGES_INTERVAL

log = logging.getLogger("uvicorn.error")

RESET_CHOICES = ("none", "daily", "weekly", "monthly")
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.I)
MAX_TIMER_SECONDS = 366 * 24 * 3600
MAX_RULES = 14


# ------------------------------------------------------------------ time zones
def resolve_tz(name: Optional[str], strict: bool = False) -> Optional[tzinfo]:
    """IANA name (``Asia/Ashgabat``) or fixed offset (``UTC+5``, ``+05:30``). ``strict``: None when unknown, else UTC."""
    n = (name or "").strip()
    if not n:
        return None if strict else timezone.utc
    if n.upper() in ("UTC", "GMT", "Z"):
        return timezone.utc
    m = _OFFSET_RE.match(n)
    if m:
        h, mi = int(m.group(2)), int(m.group(3) or 0)
        if h > 14 or mi > 59:
            return None if strict else timezone.utc
        delta = timedelta(hours=h, minutes=mi)
        return timezone(delta if m.group(1) == "+" else -delta)
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(n)
    except Exception:
        if n == "Asia/Ashgabat":          # no tzdata on the host: Turkmenistan has had no DST since 1992 (UTC+5)
            return timezone(timedelta(hours=5))
        return None if strict else timezone.utc


def same_user(stored: Optional[datetime], current: Optional[datetime]) -> bool:
    """True when a policy row that remembers ``users.created_at`` still belongs to that user (ids can be reused after a
    delete). Unknown on either side counts as 'same' so rows made by older code are never discarded."""
    if stored is None or current is None:
        return True
    return abs((stored - current).total_seconds()) < 0.001


def _default_tz_name() -> str:
    try:
        from app.google_api import settings as gs
        return gs.get().access_timezone
    except Exception:
        return "Asia/Ashgabat"


# ------------------------------------------------------------------ schedule (pure functions)
def _hhmm(s: Any) -> int:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(s))
    if not m or int(m.group(1)) > 24 or int(m.group(2)) > 59 or (int(m.group(1)) == 24 and int(m.group(2)) != 0):
        raise ValueError(f"time must be HH:MM (00:00-24:00): {s!r}")
    return int(m.group(1)) * 60 + int(m.group(2))


def _fmt(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def validate_schedule(raw: Optional[dict]) -> Optional[dict]:
    """Normalise a schedule or raise ValueError. None stays None (= inherit)."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("schedule must be an object")
    enabled = bool(raw.get("enabled", True))
    tz = str(raw.get("tz") or "").strip()
    if tz and resolve_tz(tz, strict=True) is None:
        raise ValueError(f"unknown time zone: {tz!r} (example: Asia/Ashgabat or UTC+5)")
    rules_in = raw.get("rules") or []
    if not isinstance(rules_in, list) or len(rules_in) > MAX_RULES:
        raise ValueError(f"at most {MAX_RULES} rules")
    rules = []
    for r in rules_in:
        if not isinstance(r, dict):
            raise ValueError("every rule must be an object {days,start,end}")
        days = r.get("days")
        days = list(range(7)) if days in (None, [], "all") else days
        try:
            days = sorted({int(d) for d in days})
        except (TypeError, ValueError):
            raise ValueError("days must be numbers 0-6 (0 = Monday)")
        if not days or any(d < 0 or d > 6 for d in days):
            raise ValueError("days must be numbers 0-6 (0 = Monday)")
        start, end = _hhmm(r.get("start", "00:00")), _hhmm(r.get("end", "24:00"))
        rules.append({"days": days, "start": _fmt(start), "end": "24:00" if end == 1440 else _fmt(end)})
    if enabled and not rules:
        raise ValueError("an enabled schedule needs at least one rule (days + start + end)")
    return {"enabled": enabled, "tz": tz, "rules": rules}


def schedule_allows(schedule: Optional[dict], now_utc: datetime, default_tz: Optional[str] = None) -> bool:
    """True when use is allowed at ``now_utc`` (naive UTC or aware). No / disabled schedule = always allowed.
    A rule whose end is before its start runs overnight (22:00-06:00 belongs to the day it STARTS on);
    start == end means the whole day."""
    if not schedule or not schedule.get("enabled", True):
        return True
    rules = schedule.get("rules") or []
    if not rules:
        return True
    tz = resolve_tz(schedule.get("tz") or default_tz or _default_tz_name())
    n = now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    local = n.astimezone(tz)
    minute, wd = local.hour * 60 + local.minute, local.weekday()
    for r in rules:
        days, s, e = set(r["days"]), _hhmm(r["start"]), _hhmm(r["end"])
        if s == e:
            if wd in days:
                return True
        elif s < e:
            if wd in days and s <= minute < e:
                return True
        else:                                                    # overnight
            if (wd in days and minute >= s) or (((wd - 1) % 7) in days and minute < e):
                return True
    return False


def next_schedule_change(schedule: Optional[dict], now_utc: datetime, default_tz: Optional[str] = None) -> Optional[datetime]:
    """UTC moment of the next allowed<->blocked switch within 8 days (minute resolution), else None."""
    if not schedule or not schedule.get("enabled", True) or not schedule.get("rules"):
        return None
    n = (now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)).replace(second=0, microsecond=0)
    cur = schedule_allows(schedule, n, default_tz)
    for i in range(1, 8 * 1440 + 1):
        t = n + timedelta(minutes=i)
        if schedule_allows(schedule, t, default_tz) != cur:
            return t
    return None


# ------------------------------------------------------------------ timer (pure functions)
def period_id(reset: Optional[str], now_utc: datetime, tz: tzinfo) -> str:
    if reset not in ("daily", "weekly", "monthly"):
        return "all"
    n = (now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)).astimezone(tz)
    if reset == "daily":
        return n.strftime("d%Y%m%d")
    if reset == "weekly":
        y, w, _ = n.isocalendar()
        return f"w{y}{w:02d}"
    return n.strftime("m%Y%m")


def credit_seconds(online_at: Optional[datetime], seen_at: Optional[datetime], gap: int, record_interval: int) -> int:
    """Seconds to credit for a new ``online_at`` stamp. Continuous use (stamps closer than ``gap``) credits the elapsed
    time between them; the first stamp after a longer pause credits one recording interval only (the pause is not used time)."""
    if online_at is None or (seen_at is not None and online_at <= seen_at):
        return 0
    if seen_at is None:
        return 0
    delta = (online_at - seen_at).total_seconds()
    return int(delta if delta <= gap else min(record_interval, delta))


def fmt_duration(sec: int) -> str:
    sec = max(0, int(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m:02d}m" if h else (f"{m}m {s:02d}s" if m else f"{s}s")


# ------------------------------------------------------------------ effective policy
@dataclass
class Effective:
    timer_limit: int = 0                     # seconds, 0 = none
    timer_reset: str = "none"
    schedule: Optional[dict] = None
    timer_source: str = "none"               # user | group | none
    schedule_source: str = "none"

    @property
    def active(self) -> bool:
        return bool(self.timer_limit) or bool(self.schedule and self.schedule.get("enabled", True) and self.schedule.get("rules"))


def effective_policy(own: Optional[UserAccessPolicy], grp: Optional[GroupAccessPolicy]) -> Effective:
    e = Effective()
    if own is not None and own.timer_limit_seconds is not None:
        e.timer_limit, e.timer_source = int(own.timer_limit_seconds), "user"
        e.timer_reset = own.timer_reset or (grp.timer_reset if grp and grp.timer_reset else "none")
    elif grp is not None and grp.timer_limit_seconds is not None:
        e.timer_limit, e.timer_source = int(grp.timer_limit_seconds), "group"
        e.timer_reset = (own.timer_reset if own is not None and own.timer_reset else None) or grp.timer_reset or "none"
    if own is not None and own.schedule is not None:
        e.schedule, e.schedule_source = own.schedule, "user"
    elif grp is not None and grp.schedule is not None:
        e.schedule, e.schedule_source = grp.schedule, "group"
    if e.timer_limit <= 0:
        e.timer_limit = 0
    return e


def policy_tz(e: Effective) -> tzinfo:
    return resolve_tz((e.schedule or {}).get("tz") or _default_tz_name())


def state_view(own: Optional[UserAccessPolicy], grp: Optional[GroupAccessPolicy], status: Optional[str],
               now: Optional[datetime] = None) -> Dict[str, Any]:
    """Everything the UI / bot shows for one user."""
    now = now or datetime.utcnow()
    e = effective_policy(own, grp)
    tz = policy_tz(e)
    used = int(own.timer_used_seconds or 0) if own is not None else 0
    pid = period_id(e.timer_reset, now, tz)
    if own is not None and own.timer_period and own.timer_period != pid:
        used = 0                                              # a new period started, the engine has not rolled it over yet
    remaining = max(0, e.timer_limit - used) if e.timer_limit else None
    allowed_sched = schedule_allows(e.schedule, now, None)
    nxt = next_schedule_change(e.schedule, now) if e.schedule else None
    return {
        "effective": {"timer_limit_seconds": e.timer_limit, "timer_reset": e.timer_reset, "schedule": e.schedule,
                      "timer_source": e.timer_source, "schedule_source": e.schedule_source,
                      "timezone": getattr(tz, "key", None) or str(tz)},
        "state": {"timer_used_seconds": used, "timer_remaining_seconds": remaining,
                  "timer_exhausted": bool(e.timer_limit and used >= e.timer_limit),
                  "schedule_allowed_now": allowed_sched,
                  "next_schedule_change": nxt.astimezone(timezone.utc).replace(tzinfo=None).isoformat() + "Z" if nxt else None,
                  "auto_disabled_reason": own.auto_disabled_reason if own is not None else None,
                  "status": status},
    }


# ------------------------------------------------------------------ engine
_run_lock = threading.Lock()


@dataclass
class RunResult:
    checked: int = 0
    credited: int = 0
    disabled: int = 0
    enabled: int = 0
    rolled: int = 0
    errors: List[str] = field(default_factory=list)


def log_event(db, type_: str, user_id: Optional[int], username: Optional[str], detail: str = "", actor: str = "system") -> None:
    db.add(AccessEvent(user_id=user_id, username=username, type=type_, detail=(detail or "")[:255] or None,
                       actor=(actor or "system")[:34], created_at=datetime.utcnow()))


def _disable(db, uid: int, reason: str, detail: str) -> bool:
    from app import xray
    from app.db import crud
    from app.models.user import UserResponse
    from app.utils import report
    dbuser = crud.get_user_by_id(db, uid)
    if dbuser is None or dbuser.status != UserStatus.active:
        return False
    crud.update_user_status(db, dbuser, UserStatus.disabled)
    try:
        xray.operations.remove_user(dbuser)
    except Exception as exc:       # the core may be stopped; the status is what matters (a core reload re-reads it)
        log.warning("access: removing %s from the core failed: %s", dbuser.username, exc)
    own = db.get(UserAccessPolicy, uid)
    if own is None:
        own = UserAccessPolicy(user_id=uid, user_created_at=dbuser.created_at)
        db.add(own)
    own.auto_disabled_reason, own.auto_disabled_at = reason, datetime.utcnow()
    log_event(db, f"{reason}_stop", uid, dbuser.username, detail)
    db.commit()
    try:
        report.status_change(username=dbuser.username, status=UserStatus.disabled,
                             user=UserResponse.model_validate(dbuser), user_admin=dbuser.admin)
    except Exception:
        pass
    log.info('access: user "%s" disabled (%s) %s', dbuser.username, reason, detail)
    return True


def _enable(db, uid: int, why: str) -> bool:
    from app import xray
    from app.db import crud
    from app.models.user import UserResponse
    from app.utils import report
    dbuser = crud.get_user_by_id(db, uid)
    own = db.get(UserAccessPolicy, uid)
    if dbuser is None or own is None:
        return False
    if dbuser.status != UserStatus.disabled:
        own.auto_disabled_reason = None
        db.commit()
        return False
    crud.update_user_status(db, dbuser, UserStatus.active)
    try:
        xray.operations.update_user(dbuser)
    except Exception as exc:
        log.warning("access: adding %s to the core failed: %s", dbuser.username, exc)
    own.auto_disabled_reason, own.auto_disabled_at = None, None
    log_event(db, "restored", uid, dbuser.username, why)
    db.commit()
    try:
        report.status_change(username=dbuser.username, status=UserStatus.active,
                             user=UserResponse.model_validate(dbuser), user_admin=dbuser.admin)
    except Exception:
        pass
    log.info('access: user "%s" re-enabled (%s)', dbuser.username, why)
    return True


_flag = {"at": 0.0, "v": True}


def _any_policy(db) -> bool:
    """Cached for 20 s: a panel without any policy costs the 10-second tick two index probes at most once per 20 s."""
    import time as _t
    if _t.monotonic() - _flag["at"] < 20:
        return _flag["v"]
    v = (db.query(UserAccessPolicy.user_id).first() is not None) or any(
        g.timer_limit_seconds is not None or g.schedule is not None for g in db.query(GroupAccessPolicy).all())
    _flag.update(at=_t.monotonic(), v=v)
    return v


def invalidate() -> None:
    _flag["at"] = 0.0


def _release_all(res: "RunResult") -> None:
    """The engine was switched off: everybody it had paused gets access back (nobody else would ever re-enable them)."""
    with _run_lock, GetDB() as db:
        paused = [r[0] for r in db.query(UserAccessPolicy.user_id).filter(UserAccessPolicy.auto_disabled_reason.isnot(None)).all()]
        for uid in paused:
            try:
                res.enabled += int(_enable(db, uid, "the access engine was switched off"))
            except Exception as exc:
                db.rollback()
                res.errors.append(f"{uid}: {exc}")


def run(ids: Optional[Iterable[int]] = None, now: Optional[datetime] = None) -> RunResult:
    """One evaluation pass over ``ids`` (None = every user that has, or whose group has, a policy)."""
    res = RunResult()
    from app.google_api import settings as gs
    cfg = gs.get()
    if not cfg.access_engine_enabled:
        _release_all(res)
        return res
    now = now or datetime.utcnow()
    gap = max(int(cfg.access_idle_gap_seconds), 3 * int(JOB_RECORD_USER_USAGES_INTERVAL))
    rec = max(1, int(JOB_RECORD_USER_USAGES_INTERVAL))
    with _run_lock:
        actions: List[Tuple[str, int, str, str]] = []
        try:
            with GetDB() as db:
                if ids is None and not _any_policy(db):
                    return res
                groups = {g.group_id: g for g in db.query(GroupAccessPolicy).all()
                          if g.timer_limit_seconds is not None or g.schedule is not None}
                owns = {p.user_id: p for p in db.query(UserAccessPolicy).all()}
                if not groups and not owns:
                    return res
                q = db.query(User.id, User.status, User.online_at, User.group_id, User.created_at, User.username)
                if ids is not None:
                    ids = list(ids)
                    if not ids:
                        return res
                    q = q.filter(User.id.in_(ids))
                else:
                    from sqlalchemy import or_
                    conds = []
                    if owns:
                        conds.append(User.id.in_(list(owns)) if len(owns) < 900 else User.id.isnot(None))
                    if groups:
                        conds.append(User.group_id.in_(list(groups)))
                    q = q.filter(or_(*conds))
                seen_users = set()
                for uid, status, online_at, gid, created_at, uname in q.all():
                    seen_users.add(uid)
                    res.checked += 1
                    own = owns.get(uid)
                    if own is not None and not same_user(own.user_created_at, created_at):
                        db.delete(own)                                  # the id now belongs to a different (new) user
                        owns.pop(uid, None)
                        own = None
                    e = effective_policy(own, groups.get(gid))
                    if own is None and not e.active:
                        continue
                    if own is None:                                     # group policy: a per-user state row holds the counter
                        own = UserAccessPolicy(user_id=uid, user_created_at=created_at, timer_used_seconds=0,
                                               timer_seen_at=online_at)
                        db.add(own)
                        owns[uid] = own
                    elif own.user_created_at is None:
                        own.user_created_at = created_at
                    st = getattr(status, "value", status)
                    tz = policy_tz(e)
                    pid = period_id(e.timer_reset, now, tz)
                    if own.timer_period != pid:                         # first sight or a new reset period
                        if own.timer_period is not None:
                            res.rolled += 1
                        own.timer_period, own.timer_used_seconds = pid, 0
                    if e.timer_limit and st == "active" and not own.auto_disabled_reason:
                        c = credit_seconds(online_at, own.timer_seen_at, gap, rec)
                        if c:
                            own.timer_used_seconds = int(own.timer_used_seconds or 0) + c
                            res.credited += 1
                    if online_at is not None and (own.timer_seen_at is None or online_at > own.timer_seen_at):
                        own.timer_seen_at = online_at
                    exhausted = bool(e.timer_limit and int(own.timer_used_seconds or 0) >= e.timer_limit)
                    in_sched = schedule_allows(e.schedule, now, None)
                    want = "timer" if exhausted else ("schedule" if not in_sched else None)
                    mark = own.auto_disabled_reason
                    if st == "active":
                        if mark:
                            own.auto_disabled_reason = mark = None      # an administrator re-enabled the user by hand
                        if want:
                            actions.append(("disable", uid, want, _why(want, e, own)))
                    elif st == "disabled" and mark:
                        if want is None:
                            actions.append(("enable", uid, "", "allowed again"))
                        elif want != mark:
                            own.auto_disabled_reason = want
                    elif mark:                                          # limited / expired / on_hold: not ours any more
                        own.auto_disabled_reason = None
                # rows of users that no longer exist are dropped
                if ids is None:
                    for uid in [u for u in owns if u not in seen_users and len(owns) < 900]:
                        if db.query(User.id).filter(User.id == uid).first() is None:
                            db.query(UserAccessPolicy).filter(UserAccessPolicy.user_id == uid).delete(synchronize_session=False)
                db.commit()
                for kind, uid, reason, detail in actions:
                    try:
                        if kind == "disable":
                            res.disabled += int(_disable(db, uid, reason, detail))
                        else:
                            res.enabled += int(_enable(db, uid, detail))
                    except Exception as exc:
                        db.rollback()
                        res.errors.append(f"{uid}: {exc}")
                        log.warning("access: user id %s %s failed: %s", uid, kind, exc)
        except Exception as exc:
            res.errors.append(str(exc))
            log.exception("access engine pass failed")
    return res


def _why(want: str, e: Effective, own: UserAccessPolicy) -> str:
    if want == "timer":
        return f"time budget used up ({fmt_duration(int(own.timer_used_seconds or 0))} of {fmt_duration(e.timer_limit)})"
    return "outside the allowed hours"


def housekeeping() -> Dict[str, int]:
    """Daily: trim the audit trail and drop policy rows without a user (or with a reused id)."""
    out = {"events": 0, "orphans": 0}
    with GetDB() as db:
        out["events"] = db.query(AccessEvent).filter(
            AccessEvent.created_at < datetime.utcnow() - timedelta(days=90)).delete(synchronize_session=False)
        for p in db.query(UserAccessPolicy).all():
            u = db.query(User.id, User.created_at).filter(User.id == p.user_id).first()
            if u is None or not same_user(p.user_created_at, u[1]):
                db.delete(p)
                out["orphans"] += 1
        db.commit()
    return out
