"""Minimal ACME (RFC 8555) client for HTTP-01, built on ``cryptography`` and ``requests`` (no extra dependency).

One account key per directory, EC P-256 / ES256. Certificates get their own fresh EC P-256 key. Wildcards (DNS-01) are not
supported on purpose: only names whose A record points at this server can be validated.
"""
import base64
import hashlib
import http.server
import json
import socketserver
import threading
import time
from typing import Dict, List, Optional, Tuple

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID

LETSENCRYPT = "https://acme-v02.api.letsencrypt.org/directory"
LETSENCRYPT_STAGING = "https://acme-staging-v02.api.letsencrypt.org/directory"
UA = "marzban-autocert/1"


class AcmeError(Exception):
    """Message is safe to show to the admin."""


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class ChallengeServer:
    """Answers /.well-known/acme-challenge/<token> on the validation port while an order is being validated."""

    def __init__(self, port: int):
        self.tokens: Dict[str, str] = {}
        tokens = self.tokens

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_GET(self):
                prefix = "/.well-known/acme-challenge/"
                token = self.path[len(prefix):] if self.path.startswith(prefix) else None
                body = tokens.get(token or "")
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True
            request_queue_size = 64

        try:
            self.httpd = Server(("0.0.0.0", port), Handler)
        except OSError as exc:
            raise AcmeError(f"TCP port {port} is not free on this server ({exc.strerror or exc}): something else (a proxy, "
                            "Xray fallback or web server) uses it, and the CA must reach exactly this port.")
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="autocert-http01", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


class AcmeClient:
    def __init__(self, directory_url: str, account_key_path: str, email: str = ""):
        self.directory_url = directory_url
        self.key_path = account_key_path
        self.email = email
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.dir: Optional[dict] = None
        self.kid: Optional[str] = None
        self._nonce: Optional[str] = None
        self.key = self._load_or_create_key()

    # ---- keys / JWS
    def _load_or_create_key(self):
        import os
        try:
            with open(self.key_path, "rb") as f:
                return serialization.load_pem_private_key(f.read(), password=None)
        except FileNotFoundError:
            key = ec.generate_private_key(ec.SECP256R1())
            os.makedirs(os.path.dirname(self.key_path), mode=0o700, exist_ok=True)
            pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption())
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(pem)
            return key

    def jwk(self) -> dict:
        n = self.key.public_key().public_numbers()
        return {"crv": "P-256", "kty": "EC", "x": b64(n.x.to_bytes(32, "big")), "y": b64(n.y.to_bytes(32, "big"))}

    def thumbprint(self) -> str:
        return b64(hashlib.sha256(json.dumps(self.jwk(), sort_keys=True, separators=(",", ":")).encode()).digest())

    def _sign(self, protected: dict, payload: Optional[dict]) -> dict:
        p64 = b64(json.dumps(protected).encode())
        d64 = "" if payload is None else b64(json.dumps(payload).encode())
        der = self.key.sign(f"{p64}.{d64}".encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        return {"protected": p64, "payload": d64, "signature": b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))}

    # ---- transport
    def _directory(self) -> dict:
        if self.dir is None:
            try:
                r = self.s.get(self.directory_url, timeout=20)
                r.raise_for_status()
            except requests.RequestException as exc:
                raise AcmeError(f"cannot reach the certificate authority: {exc}")
            self.dir = r.json()
        return self.dir

    def _new_nonce(self) -> str:
        r = self.s.head(self._directory()["newNonce"], timeout=20)
        return r.headers["Replay-Nonce"]

    def _post(self, url: str, payload: Optional[dict], *, use_jwk: bool = False) -> requests.Response:
        for attempt in range(3):
            nonce = self._nonce or self._new_nonce()
            protected = {"alg": "ES256", "nonce": nonce, "url": url}
            protected.update({"jwk": self.jwk()} if use_jwk else {"kid": self.kid})
            try:
                r = self.s.post(url, json=self._sign(protected, payload), timeout=30,
                                headers={"Content-Type": "application/jose+json"})
            except requests.RequestException as exc:
                raise AcmeError(f"certificate authority request failed: {exc}")
            self._nonce = r.headers.get("Replay-Nonce")
            if r.status_code == 400 and "badNonce" in r.text and attempt < 2:
                self._nonce = None
                continue
            if r.status_code >= 400:
                try:
                    detail = r.json().get("detail") or r.text
                except ValueError:
                    detail = r.text
                raise AcmeError(str(detail)[:400])
            return r
        raise AcmeError("certificate authority kept rejecting the request nonce")

    def register(self) -> None:
        payload = {"termsOfServiceAgreed": True}
        if self.email:
            payload["contact"] = [f"mailto:{self.email}"]
        r = self._post(self._directory()["newAccount"], payload, use_jwk=True)
        self.kid = r.headers["Location"]

    # ---- ordering
    def _poll(self, url: str, ok: str, timeout: float = 90.0) -> dict:
        end = time.monotonic() + timeout
        while True:
            data = self._post(url, None).json()
            status = data.get("status")
            if status == ok:
                return data
            if status in ("invalid", "revoked", "deactivated", "expired"):
                err = data.get("error") or next((c.get("error") for c in data.get("challenges", []) if c.get("error")), None)
                raise AcmeError((err or {}).get("detail") or f"authorization is {status}")
            if time.monotonic() > end:
                raise AcmeError("timed out waiting for the certificate authority")
            time.sleep(2)

    def obtain(self, domains: List[str], http_port: int = 80) -> Tuple[str, str]:
        """Returns (fullchain_pem, private_key_pem)."""
        self.register()
        order_resp = self._post(self._directory()["newOrder"],
                                {"identifiers": [{"type": "dns", "value": d} for d in domains]})
        order, order_url = order_resp.json(), order_resp.headers["Location"]
        with ChallengeServer(http_port) as srv:
            pending = []
            for authz_url in order["authorizations"]:
                authz = self._post(authz_url, None).json()
                if authz.get("status") == "valid":
                    continue
                ch = next((c for c in authz["challenges"] if c["type"] == "http-01"), None)
                if ch is None:
                    raise AcmeError("the CA offered no HTTP-01 challenge for this name")
                srv.tokens[ch["token"]] = f"{ch['token']}.{self.thumbprint()}"
                self._post(ch["url"], {})
                pending.append(authz_url)
            for authz_url in pending:
                self._poll(authz_url, "valid")
        key = ec.generate_private_key(ec.SECP256R1())
        csr = (x509.CertificateSigningRequestBuilder()
               .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domains[0])]))
               .add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in domains]), critical=False)
               .sign(key, hashes.SHA256()))
        self._post(order["finalize"], {"csr": b64(csr.public_bytes(serialization.Encoding.DER))})
        done = self._poll(order_url, "valid")
        r = self._post(done["certificate"], None)
        pem = r.text
        if "BEGIN CERTIFICATE" not in pem:
            raise AcmeError("the CA returned no certificate")
        key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()).decode()
        return pem, key_pem
