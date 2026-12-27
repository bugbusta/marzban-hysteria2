import asyncio
import os
import sys

import httpx
import pytest
from telegram.error import BadRequest, NetworkError
from telegram.request import HTTPXRequest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tg_net  # noqa: E402


def _failing(monkeypatch, cause, ok_after):
    calls = []

    async def fake(self, *args, **kwargs):
        calls.append(1)
        if len(calls) <= ok_after:
            raise NetworkError("x") from cause
        return 200, b"{}"

    async def no_sleep(_):
        pass

    monkeypatch.setattr(HTTPXRequest, "do_request", fake)
    monkeypatch.setattr(tg_net.asyncio, "sleep", no_sleep)
    return calls


def test_connect_error_is_retried(monkeypatch):
    calls = _failing(monkeypatch, httpx.ConnectError(""), 2)
    assert asyncio.run(tg_net.RetryingRequest().do_request("u", "POST"))[0] == 200 and len(calls) == 3


def test_possibly_sent_request_is_not_repeated(monkeypatch):
    calls = _failing(monkeypatch, httpx.ReadError(""), 1)
    with pytest.raises(NetworkError):
        asyncio.run(tg_net.RetryingRequest().do_request("u", "POST"))
    assert len(calls) == 1


def test_error_handler_is_quiet_for_harmless_cases(caplog):
    class Ctx:
        error = BadRequest("Message is not modified: same")

    asyncio.run(tg_net.on_error(None, Ctx()))
    assert not caplog.records
