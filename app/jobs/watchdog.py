"""Once a minute: remember memory use, check the database, give unused heap back to the OS (see app/utils/health.py)."""
from datetime import datetime, timedelta

from app import logger, scheduler


def panel_watchdog():
    try:
        from app.utils import health
        health.watchdog_tick()
    except Exception:
        logger.exception("panel watchdog failed")      # a watchdog must never be the thing that disturbs the panel


scheduler.add_job(panel_watchdog, "interval", seconds=60, coalesce=True, max_instances=1, id="panel_watchdog",
                  next_run_time=datetime.utcnow() + timedelta(seconds=20))
