"""Certificate inspection, verification and manual management for Hysteria 2.

Principles (from the task): never claim a certificate (especially an IP one) is valid/issued
without verifying it; never silently disable verification; distinguish publicly trusted
certificates from self-signed ones. "Publicly trusted" here means: the chain validates to a root in
the host's system trust store *and* the name/IP is covered by a SAN, checked with
``cryptography``'s X.509 verifier.
"""
import hashlib
import ipaddress
import os
import socket
import ssl
import stat
import subprocess
from datetime import datetime, timezone
from typing import Dict, List, Optional

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

from . import store
from .schema import ACMEChallenge, Hysteria2Settings, TLSMode, is_ip

MAX_PEM_BYTES = 256 * 1024
EXPIRY_WARN_DAYS = 14

IP_CERT_NOTES = [
    "A publicly trusted certificate for an IP address needs a CA that issues IP SANs; support is "
    "limited and such certificates are typically short-lived. Verify the result below — this panel "
    "only reports a certificate as publicly trusted after validating its chain.",
    "Hysteria's built-in ACME can only attempt an IP certificate if the selected CA and ACME "
    "implementation accept IP identifiers (HTTP-01 / TLS-ALPN-01 only; DNS-01 is not possible for IPs).",
    "Self-signed or privately issued IP certificates work only if clients pin the certificate "
    "(pinSHA256 in the hysteria2:// link) or trust your CA; most mobile/desktop clients otherwise reject them.",
    "Clients must connect with the IP address as the host and send no mismatching SNI.",
]


class CertError(Exception):
    pass


def _system_roots() -> List[x509.Certificate]:
    paths = ssl.get_default_verify_paths()
    candidates = [paths.cafile, paths.openssl_cafile, "/etc/ssl/certs/ca-certificates.crt",
                  "/etc/pki/tls/certs/ca-bundle.crt"]
    for c in candidates:
        if c and os.path.isfile(c):
            with open(c, "rb") as f:
                try:
                    return x509.load_pem_x509_certificates(f.read())
                except ValueError:
                    continue
    return []


def _fingerprint(cert: x509.Certificate) -> str:
    from cryptography.hazmat.primitives import hashes
    return cert.fingerprint(hashes.SHA256()).hex()


def _name(n: x509.Name) -> str:
    return n.rfc4514_string() or "(empty)"


def _sans(cert: x509.Certificate) -> Dict[str, List[str]]:
    try:
        ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return {"dns": [], "ip": []}
    return {"dns": ext.get_values_for_type(x509.DNSName),
            "ip": [str(i) for i in ext.get_values_for_type(x509.IPAddress)]}


def _read(path: str) -> bytes:
    if os.path.getsize(path) > MAX_PEM_BYTES:
        raise CertError(f"{path} is unexpectedly large")
    with open(path, "rb") as f:
        return f.read()


def _public_key_der(key_or_cert_pub) -> bytes:
    return key_or_cert_pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def _load_key(pem: bytes):
    try:
        return serialization.load_pem_private_key(pem, password=None)
    except TypeError:
        raise CertError("private key is encrypted; hysteria needs an unencrypted key")
    except ValueError as exc:
        raise CertError(f"cannot parse private key: {exc}")


def file_permission_report(path: str, secret: bool) -> Dict:
    rep = {"path": path, "exists": os.path.isfile(path), "readable": False, "mode": None, "issues": []}
    if not rep["exists"]:
        rep["issues"].append("file does not exist")
        return rep
    rep["readable"] = os.access(path, os.R_OK)
    if not rep["readable"]:
        rep["issues"].append("not readable by the Marzban process")
    mode = stat.S_IMODE(os.stat(path).st_mode)
    rep["mode"] = oct(mode)
    if secret and mode & (stat.S_IRWXG | stat.S_IRWXO):
        rep["issues"].append("private key is accessible by group/others — run chmod 600")
    return rep


def inspect_pair(cert_path: str, key_path: Optional[str], expect_name: Optional[str] = None) -> Dict:
    """Full diagnostic of a certificate file (+ optional key file)."""
    report: Dict = {"cert_path": cert_path, "key_path": key_path, "ok": False, "errors": [], "warnings": []}
    try:
        data = _read(cert_path)
        chain = x509.load_pem_x509_certificates(data)
    except (OSError, ValueError, CertError) as exc:
        report["errors"].append(f"cannot read certificate: {exc}")
        report["permissions"] = {"cert": file_permission_report(cert_path, False)}
        return report
    if not chain:
        report["errors"].append("no certificate found in file")
        return report

    leaf = chain[0]
    now = datetime.now(timezone.utc)
    not_after = leaf.not_valid_after_utc
    sans = _sans(leaf)
    report.update({
        "subject": _name(leaf.subject), "issuer": _name(leaf.issuer),
        "serial": format(leaf.serial_number, "x"),
        "not_before": leaf.not_valid_before_utc.isoformat(), "not_after": not_after.isoformat(),
        "days_left": (not_after - now).days, "san_dns": sans["dns"], "san_ip": sans["ip"],
        "fingerprint_sha256": _fingerprint(leaf), "chain_length": len(chain),
        "self_signed": leaf.issuer == leaf.subject,
    })
    if now < leaf.not_valid_before_utc:
        report["errors"].append("certificate is not yet valid")
    if now > not_after:
        report["errors"].append("certificate has expired")
    elif report["days_left"] < EXPIRY_WARN_DAYS:
        report["warnings"].append(f"certificate expires in {report['days_left']} day(s)")

    # --- private key match
    perms = {"cert": file_permission_report(cert_path, False)}
    if key_path:
        perms["key"] = file_permission_report(key_path, True)
        try:
            key = _load_key(_read(key_path))
            report["key_matches"] = _public_key_der(key.public_key()) == _public_key_der(leaf.public_key())
            if not report["key_matches"]:
                report["errors"].append("private key does not match the certificate")
        except (OSError, CertError) as exc:
            report["key_matches"] = False
            report["errors"].append(str(exc))
        for issue in perms["key"]["issues"]:
            report["warnings"].append(f"key file: {issue}")
    report["permissions"] = perms

    # --- trust: chain to a system root + name/IP coverage
    trust = {"publicly_trusted": False, "detail": ""}
    subject_name = expect_name or (sans["ip"][0] if sans["ip"] else (sans["dns"][0] if sans["dns"] else None))
    if report["self_signed"]:
        trust["detail"] = "self-signed: clients must pin the fingerprint or explicitly trust it"
    elif subject_name is None:
        trust["detail"] = "certificate has no SAN entries to verify against"
    else:
        try:
            roots = _system_roots()
            if not roots:
                trust["detail"] = "no system trust store found to verify against"
            else:
                subject = (x509.IPAddress(ipaddress.ip_address(subject_name)) if is_ip(subject_name)
                           else x509.DNSName(subject_name))
                verifier = PolicyBuilder().store(Store(roots)).build_server_verifier(subject)
                verifier.verify(leaf, chain[1:])
                trust = {"publicly_trusted": True,
                         "detail": f"chain validates to a system root and covers {subject_name}"}
        except VerificationError as exc:
            trust["detail"] = f"chain/name validation failed: {exc}"
        except Exception as exc:
            trust["detail"] = f"could not validate chain: {exc}"
    report["trust"] = trust
    report["is_ip_certificate"] = bool(sans["ip"]) and not sans["dns"]
    if expect_name:
        covered = (expect_name in sans["ip"]) if is_ip(expect_name) else any(
            _dns_match(p, expect_name) for p in sans["dns"])
        report["covers_expected_name"] = covered
        if not covered:
            report["errors"].append(f"certificate SANs do not include {expect_name}")
    if report["is_ip_certificate"]:
        report["ip_certificate_notes"] = IP_CERT_NOTES

    report["ok"] = not report["errors"]
    return report


def _dns_match(pattern: str, name: str) -> bool:
    pattern, name = pattern.lower(), name.lower()
    if pattern.startswith("*."):
        return "." in name and name.split(".", 1)[1] == pattern[2:]
    return pattern == name


def find_acme_certificate(acme_dir: str, domain: str) -> Optional[str]:
    """Locate the certificate Hysteria's ACME client stored for a domain/IP."""
    base = os.path.join(acme_dir, "certificates")
    if not os.path.isdir(base):
        return None
    best, best_mtime = None, 0.0
    for root, _dirs, files in os.walk(base):
        for f in files:
            if f.endswith(".crt") and os.path.basename(root) == domain:
                p = os.path.join(root, f)
                m = os.path.getmtime(p)
                if m > best_mtime:
                    best, best_mtime = p, m
    return best


_PIN_CACHE: Dict = {}


def link_pin(settings: Hysteria2Settings) -> Optional[str]:
    """SHA-256 fingerprint clients must pin because they cannot verify the certificate through a CA chain.

    Self-signed certificates always need it; a *manual* certificate only when it is not publicly trusted (otherwise a
    link without pin/insecure would simply fail the TLS handshake on the client)."""
    t = settings.tls
    if t.mode == TLSMode.acme or not t.cert_path:
        return None
    try:
        st = os.stat(t.cert_path)
    except OSError:
        return t.pin_sha256 or None
    key = (t.cert_path, st.st_mtime_ns, st.st_size, t.mode.value, t.cert_hostname or t.sni or "")
    if key in _PIN_CACHE:
        return _PIN_CACHE[key]
    rep = inspect_pair(t.cert_path, None, expect_name=(t.cert_hostname or t.sni or None))
    fp = rep.get("fingerprint_sha256")
    if t.mode == TLSMode.self_signed:
        result = fp or t.pin_sha256 or None
    else:
        result = fp if (fp and not rep.get("trust", {}).get("publicly_trusted", False)) else None
    if len(_PIN_CACHE) > 64:
        _PIN_CACHE.clear()
    _PIN_CACHE[key] = result
    return result


def tls_health(settings: Hysteria2Settings, acme_dir: str) -> Dict:
    """Can clients actually complete the TLS handshake? (the server process can be 'up' without a usable certificate)"""
    rep = certificate_report(settings, acme_dir)
    certs_ = rep.get("certificates") or []
    problem: Optional[str] = None
    if not certs_:
        problem = "no certificate is configured"
    for c in certs_:
        if settings.tls.mode == TLSMode.acme:
            if not c.get("issued"):
                problem = (f"the ACME certificate for {c.get('domain')} has not been issued — clients cannot connect "
                           f"until it is. " + str(c.get("error") or "; ".join(c.get("errors") or [])))
                ev = (rep.get("renewal") or {}).get("last_event") or {}
                if ev.get("line"):
                    problem += f" Last ACME log line: {str(ev['line'])[:200]}"
                break
        elif not c.get("ok"):
            errs = c.get("errors") or ["certificate problem"]
            if settings.tls.mode == TLSMode.self_signed:
                # clients verify the pinned fingerprint, not the name: a name mismatch cannot break the handshake
                errs = [e for e in errs if "SANs do not include" not in e]
            if errs:
                problem = "; ".join(errs)
                break
    return {"mode": settings.tls.mode.value, "ready": problem is None, "problem": problem,
            "warnings": [w for c in certs_ for w in (c.get("warnings") or [])][:5]}


ACME_SUGGESTION = ("Use Quick setup (self-signed certificate + pinned fingerprint; no domain needed), or a certificate "
                   "file found in your Marzban data, or DNS-01 validation.")


def acme_preflight(settings: Hysteria2Settings, *, public_ip: Optional[str] = None) -> Dict:
    """Will Hysteria's built-in ACME client be able to obtain a certificate? Checks what usually goes wrong:
    the domain does not point at this server (e.g. a borrowed name like google.com) or the challenge port is taken
    (HAProxy/Xray/nginx on 80/443)."""
    a = settings.tls.acme
    problems: List[str] = []
    notes: List[str] = []
    domains = []
    expected = public_ip or (settings.network.public_ip or None)
    for d in a.domains:
        item: Dict = {"domain": d}
        if is_ip(d):
            item["status"] = "ip"
            notes.append(f"{d}: IP-address certificates depend on CA support; the result is verified after issuance.")
        elif a.challenge == ACMEChallenge.dns:
            item["status"] = "dns-challenge"
        else:
            try:
                ips = sorted({r[4][0] for r in socket.getaddrinfo(d, None, socket.AF_INET)})
            except socket.gaierror:
                item.update(status="nxdomain", ips=[])
                problems.append(f"{d} does not resolve to any IPv4 address, so the CA cannot validate it.")
            else:
                item["ips"] = ips
                if expected and expected not in ips:
                    item["status"] = "wrong_ip"
                    problems.append(f"{d} points to {', '.join(ips)}, not to this server ({expected}). "
                                    "ACME can only issue certificates for names you control.")
                else:
                    item["status"] = "ok" if expected else "resolves"
        domains.append(item)
    ports = []
    if a.challenge in (ACMEChallenge.http, ACMEChallenge.tls):
        port = (a.http_alt_port or 80) if a.challenge == ACMEChallenge.http else (a.tls_alt_port or 443)
        info: Dict = {"port": port, "protocol": "tcp", "challenge": a.challenge.value}
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("0.0.0.0", port))
            info["free"] = True
        except PermissionError:
            info["free"] = None
            notes.append(f"TCP port {port}: cannot test without root privileges.")
        except OSError as exc:
            info.update(free=False, error=str(exc))
            problems.append(f"TCP port {port} is already in use on this host, so the {a.challenge.value} challenge cannot "
                            "be answered (another service such as HAProxy, Xray or a web server holds it).")
        ports.append(info)
    return {"ok": not problems, "domains": domains, "ports": ports, "problems": problems, "notes": notes,
            "suggestion": ACME_SUGGESTION, "expected_ip": expected}


def certificate_report(settings: Hysteria2Settings, acme_dir: str) -> Dict:
    t = settings.tls
    state = store.load_state()
    rep: Dict = {"mode": t.mode.value, "renewal": {
        "managed_by": "hysteria ACME (automatic renewal before expiry)" if t.mode == TLSMode.acme
        else "manual — renew the files yourself and restart/reload Hysteria 2",
        "last_event": state.get("last_acme_event"),
    }}
    expect = t.cert_hostname or t.sni or settings.network.client_host() or None
    if t.mode == TLSMode.acme:
        results = []
        for d in t.acme.domains:
            path = find_acme_certificate(acme_dir, d)
            if path is None:
                results.append({"domain": d, "issued": False,
                                "error": "no certificate found yet — issuance has not succeeded"
                                         + (" (IP identifiers depend on CA support)" if is_ip(d) else "")})
            else:
                r = inspect_pair(path, None, expect_name=d)
                r["domain"], r["issued"] = d, r["ok"] and r.get("trust", {}).get("publicly_trusted", False)
                results.append(r)
        rep["certificates"] = results
    else:
        rep["certificates"] = [inspect_pair(t.cert_path, t.key_path, expect_name=expect)] if t.cert_path else []
        if t.mode == TLSMode.self_signed and rep["certificates"]:
            rep["pin_sha256"] = rep["certificates"][0].get("fingerprint_sha256")
    return rep


# ---- manual material ---------------------------------------------------------------------
def _certs_dir() -> str:
    d = os.path.join(store.data_dir(), "certs")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def save_uploaded(cert_pem: str, key_pem: str, name: str = "server") -> Dict[str, str]:
    """Validate uploaded PEM (parseable, key matches, not expired) before writing anything."""
    if not name.replace("-", "").replace("_", "").isalnum():
        raise CertError("name may contain only letters, digits, - and _")
    if len(cert_pem) > MAX_PEM_BYTES or len(key_pem) > MAX_PEM_BYTES:
        raise CertError("uploaded material is too large")
    try:
        chain = x509.load_pem_x509_certificates(cert_pem.encode())
    except ValueError as exc:
        raise CertError(f"cannot parse certificate PEM: {exc}")
    if not chain:
        raise CertError("no certificate found in upload")
    key = _load_key(key_pem.encode())
    if _public_key_der(key.public_key()) != _public_key_der(chain[0].public_key()):
        raise CertError("private key does not match the certificate")
    if datetime.now(timezone.utc) > chain[0].not_valid_after_utc:
        raise CertError("certificate has already expired")
    base, n = name, 1                     # never replace a pair that a host may be using
    while os.path.exists(os.path.join(_certs_dir(), f"{name}.crt")) or os.path.exists(os.path.join(_certs_dir(), f"{name}.key")):
        n += 1
        name = f"{base}-{n}"
    cert_path = os.path.join(_certs_dir(), f"{name}.crt")
    key_path = os.path.join(_certs_dir(), f"{name}.key")
    store.atomic_write(cert_path, cert_pem if cert_pem.endswith("\n") else cert_pem + "\n", 0o644)
    store.atomic_write(key_path, key_pem if key_pem.endswith("\n") else key_pem + "\n", 0o600)
    return {"cert_path": cert_path, "key_path": key_path}


def generate_self_signed(binary: str, hosts: List[str], days: int = 365, name: str = "selfsigned") -> Dict[str, str]:
    """Use hysteria's own `cert` command so the pin matches what clients compute."""
    if not hosts:
        raise CertError("at least one host/IP is required")
    cert_path = os.path.join(_certs_dir(), f"{name}.crt")
    key_path = os.path.join(_certs_dir(), f"{name}.key")
    proc = subprocess.run(
        [binary, "cert", "--host", ",".join(hosts), "--cert", cert_path, "--key", key_path,
         "--valid-for", f"{days * 24}h", "--overwrite"],
        capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise CertError(f"hysteria cert failed: {(proc.stderr or proc.stdout).strip()[-300:]}")
    os.chmod(key_path, 0o600)
    chain = x509.load_pem_x509_certificates(_read(cert_path))
    return {"cert_path": cert_path, "key_path": key_path, "pin_sha256": _fingerprint(chain[0])}
