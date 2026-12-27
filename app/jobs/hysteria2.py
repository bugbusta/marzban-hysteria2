import logging

from app import app, scheduler
from config import (
    HYSTERIA2_CERT_CHECK_INTERVAL,
    HYSTERIA2_ENABLED,
    HYSTERIA2_HEALTHCHECK_INTERVAL,
    HYSTERIA2_STATS_INTERVAL,
)

logger = logging.getLogger("uvicorn.error")

if HYSTERIA2_ENABLED:
    from app.hysteria2 import cleanup, hooks, hosts as hostmod, store
    from app.hysteria2.service import service
    from app.hysteria2.stats import sync_stats

    def hysteria2_watchdog():
        service.watchdog()
        hooks.flush_userpass_if_dirty()

    def hysteria2_stats():
        sync_stats()

    def hysteria2_cert_check():
        """Record certificate health so the dashboard can show expiry / failures without a click."""
        from datetime import datetime
        from app.hysteria2 import certs
        try:
            settings = store.load_settings()
            if not settings.enabled:
                return
            problems = []
            for port, (_grp, eff) in hostmod.plan(settings).items():
                rep = certs.certificate_report(eff, hostmod.acme_dir(port))
                for c in rep.get("certificates", []):
                    problems += [f"UDP {port}: {m}" for m in c.get("errors", []) + c.get("warnings", [])]
                    if c.get("issued") is False:
                        problems.append(f"UDP {port}: " + c.get("error", "certificate not issued"))
            store.update_state(cert_check={"at": datetime.utcnow().isoformat() + "Z", "problems": problems})
        except Exception as exc:
            logger.warning("hysteria2: certificate check failed: %s", exc)

    def hysteria2_cleanup():
        """Weekly: delete certificate material nothing uses any more (see app/hysteria2/cleanup.py)."""
        try:
            res = cleanup.run()
            if res["removed"]:
                logger.info("hysteria2: clean-up removed %d old item(s), freed %d bytes",
                            len(res["removed"]), res["freed_bytes"])
        except Exception as exc:
            logger.warning("hysteria2: clean-up failed: %s", exc)

    @app.on_event("startup")
    def start_hysteria2():
        # Hysteria 2 needs the DB row/table; migrations ran before the app started (see Dockerfile CMD).
        service.start_if_enabled()
        scheduler.add_job(hysteria2_watchdog, "interval", seconds=HYSTERIA2_HEALTHCHECK_INTERVAL,
                          coalesce=True, max_instances=1, id="hysteria2_watchdog")
        scheduler.add_job(hysteria2_stats, "interval", seconds=HYSTERIA2_STATS_INTERVAL,
                          coalesce=True, max_instances=1, id="hysteria2_stats")
        scheduler.add_job(hysteria2_cert_check, "interval", seconds=HYSTERIA2_CERT_CHECK_INTERVAL,
                          coalesce=True, max_instances=1, id="hysteria2_cert_check")
        scheduler.add_job(hysteria2_cleanup, "interval", days=7, coalesce=True, max_instances=1,
                          id="hysteria2_cleanup", misfire_grace_time=3600)

    @app.on_event("shutdown")
    def stop_hysteria2():
        service.shutdown()
