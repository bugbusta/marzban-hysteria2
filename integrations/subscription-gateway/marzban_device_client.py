"""Drop-in client for the Marzban Device Limit verification API.

Use it from ANY external subscription service (Google Cloud Run / Cloud Functions / App Engine, a VPS app, a bot ...)
before converting or returning a subscription:

    client = MarzbanDeviceClient("https://panel.example.com:8000", gateway_key="mdl_xxxxxxxx_...")
    decision = client.verify(token=sub_token, headers=request.headers, client_ip=real_client_ip)
    if not decision.allowed:
        return Response(decision.message, status=decision.status, headers=decision.headers)   # do not convert/serve
    ... convert and serve ...

Rules it enforces for you:
  * x-hwid is validated (10-64 chars of A-Z a-z 0-9 = -) and forwarded over TLS in the request body, never in a URL;
  * an invalid / missing hwid is NOT replaced by anything (no IP fallback): Marzban applies its own
    "missing hwid" policy (allow-uncounted or deny);
  * the raw hwid is never logged (only a short hash prefix);
  * any failure to reach Marzban FAILS CLOSED (503) unless you explicitly pass fail_open=True.
Only the Python standard library is needed.
"""
import hashlib
import json
import logging
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, Mapping, Optional

log = logging.getLogger("marzban-device-client")

HWID_RE = re.compile(r"^[A-Za-z0-9=\-]{10,64}$")
# headers a client may send that identify the device; forwarded verbatim (trimmed by Marzban)
DEVICE_HEADERS = ("x-hwid", "x-device-os", "x-ver-os", "x-device-model")
# headers of a deny decision that are safe and useful to pass back to the VPN client
PASS_BACK = ("x-hwid-max-devices-reached", "x-hwid-limit", "cache-control")


def safe_hwid(value: Optional[str]) -> Optional[str]:
    value = (value or "").strip()
    return value if HWID_RE.match(value) else None


def redact(hwid: Optional[str]) -> str:
    return "none" if not hwid else "hwid:" + hashlib.sha256(hwid.encode()).hexdigest()[:8]


def _lower(headers: Mapping[str, str]) -> Dict[str, str]:
    return {str(k).lower(): str(v) for k, v in headers.items()}


def extract_device_headers(headers: Mapping[str, str]) -> Dict[str, str]:
    """Case-insensitive copy of the device headers present on the incoming client request."""
    h = _lower(headers)
    return {k: h[k] for k in DEVICE_HEADERS if h.get(k)}


@dataclass
class DeviceDecision:
    allowed: bool
    status: int = 200
    reason: str = "ok"
    message: str = ""
    headers: Dict[str, str] = field(default_factory=dict)
    limit: int = 0
    count: int = 0
    user_status: str = ""
    enabled: bool = True
    strict: bool = False


Transport = Callable[[str, str, Dict[str, str], Optional[dict], float], "tuple[int, dict]"]


def _urllib_transport(method: str, url: str, headers: Dict[str, str], body: Optional[dict], timeout: float):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={**headers, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # TLS is verified by default
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


class MarzbanDeviceClient:
    def __init__(self, base_url: str, gateway_key: str, timeout: float = 4.0, retries: int = 1,
                 fail_open: bool = False, transport: Optional[Transport] = None):
        self.base = base_url.rstrip("/")
        self.key = gateway_key
        self.timeout, self.retries, self.fail_open = timeout, retries, fail_open
        self.transport = transport or _urllib_transport

    def verify(self, *, token: Optional[str] = None, username: Optional[str] = None,
               headers: Mapping[str, str], client_ip: str = "") -> DeviceDecision:
        h = _lower(headers)
        hwid = safe_hwid(h.get("x-hwid"))
        body = {"token": token, "username": None if token else username,
                "hwid": hwid,  # None when absent/invalid: Marzban decides by its policy, nothing is invented here
                "device_os": h.get("x-device-os"), "os_version": h.get("x-ver-os"), "model": h.get("x-device-model"),
                "user_agent": h.get("user-agent"), "client_ip": client_ip or None}
        last = "unreachable"
        for attempt in range(self.retries + 1):
            try:
                status, data = self.transport("POST", f"{self.base}/api/device-limit/verify",
                                              {"x-gateway-key": self.key}, body, self.timeout)
            except Exception as exc:  # network error / timeout
                last = f"{type(exc).__name__}"
                continue
            if status == 200 and "allowed" in data:
                out = {k: v for k, v in (data.get("headers") or {}).items() if k.lower() in PASS_BACK}
                return DeviceDecision(bool(data["allowed"]), int(data.get("status", 200)), data.get("reason", ""),
                                      data.get("message", ""), out, int(data.get("limit", 0)), int(data.get("count", 0)),
                                      data.get("user_status", ""), bool(data.get("enabled", True)),
                                      bool(data.get("strict", False)))
            if status in (401, 403):
                log.error("marzban rejected the gateway key (HTTP %s) - check the key", status)
                last = f"HTTP {status}"
                break
            if status == 404:
                return DeviceDecision(False, 404, "unknown_user", "Not Found", {"cache-control": "no-store"})
            last = f"HTTP {status}"
        log.error("device verification failed (%s) for %s", last, redact(hwid))
        if self.fail_open:
            return DeviceDecision(True, 200, "fail_open", "verification unavailable, allowed by fail_open")
        return DeviceDecision(False, 503, "verification_unavailable",
                              "Device verification is temporarily unavailable", {"cache-control": "no-store", "retry-after": "30"})
