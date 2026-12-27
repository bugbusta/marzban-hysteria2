"""Loopback-only HTTP auth backend for Hysteria 2 (``auth.type: http``).

Hysteria POSTs {"addr": "...", "auth": "<client secret>", "tx": <rate>} and expects
{"ok": bool, "id": "<client id>"}. The URL path carries a random token (stored 0600 on the
data volume), the socket is bound to 127.0.0.1, and nothing here is reachable from outside.
"""
import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

from config import HYSTERIA2_AUTH_PORT

from . import store
from .users import cache

log = logging.getLogger("uvicorn.error")


class _Handler(BaseHTTPRequestHandler):
    server_version = "marzban-hy2-auth"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # silence default stderr access log
        pass

    def _reply(self, code: int, body: dict):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        token = self.server.token  # type: ignore[attr-defined]
        expected = f"/auth/{token}"
        if not hmac.compare_digest(self.path.encode(), expected.encode()):
            return self._reply(404, {"ok": False})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 4096:
                return self._reply(400, {"ok": False})
            payload = json.loads(self.rfile.read(length) or b"{}")
            secret = str(payload.get("auth", ""))
        except (ValueError, TypeError):
            return self._reply(400, {"ok": False})

        account = cache.by_secret(secret) if secret else None
        if account is None or not account.allowed():
            if account is not None:
                log.info("hysteria2: rejected %s (status=%s)", account.username, account.status.value)
            return self._reply(200, {"ok": False})
        self._reply(200, {"ok": True, "id": account.identity})

    def do_GET(self):
        self._reply(405, {"ok": False})


class AuthServer:
    def __init__(self):
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, port: int = HYSTERIA2_AUTH_PORT):
        if self.running:
            return
        ThreadingHTTPServer.request_queue_size = 256   # default backlog is 5: a reconnect storm would stall logins
        httpd = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
        httpd.daemon_threads = True
        httpd.token = store.secrets_store()["auth_token"]  # type: ignore[attr-defined]
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="hy2-auth", daemon=True)
        self._thread.start()
        log.info("hysteria2: auth backend listening on 127.0.0.1:%d", port)

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
        self._httpd = None
        self._thread = None

    @staticmethod
    def url(port: int = HYSTERIA2_AUTH_PORT) -> str:
        return f"http://127.0.0.1:{port}/auth/{store.secrets_store()['auth_token']}"


auth_server = AuthServer()
