"""Traffic accounting from the official Hysteria 2 Traffic Stats API into Marzban's user usage.

Double-count protection: ``GET /traffic?clear=1`` atomically returns *and zeroes* the counters,
so each byte is read exactly once. If the DB write fails, the fetched delta is kept in memory and
merged into the next tick (never re-read from hysteria), so it is neither lost nor counted twice.
Per hysteria docs, ``tx`` = upload and ``rx`` = download from the client's perspective.
"""
import logging
import threading
from collections import defaultdict
from datetime import datetime
from typing import Dict

from sqlalchemy import and_, bindparam, func, update

from app.db import GetDB
from app.utils.lanes import USAGE_ROWS
from app.db.models import Admin, Hysteria2UserStats, NodeUserUsage, System, User

from . import store
from .service import service
from .users import cache

log = logging.getLogger("uvicorn.error")

_lock = threading.Lock()
_pending_lock = threading.Lock()     # guards _pending only; never held while talking to a process or the database
_pending: Dict[str, Dict[str, int]] = defaultdict(lambda: {"tx": 0, "rx": 0})


def _add_pending(fetched) -> None:
    with _pending_lock:
        for identity, counters in (fetched or {}).items():
            _pending[identity]["tx"] += int(counters.get("tx", 0))
            _pending[identity]["rx"] += int(counters.get("rx", 0))


def collect(inst) -> None:
    """Called right before a process is stopped: its counters live in its memory and would be lost with it."""
    try:
        _add_pending(inst.stats("GET", "/traffic?clear=1"))
    except Exception as exc:
        log.debug("hysteria2[%s]: no final traffic counters: %s", inst.port, exc)


def _chunks(seq, n=400):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _record(deltas: Dict[int, Dict[str, int]]) -> None:
    with USAGE_ROWS:
        _record_rows(deltas)


def _record_rows(deltas: Dict[int, Dict[str, int]]) -> None:
    """Write one tick of usage with a fixed number of queries (not 3+ per user): rows are fetched in batches."""
    now = datetime.utcnow()
    hour = datetime.fromisoformat(now.strftime("%Y-%m-%dT%H:00:00"))
    with GetDB() as db:
        uids = list(deltas)
        users: Dict[int, User] = {}
        stats: Dict[int, Hysteria2UserStats] = {}
        usages: Dict[int, NodeUserUsage] = {}
        for chunk in _chunks(uids):
            users.update({u.id: u for u in db.query(User).filter(User.id.in_(chunk)).all()})
            stats.update({r.user_id: r for r in db.query(Hysteria2UserStats).filter(Hysteria2UserStats.user_id.in_(chunk)).all()})
            usages.update({r.user_id: r for r in db.query(NodeUserUsage).filter(and_(
                NodeUserUsage.user_id.in_(chunk), NodeUserUsage.node_id.is_(None),
                NodeUserUsage.created_at == hour)).all()})
        admin_totals: Dict[int, int] = defaultdict(int)
        user_rows, up, down = [], 0, 0
        for uid, d in deltas.items():
            user = users.get(uid)
            if user is None:
                continue
            total = d["tx"] + d["rx"]
            user_rows.append({"uid": uid, "value": total})
            up, down = up + d["tx"], down + d["rx"]
            if user.admin_id:
                admin_totals[user.admin_id] += total

            row = stats.get(uid)
            if row is None:
                row = Hysteria2UserStats(user_id=uid, upload=0, download=0)
                db.add(row)
            row.upload = (row.upload or 0) + d["tx"]
            row.download = (row.download or 0) + d["rx"]
            row.last_activity = now

            usage = usages.get(uid)
            if usage is None:
                db.add(NodeUserUsage(user_id=uid, node_id=None, created_at=hour, used_traffic=total))
            else:
                usage.used_traffic = (usage.used_traffic or 0) + total
        # added inside the database, never "read, add, write back": the Xray job and a traffic reset change the same columns
        con = db.connection()
        db.flush()
        if user_rows:
            con.execute(update(User.__table__).where(User.__table__.c.id == bindparam("uid")).values(
                used_traffic=func.coalesce(User.__table__.c.used_traffic, 0) + bindparam("value"), online_at=now), user_rows)
            con.execute(update(System.__table__).values(uplink=func.coalesce(System.__table__.c.uplink, 0) + up,
                                                        downlink=func.coalesce(System.__table__.c.downlink, 0) + down))
        if admin_totals:
            con.execute(update(Admin.__table__).where(Admin.__table__.c.id == bindparam("aid")).values(
                users_usage=func.coalesce(Admin.__table__.c.users_usage, 0) + bindparam("value")),
                [{"aid": a, "value": v} for a, v in admin_totals.items()])
        db.commit()


def sync_stats() -> Dict:
    """Pull counters, record usage, then enforce account state on live sessions."""
    result = {"users": 0, "bytes": 0, "kicked": 0, "error": None}
    running = service.is_running()
    if not running and not _pending:
        return result
    with _lock:
        try:
            fetched = service.fetch_traffic(clear=True) if running else {}
        except Exception as exc:
            result["error"] = f"stats API unreachable: {exc}"
            store.update_state(last_stats={"at": datetime.utcnow().isoformat() + "Z", "error": result["error"]})
            return result

        _add_pending(fetched)
        with _pending_lock:                       # work on a copy: a stopping process may add counters meanwhile
            batch = {k: dict(v) for k, v in _pending.items()}
            _pending.clear()

        deltas: Dict[int, Dict[str, int]] = {}
        for identity, d in batch.items():
            acc = cache.by_identity(identity)
            if acc is None:
                cache.invalidate()
                acc = cache.by_identity(identity)
            if acc is None:
                continue                  # user deleted / credential removed meanwhile
            if d["tx"] or d["rx"]:
                deltas[acc.user_id] = d

        try:
            if deltas:
                _record(deltas)
            result["users"] = len(deltas)
            result["bytes"] = sum(d["tx"] + d["rx"] for d in deltas.values())
        except Exception as exc:
            log.error("hysteria2: recording usage failed, will retry next tick: %s", exc)
            result["error"] = f"database write failed: {exc}"
            _add_pending(batch)

        cache.add_usage({uid: d["tx"] + d["rx"] for uid, d in deltas.items()} if result["error"] is None else {})
        result["kicked"] = _enforce() if running else 0
        store.update_state(last_stats={"at": datetime.utcnow().isoformat() + "Z", **{
            k: result[k] for k in ("users", "bytes", "kicked", "error")}})
    return result


def _enforce() -> int:
    """Disconnect live sessions whose Marzban account is no longer allowed (limited/expired/...)."""
    try:
        online = service.fetch_online()
    except Exception:
        return 0
    bad = []
    for identity in online:
        acc = cache.by_identity(identity)
        if acc is None or not acc.allowed():
            bad.append(identity)
    if bad:
        try:
            service.kick(bad)
        except Exception as exc:
            log.warning("hysteria2: kick failed: %s", exc)
            return 0
    return len(bad)
