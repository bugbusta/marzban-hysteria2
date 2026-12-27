"""Nightly database upkeep so a long-running panel does not slowly degrade:
- prune hourly per-user / per-node traffic rows older than USAGE_RETENTION_DAYS (they grow forever otherwise: users x
  nodes x 24 rows per day, and every usage chart scans them). Lifetime totals live in users.used_traffic and are untouched.
- SQLite only: refresh planner statistics and truncate the WAL file so it cannot grow without bound."""
import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import text

from app import logger, scheduler
from app.db import GetDB
from app.db.models import NodeUsage, NodeUserUsage
from config import SQLALCHEMY_DATABASE_URL, USAGE_RETENTION_DAYS

BATCH = 5000


def prune_usages(days: int = USAGE_RETENTION_DAYS) -> dict:
    if not days or days < 1:
        return {"node_user_usages": 0, "node_usages": 0}
    cutoff = datetime.utcnow() - timedelta(days=days)
    out = {}
    for model, name in ((NodeUserUsage, "node_user_usages"), (NodeUsage, "node_usages")):
        total = 0
        while True:
            with GetDB() as db:
                ids = [i for (i,) in db.query(model.id).filter(model.created_at < cutoff).limit(BATCH).all()]
                if not ids:
                    break
                db.query(model).filter(model.id.in_(ids)).delete(synchronize_session=False)
                db.commit()
            total += len(ids)
            time.sleep(0.05)               # leave the database to the request / usage jobs between batches
        out[name] = total
    return out


def sqlite_upkeep() -> None:
    if not SQLALCHEMY_DATABASE_URL.startswith("sqlite"):
        return
    with GetDB() as db:
        db.execute(text("PRAGMA optimize"))
        db.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))


def db_maintenance():
    try:
        pruned = prune_usages()
        sqlite_upkeep()
        if any(pruned.values()):
            logger.log(logging.INFO, "db maintenance: pruned %s" % pruned)
    except Exception:                      # never let housekeeping disturb the panel
        logger.exception("db maintenance failed")


scheduler.add_job(db_maintenance, 'interval', coalesce=True, hours=24, max_instances=1,
                  next_run_time=datetime.now() + timedelta(minutes=30))
