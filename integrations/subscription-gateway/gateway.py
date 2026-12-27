"""Reference subscription gateway: VPN client -> this service -> Marzban Device Limit API -> converted subscription.

It is the pattern to copy into the existing Google-APIs based service. Environment:
    MARZBAN_URL           https://panel.example.com:8000            (required)
    GATEWAY_KEY           key created in Marzban: Settings -> Device Limit -> Gateway keys   (required)
    TRUST_PROXY=1         take the client IP from X-Forwarded-For (set only behind your own load balancer, e.g. Cloud Run)
    PROXY_HOPS=1          how many trusted proxies sit in front; the client is the Nth address FROM THE RIGHT, so a client
                          cannot invent its own address by sending an X-Forwarded-For header
    FAIL_OPEN=0           1 = serve when Marzban is unreachable (NOT recommended: the limit stops being enforced)
    CACHE_TTL=60          seconds a CONVERTED body may be reused. Device verification is never cached.
Run:  uvicorn gateway:app --host 0.0.0.0 --port 8080
"""
import os
import threading
import time
from typing import Callable, Dict, Optional, Tuple

import requests
from fastapi import FastAPI, Request, Response

from marzban_device_client import MarzbanDeviceClient, extract_device_headers

# headers of the upstream (Marzban) subscription that clients rely on; kept through conversion
KEEP_HEADERS = ("subscription-userinfo", "profile-title", "profile-update-interval", "profile-web-page-url",
                "support-url", "content-disposition")


def identity_convert(body: bytes, media_type: str, user_agent: str) -> Tuple[bytes, str]:
    """Replace with the existing conversion (e.g. to the Google-APIs format). Must be a pure function of its input."""
    return body, media_type


def requests_upstream(method: str, url: str, headers: Dict[str, str], timeout: float):
    r = requests.request(method, url, headers=headers, timeout=timeout)
    return r.status_code, dict(r.headers), r.content


def create_app(marzban_url: str, client: MarzbanDeviceClient, convert: Callable = identity_convert,
               upstream: Callable = requests_upstream, trust_proxy: bool = False, cache_ttl: int = 60, proxy_hops: int = 1) -> FastAPI:
    app = FastAPI(title="subscription-gateway", docs_url=None, redoc_url=None)
    cache: Dict[tuple, tuple] = {}
    lock = threading.Lock()

    def real_ip(request: Request) -> str:
        if trust_proxy:
            fwd = request.headers.get("x-forwarded-for", "")
            parts = [p.strip() for p in fwd.split(",") if p.strip()]
            if parts:
                return parts[max(0, len(parts) - max(1, proxy_hops))]
        return request.client.host if request.client else ""

    def serve(request: Request, token: str, client_type: Optional[str]):
        ip = real_ip(request)
        # 1) device check FIRST, for every request, nothing about it is cached
        decision = client.verify(token=token, headers=request.headers, client_ip=ip)
        if not decision.allowed:
            return Response(decision.message, status_code=decision.status, media_type="text/plain",
                            headers={**decision.headers, "cache-control": "no-store"})

        ua = request.headers.get("user-agent", "")
        key = (token, client_type or "", ua)
        now = time.monotonic()
        with lock:
            hit = cache.get(key)
        if hit and now - hit[0] < cache_ttl:
            body, media, extra = hit[1], hit[2], hit[3]
        else:
            # 2) fetch from Marzban, forwarding the device headers so nothing is lost on the way
            fwd = {**extract_device_headers(request.headers), "user-agent": ua, "x-forwarded-for": ip}
            gk = getattr(client, "key", "")
            if gk:   # tells Marzban this request was already verified here, so it is not counted a second time
                fwd["x-gateway-key"] = gk
            path = f"/sub/{token}/" + (client_type or "")
            status, uh, raw = upstream("GET", marzban_url.rstrip("/") + path.rstrip("/"), fwd, 10)
            if status != 200:  # e.g. a race: Marzban refused after we were allowed
                return Response(raw, status_code=status, media_type="text/plain", headers={"cache-control": "no-store"})
            uh = {k.lower(): v for k, v in uh.items()}
            body, media = convert(raw, uh.get("content-type", "text/plain"), ua)
            extra = {k: uh[k] for k in KEEP_HEADERS if k in uh}
            with lock:
                if len(cache) > 2000:
                    cache.clear()
                cache[key] = (now, body, media, extra)
        return Response(body, media_type=media, headers={**extra, "cache-control": "no-store, private"})

    @app.get("/sub/{token}")
    def sub(request: Request, token: str):
        return serve(request, token, None)

    @app.get("/sub/{token}/{client_type}")
    def sub_typed(request: Request, token: str, client_type: str):
        if client_type not in ("sing-box", "clash-meta", "clash", "outline", "v2ray", "v2ray-json"):
            return Response("Not Found", status_code=404)
        return serve(request, token, client_type)

    @app.get("/healthz")
    def health():
        return {"ok": True}

    return app


def from_env() -> FastAPI:
    url = os.environ["MARZBAN_URL"]
    client = MarzbanDeviceClient(url, os.environ["GATEWAY_KEY"], fail_open=os.environ.get("FAIL_OPEN") == "1")
    return create_app(url, client, trust_proxy=os.environ.get("TRUST_PROXY") == "1",
                      cache_ttl=int(os.environ.get("CACHE_TTL", "60")), proxy_hops=int(os.environ.get("PROXY_HOPS", "1")))


app = from_env() if os.environ.get("MARZBAN_URL") and os.environ.get("GATEWAY_KEY") else None
