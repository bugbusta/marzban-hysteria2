import logging

from app import logger, scheduler


def device_limit_housekeeping():
    """Daily: drop stale devices (inactive_days) and old history. No-op while the feature is disabled."""
    try:
        from app.device_limit import service
        result = service.housekeeping()
        if result and any(result.values()):
            logger.log(logging.INFO, "device-limit housekeeping: %s" % result)
    except Exception:  # never let this job disturb the panel
        logger.exception("device-limit housekeeping failed")


scheduler.add_job(device_limit_housekeeping, 'interval', coalesce=True, hours=24, max_instances=1)


try:                                    # warm the settings cache so response serialisation never needs a database round-trip
    from app.device_limit import service as _service
    _service.get_settings(fresh=True)
except Exception:                       # tables not migrated yet: the next get_settings() retries
    pass
