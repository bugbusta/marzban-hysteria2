import logging

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from apscheduler.executors.pool import ThreadPoolExecutor

from config import (ALLOWED_ORIGINS, DOCS, SCHEDULER_MISFIRE_GRACE_TIME, SCHEDULER_WORKERS,
                    XRAY_SUBSCRIPTION_PATH)

__version__ = "0.8.4"

app = FastAPI(
    title="MarzbanAPI",
    description="Unified GUI Censorship Resistant Solution Powered by Xray",
    version=__version__,
    docs_url="/docs" if DOCS else None,
    redoc_url="/redoc" if DOCS else None,
)

# Every job runs at most once at a time (a slow run never stacks copies of itself on top of a struggling panel),
# a delayed slot is run late once instead of being dropped, and the worker pool has room for all periodic jobs
# even when a few of them are blocked on a database / gRPC / Hysteria call.
scheduler = BackgroundScheduler(
    executors={"default": ThreadPoolExecutor(max(4, SCHEDULER_WORKERS))},
    job_defaults={"max_instances": 1, "coalesce": True, "misfire_grace_time": max(1, SCHEDULER_MISFIRE_GRACE_TIME)},
    timezone="UTC",
)


def _log_slow_jobs(event):
    """Background jobs that take long are what makes the panel (and, on a small VPS, the proxy) stutter. Make them
    visible: `docker compose logs marzban | grep slow-job`. Threshold: SLOW_JOB_SECONDS (default 2, 0 = off)."""
    import time as _t
    started = _starts.pop((event.job_id, getattr(event, "scheduled_run_time", None)), None)
    took = (_t.monotonic() - started) if started is not None else None
    try:
        from app.utils import health as _health
        err = None
        if getattr(event, "exception", None) is not None:
            err = f"{type(event.exception).__name__}: {event.exception}"
        _health.record_job(event.job_id, took, err)
    except Exception:
        pass
    if took is not None and _SLOW_JOB_SECONDS and took > _SLOW_JOB_SECONDS:
        logger.warning("slow-job %s took %.1fs", event.job_id, took)


def _mark_job_start(event):
    import time as _t
    if len(_starts) < 256:
        _starts[(event.job_id, getattr(event, "scheduled_run_times", [None])[0])] = _t.monotonic()


try:
    import os as _os
    from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED, EVENT_JOB_SUBMITTED
    _starts: dict = {}
    _SLOW_JOB_SECONDS = float(_os.environ.get("SLOW_JOB_SECONDS", "2"))
    scheduler.add_listener(_mark_job_start, EVENT_JOB_SUBMITTED)
    scheduler.add_listener(_log_slow_jobs, EVENT_JOB_EXECUTED | EVENT_JOB_ERROR)
except Exception:  # diagnostics must never stop the panel from starting
    pass
logger = logging.getLogger("uvicorn.error")

from starlette.middleware.gzip import GZipMiddleware  # noqa: E402


class _PanelGZip(GZipMiddleware):
    """Compress the dashboard bundle (2.8 MB of JS -> ~0.8 MB: the difference between seconds and a minute on a throttled
    link) and large API answers, but leave subscription responses alone: VPN clients expect them byte-exact."""

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").startswith(f"/{XRAY_SUBSCRIPTION_PATH.strip('/')}/"):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


app.add_middleware(_PanelGZip, minimum_size=1024, compresslevel=5)


class _Timing:
    """Pure ASGI (no per-request task / body buffering): records the time until the response starts for API and
    subscription requests, so the System tab can tell a slow panel from a slow client link."""

    def __init__(self, app):
        self.inner = app
        self.sub_prefix = f"/{XRAY_SUBSCRIPTION_PATH.strip('/')}/"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        import time as _t
        from app.utils import health as _h
        path = scope.get("path", "")
        cat = _h.categorize(path, self.sub_prefix)
        if cat is None:
            return await self.inner(scope, receive, send)
        t0, seen = _t.perf_counter(), []

        async def _send(message):
            if message["type"] == "http.response.start" and not seen:
                seen.append(1)
                try:
                    _h.record_request(cat, path, _t.perf_counter() - t0, message.get("status", 0))
                except Exception:
                    pass
            await send(message)
        try:
            await self.inner(scope, receive, _send)
        except Exception:
            if not seen:
                _h.record_request(cat, path, _t.perf_counter() - t0, 500)
            raise


from app.db.base import engine as _engine  # noqa: E402
from app.utils.admission import Admission, default_slots  # noqa: E402

_pool = _engine.pool
_capacity = _pool.size() + max(getattr(_pool, "_max_overflow", 0), 0) if hasattr(_pool, "size") else 40
app.add_middleware(Admission, prefixes=("/api/", f"/{XRAY_SUBSCRIPTION_PATH.strip('/')}/"), slots=default_slots(_capacity))
app.add_middleware(_Timing)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
from app import dashboard, jobs, routers, telegram  # noqa
from app.routers import api_router  # noqa

app.include_router(api_router)


def use_route_names_as_operation_ids(app: FastAPI) -> None:
    for route in app.routes:
        if isinstance(route, APIRoute):
            route.operation_id = route.name


use_route_names_as_operation_ids(app)


@app.on_event("startup")
def on_startup():
    paths = [f"{r.path}/" for r in app.routes]
    paths.append("/api/")
    if f"/{XRAY_SUBSCRIPTION_PATH}/" in paths:
        raise ValueError(
            f"you can't use /{XRAY_SUBSCRIPTION_PATH}/ as subscription path it reserved for {app.title}"
        )
    try:
        from app.google_api import feed
        feed.install()
        from app.google_api.seed import apply_seed
        apply_seed()
        from app.google_api.bot_link import provision
        provision()
    except Exception as exc:  # optional first-boot step, never fatal
        logger.warning("google-api seed skipped: %s", exc)
    scheduler.start()


@app.on_event("shutdown")
def on_shutdown():
    scheduler.shutdown()


@app.exception_handler(RequestValidationError)
def validation_exception_handler(request: Request, exc: RequestValidationError):
    details = {}
    for error in exc.errors():
        details[error["loc"][-1]] = error.get("msg")
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        content=jsonable_encoder({"detail": details}),
    )
