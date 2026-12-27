# Subscription gateway + Marzban Device Limit

Flow: **VPN client → your subscription service (Google APIs based) → `POST /api/device-limit/verify` on Marzban → converted subscription**.

`gateway.py` is a working reference (FastAPI) and `marzban_device_client.py` is the part to copy into your existing
service. Both are tested end to end in `tests/test_device_limit.py` (`test_chain_*`) and over real TCP.

## 0. Check where your service runs (important)
The device id arrives as an HTTP **header** (`x-hwid`). Your service must be able to read request headers.

| Hosting | Can read `x-hwid`? |
|---|---|
| Cloud Run, Cloud Functions, App Engine, any VPS/container app | **Yes** |
| Google Apps Script web app (`doGet`) | **No, as far as I know**: Apps Script does not expose request headers to `doGet/doPost`. Device limit cannot be enforced there; move the endpoint to Cloud Run/Functions (still "Google APIs") or put a small proxy in front |
| Static files on Google Drive / a CDN | **No** (nothing runs per request) |

## 1. Create a gateway key (not an admin password)
Panel → menu → Device Limit → Gateway keys → *Create*, or:
`POST /api/device-limit/gateway-keys {"name":"google-sub"}` → `{"key":"mdl_xxxxxxxx_..."}` (shown once, only its SHA-256 is stored).
The key can call **only** `/api/device-limit/verify`; it is not an admin credential. Revoke it with `DELETE /api/device-limit/gateway-keys/{id}`.

## 2. Add three steps to the existing service
```python
from marzban_device_client import MarzbanDeviceClient
mc = MarzbanDeviceClient("https://panel.example.com:8000", GATEWAY_KEY)      # fail-closed by default

def handle(request, token):
    d = mc.verify(token=token, headers=request.headers, client_ip=real_client_ip)   # 1) BEFORE anything else
    if not d.allowed:
        return respond(d.status, d.message, d.headers)        # 2) nothing is fetched, converted or cached
    ... existing: fetch from Marzban, convert, return ...      # 3) forward the device headers upstream too
```
* `real_client_ip`: behind Cloud Run / a load balancer take the first `X-Forwarded-For` hop; Marzban sees only your service otherwise.
* Forward `x-hwid`, `x-device-os`, `x-ver-os`, `x-device-model` and `user-agent` when you fetch from Marzban's `/sub/{token}`
  (the reference gateway does) so nothing is lost; Marzban then recognises the same device.
* If you fetch configs through the admin API instead of `/sub/…`, the verify call is the **only** check, so it must happen first.
* Keep your conversion cache if you like (`CACHE_TTL`), but **never skip verify on a cache hit**: the reference gateway
  verifies on every request and only the converted *body* is cached (device removal, block and limit changes therefore
  take effect on the very next request; tested).
* Do not cache verify decisions. If you must, ≤ 30 s and key them by (user, device).
* Do not log the raw `x-hwid`; `redact()` gives a short hash prefix.

## 3. Missing / invalid HWID
`x-hwid` must be 10–64 characters of `A-Z a-z 0-9 = -`. An invalid or missing value is passed on as "no hwid" (never repaired, never replaced by the IP).
Marzban then applies **Missing device id policy**:
* `allow` – the client is **not counted** (works with every client, but the limit can be sidestepped by leaving the header out);
* `deny` (strict) – such requests get 404, the HTML subscription page and `/sub/{token}/info` stop listing the configs. This is the only mode in which the limit is a real gate.

## 4. Failure behaviour
Marzban unreachable, timeout, wrong key → **503, nothing served** (`fail_open=True` is an explicit opt-in).

## 5. Client support for `x-hwid`
Source: Remnawave's HWID documentation (https://docs.rw/features/hwid-device-limit/), which lists the apps that send `x-hwid`. I have **not** tested these apps myself.

| Sends `x-hwid` (per that list) | Notes |
|---|---|
| Happ, v2RayTun, Incy, RenoarX, DeskBox, Koala Clash, FlClashX, Prizrak-Box, Passwall-OpenWRT | enabled by default |
| Throne, Shadowrocket, Clash Mi, Karing | HWID is **disabled by default** in the app; the user must switch it on |
| Not on that list (assume **no** `x-hwid`): v2rayNG, v2rayN, NekoBox, Hiddify, sing-box apps (SFA/SFI/SFM), Clash Verge/Meta, Stash, Outline | with `allow` they work but are not counted; with `deny` they stop working |

Find out for sure on your own panel: Device Limit → History shows `rejected: no valid x-hwid header` for clients that send nothing,
and the device list shows the app (user-agent) of every registered device.

## 6. What this does NOT do
* No connection-level enforcement. VMess/VLESS/Trojan/Shadowsocks and Hysteria 2 carry no device id on the proxy connection
  (Hysteria 2's auth hook only gets the password and the client address), so an already-delivered config keeps working on any device
  until the subscription is revoked or the account is disabled. Blocking/removing a device stops it from **refreshing** its subscription.
* A removed (not blocked) device may register again if a slot is free. Use **Block** to keep it out.
* `x-hwid` is client-supplied and cannot be authenticated; someone can invent ids, but at most *limit* distinct ids per user
  obtain the subscription (strict mode), and new registrations are rate-limited.

## Real client IP (needed for IP-based counting) and Cloud Run

* Marzban counts by IP only if the gateway passes the real client address (`client_ip`). Set `TRUST_PROXY=1` behind your own
  load balancer. The address is taken from the right of `X-Forwarded-For` (`PROXY_HOPS`, default 1), so a client cannot fake it.
* Deploy on Google Cloud Run: `gcloud run deploy sub-gateway --source . --set-env-vars MARZBAN_URL=...,GATEWAY_KEY=...`
  (the included `Dockerfile` is enough; keep the key in Secret Manager for production).
* **Google Apps Script cannot be used for IP or HWID checks**: `doGet` receives no request headers and no client IP. Put Cloud Run /
  Cloud Functions in front, or count by user only.
