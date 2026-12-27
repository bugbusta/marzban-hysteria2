"""Telegram network resilience: retry requests that never left the machine, and handle errors instead of dumping traces."""
import asyncio
import logging

import httpx
from telegram.error import BadRequest, NetworkError, RetryAfter
from telegram.request import HTTPXRequest

log = logging.getLogger(__name__)

RETRY_DELAYS = (1.0, 3.0)
# nothing was sent in these cases, so sending again cannot produce a double message
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
HARMLESS = ("message is not modified", "query is too old", "message to edit not found")


class RetryingRequest(HTTPXRequest):
    async def do_request(self, *args, **kwargs):
        for delay in (*RETRY_DELAYS, None):
            try:
                return await super().do_request(*args, **kwargs)
            except NetworkError as exc:
                if delay is None or not isinstance(exc.__cause__, NOT_SENT):
                    raise
                log.info("Telegram unreachable (%s), retrying in %.0f s", type(exc.__cause__).__name__, delay)
                await asyncio.sleep(delay)


async def on_error(update, context):
    err = context.error
    if isinstance(err, BadRequest):
        if any(t in str(err).lower() for t in HARMLESS):
            return                                  # e.g. the same button pressed twice: nothing to change
    elif isinstance(err, (NetworkError, RetryAfter)):
        log.warning("Telegram connection problem: %s", err)
        return
    log.error("Unhandled bot error", exc_info=err)
