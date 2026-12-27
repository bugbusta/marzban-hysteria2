"""Lets only a bounded number of API / subscription requests work at the same time; the rest wait in the event loop.

Why: every request takes a database connection in a dependency and then waits for one of the ~40 worker threads. Under a
burst (about 100 simultaneous subscription refreshes) all pooled connections were held by requests waiting for a thread,
while all threads were waiting for a connection: the panel stopped answering and did not recover. A waiting request here
holds neither a connection nor a thread, so it costs almost nothing, also on a small VPS."""
import asyncio
import os

# held open on purpose while nothing happens: it must not occupy a slot
EXEMPT = ("/api/google-api/poll",)
BODY_TIMEOUT = float(os.environ.get("REQUEST_BODY_TIMEOUT", "20"))   # seconds a client may take to send its request
BODY_BUFFER = 1024 * 1024                                              # larger uploads are streamed after this much


def default_slots(pool_capacity: int) -> int:
    """One request may need several connections (its own plus short nested ones), and the background jobs need some too."""
    env = os.environ.get("REQUEST_CONCURRENCY", "")
    if env.isdigit() and int(env) > 0:
        return int(env)
    return max(4, min(16, pool_capacity // 5))


async def _buffered(receive):
    """Collect the request body (up to BODY_BUFFER) and return a ``receive`` that replays it."""
    messages, size = [], 0
    while True:
        m = await receive()
        messages.append(m)
        size += len(m.get("body", b""))
        if m["type"] != "http.request" or not m.get("more_body") or size >= BODY_BUFFER:
            break

    async def replay():
        return messages.pop(0) if messages else await receive()
    return replay


class Admission:
    def __init__(self, app, prefixes, slots: int, max_wait: float = 30.0):
        self.app = app
        self.prefixes = tuple(prefixes)
        self.slots = slots
        self.max_wait = max_wait
        self._sem = asyncio.Semaphore(slots)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith(self.prefixes) or path.rstrip("/").endswith(EXEMPT):
            return await self.app(scope, receive, send)
        if scope.get("method", "GET") not in ("GET", "HEAD", "OPTIONS"):
            # read the request BEFORE taking a slot: a client that never finishes sending must not block everybody else
            try:
                receive = await asyncio.wait_for(_buffered(receive), BODY_TIMEOUT)
            except asyncio.TimeoutError:
                await send({"type": "http.response.start", "status": 408, "headers": [(b"content-type", b"text/plain"),
                                                                                      (b"connection", b"close")]})
                await send({"type": "http.response.body", "body": b"Request was not received in time"})
                return
        try:
            await asyncio.wait_for(self._sem.acquire(), self.max_wait)
        except asyncio.TimeoutError:
            await send({"type": "http.response.start", "status": 503,
                        "headers": [(b"content-type", b"text/plain"), (b"retry-after", b"10")]})
            await send({"type": "http.response.body", "body": b"Server is busy, try again shortly"})
            return
        held = True

        def release():
            nonlocal held
            if held:
                held = False
                self._sem.release()

        async def _send(message):
            # the work is done once the answer starts (database sessions are closed by then): a slow phone downloading
            # the answer must not keep others waiting
            if message["type"] == "http.response.start":
                release()
            await send(message)

        try:
            await self.app(scope, receive, _send)
        finally:
            release()
