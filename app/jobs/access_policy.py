"""Access policy engine (active-time timer + hour/day schedule): one cheap pass every few seconds, a daily clean-up.
The pass reads only users that have a policy (or whose group has one) and writes only what changed."""
import logging

from app import logger, scheduler
from config import JOB_RECORD_USER_USAGES_INTERVAL


def access_policy_tick():
    try:
        from app.google_api import access
        r = access.run()
        if r.disabled or r.enabled or r.errors:
            logger.log(logging.INFO, "access-policy: disabled=%s enabled=%s credited=%s rolled=%s errors=%s"
                       % (r.disabled, r.enabled, r.credited, r.rolled, len(r.errors)))
    except Exception:                    # never let this job disturb the panel
        logger.exception("access-policy tick failed")


def access_policy_housekeeping():
    try:
        from app.google_api import access
        out = access.housekeeping()
        if any(out.values()):
            logger.log(logging.INFO, "access-policy housekeeping: %s" % out)
    except Exception:
        logger.exception("access-policy housekeeping failed")


scheduler.add_job(access_policy_tick, 'interval', seconds=max(5, int(JOB_RECORD_USER_USAGES_INTERVAL)),
                  coalesce=True, max_instances=1, id="access_policy")
scheduler.add_job(access_policy_housekeeping, 'interval', hours=24, coalesce=True, max_instances=1,
                  id="access_policy_housekeeping")
