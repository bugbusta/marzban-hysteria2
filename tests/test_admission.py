import asyncio

from app.utils.admission import Admission, default_slots


def _scope(path):
    return {"type": "http", "path": path}


def test_burst_never_exceeds_slots_and_all_are_answered():
    running, peak, done = 0, 0, []

    async def app(scope, receive, send):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.001)
        running -= 1
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def main():
        gate = Admission(app, ("/sub/",), slots=3)

        async def send(message):
            done.append(message["status"])

        await asyncio.gather(*(gate(_scope("/sub/x"), None, send) for _ in range(50)))

    asyncio.run(main())
    assert peak <= 3 and done == [200] * 50


def test_long_poll_bypasses_and_busy_answers_503_and_slot_returns_after_errors():
    async def main():
        hold = asyncio.Event()
        seen = []

        async def app(scope, receive, send):
            if scope["path"] == "/api/hold":
                await hold.wait()
            if scope["path"] == "/api/boom":
                raise RuntimeError("x")
            await send({"type": "http.response.start", "status": 200, "headers": []})

        async def send(message):
            if message["type"] == "http.response.start":
                seen.append(message["status"])

        gate = Admission(app, ("/api/",), slots=1, max_wait=0.05)
        for _ in range(3):
            try:
                await gate(_scope("/api/boom"), None, send)
            except RuntimeError:
                pass
        task = asyncio.create_task(gate(_scope("/api/hold"), None, send))
        await asyncio.sleep(0.01)
        await gate(_scope("/api/google-api/poll"), None, send)
        await gate(_scope("/api/system"), None, send)
        hold.set()
        await task
        assert seen == [200, 503, 200]

    asyncio.run(main())


def test_slots_scale_with_pool():
    assert default_slots(60) == 12 and default_slots(10) == 4 and default_slots(500) == 16
