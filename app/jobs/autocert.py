import logging

from app import app, scheduler

logger = logging.getLogger("uvicorn.error")


def autocert_maintenance():
    """Daily: renew certificates that are due, delete the ones nothing used for the configured grace period."""
    try:
        from app.autocert import manager
        res = manager.maintenance()
        if res["renewed"] or res["deleted"]:
            logger.info("autocert: renewing %s, deleted %s", res["renewed"], res["deleted"])
    except Exception as exc:
        logger.warning("autocert maintenance failed: %s", exc)


@app.on_event("startup")
def start_autocert():
    scheduler.add_job(autocert_maintenance, "interval", hours=12, coalesce=True, max_instances=1,
                      id="autocert_maintenance", misfire_grace_time=3600)
