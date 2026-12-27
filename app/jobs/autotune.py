import logging

import tuning
from app import logger, scheduler
from app.db import GetDB
from datetime import datetime, timedelta

_state = tuning.RUNTIME
JOB_NAMES = {"JOB_RECORD_USER_USAGES_INTERVAL": "record_user_usages", "JOB_REVIEW_USERS_INTERVAL": "review"}


def autotune():  # also called right after the operator changes the mode in the panel
    """Re-size the polling jobs for the current number of users (only the ones the operator did not pin)."""
    try:
        from sqlalchemy import text
        with GetDB() as db:
            users = int(db.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0)
        prof = tuning.profile()
        adaptive = tuning.adaptive_factor() if prof["mode"] == "auto" else {"factor": 1.0, "reasons": []}
        _state["adaptive"] = adaptive
        wanted = tuning.user_scaled_intervals(users, prof["tier"], prof["effective"], adaptive["factor"])
        _state["users"] = users
        for var, seconds in wanted.items():
            if tuning.pinned(var):
                continue
            for job in scheduler.get_jobs():
                if getattr(job.func, "__name__", "") == JOB_NAMES[var]:
                    current = getattr(job.trigger, "interval", None)
                    if current is not None and int(current.total_seconds()) != seconds:
                        job.reschedule("interval", seconds=seconds)
                        logger.log(logging.INFO, f"autotune: {JOB_NAMES[var]} interval -> {seconds}s ({users} users)")
                    _state["intervals"][var] = seconds
    except Exception:
        logger.exception("autotune failed")  # never disturb the panel


scheduler.add_job(autotune, "interval", coalesce=True, minutes=5, max_instances=1,
                  next_run_time=datetime.utcnow() + timedelta(seconds=90))
