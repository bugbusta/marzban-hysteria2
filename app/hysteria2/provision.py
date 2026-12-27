"""Automatic certificate for a host, in the order an operator would do it by hand:

1. is there already a usable certificate for this host?            (skip the rest)
2. does the port forward / firewall let UDP in?                     (once per address+port, then remembered)
3. can a CA validate the address at all? (DNS, TCP 80/443 free)
4. request the certificate and wait until it is really issued.      (checked, never assumed)

It runs in the background after the hosts are saved; the host card shows the result. The pinned self-signed certificate
that the instance started with stays in place whenever any step fails, so clients keep working.
"""
import logging
import threading
import time
from datetime import datetime
from typing import Dict, List, Optional

from . import certs, hosts as hostmod, nat, quick, store
from .manage import ManageError, apply_settings
from .schema import HostTLS, Hysteria2Host, Hysteria2Settings, TLSMode, is_ipv4
from .service import service

log = logging.getLogger("uvicorn.error")

ISSUE_WAIT_SECONDS = 75
_run_lock = threading.Lock()          # one provisioning run at a time (they restart processes)
_queued: set = set()
_queued_lock = threading.Lock()


def _now() -> str:
    return datetime.utcnow().isoformat(timespec="seconds") + "Z"


class _Report:
    """Collects the checks of one run and mirrors them into the state shown on every host card of the group."""

    def __init__(self, hosts: List[Hysteria2Host]):
        self.ids = [h.id for h in hosts]
        self.checks: List[Dict] = []

    def push(self, phase: str, message: str, ok: Optional[bool] = None, name: Optional[str] = None, **extra):
        if name:
            self.checks.append({"name": name, "ok": ok, "detail": message})
        for hid in self.ids:
            hostmod.set_host_state(hid, phase=phase, message=message, checks=list(self.checks), at=_now(), **extra)


def queue(port: int, force: bool = False) -> None:
    """Start provisioning for the instance on ``port`` in the background (no-op when one is already waiting)."""
    with _queued_lock:
        if port in _queued:
            return
        _queued.add(port)
    threading.Thread(target=_run, args=(port, force), name=f"hy2-cert-{port}", daemon=True).start()


def needs_provisioning(old: Hysteria2Settings, new: Hysteria2Settings) -> List[int]:
    """Ports whose hosts are new or changed in a way that needs a (new) certificate decision."""
    known = {(h.address, h.listen_port, h.tls_mode) for h in old.hosts}   # an exact copy of a host needs nothing new
    # links that people already have carry the pin of this port's self-signed certificate; replacing it with a CA
    # certificate only because one more host was added would cut all of them off ("Check" on the host still does it)
    pinned = {h.listen_port for h in old.hosts if h.tls_mode == HostTLS.auto and not h.auto_acme and h.pin_sha256
              and not h.is_disabled}
    out = []
    for port, grp in hostmod.groups(new).items():
        if port in pinned and any((h.address, h.listen_port, h.tls_mode) in known for h in grp) \
                and not any(h.tls_mode == HostTLS.acme for h in grp):
            continue
        if any(h.tls_mode in (HostTLS.auto, HostTLS.acme) and (h.address, h.listen_port, h.tls_mode) not in known
               for h in grp):
            out.append(port)
    return out


def _run(port: int, force: bool) -> None:
    try:
        with _run_lock:
            with _queued_lock:
                _queued.discard(port)
            provision_group(port, force)
    except Exception as exc:  # never let a background thread die silently
        log.exception("hysteria2: certificate provisioning for UDP %s crashed: %s", port, exc)
        try:
            grp = hostmod.groups(store.load_settings()).get(port, [])
            for h in grp:
                hostmod.set_host_state(h.id, phase="failed", message=f"unexpected error: {exc}", at=_now())
        except Exception:
            pass
    finally:
        with _queued_lock:
            _queued.discard(port)


def _acme_ready(eff: Hysteria2Settings, port: int) -> Dict:
    return certs.tls_health(eff, hostmod.acme_dir(port))


def provision_group(port: int, force: bool = False) -> Dict:
    s = store.load_settings()
    grp = hostmod.groups(s).get(port)
    if not grp:
        return {"phase": "skipped"}
    rep = _Report(grp)
    first = grp[0]

    if first.tls_mode == HostTLS.self_signed:
        rep.push("done", "Pinned self-signed certificate (no request needed).")
        return {"phase": "done"}
    if first.tls_mode == HostTLS.manual:
        rep.push("done", "Custom certificate files in use.")
        return {"phase": "done"}

    rep.push("checking", "Looking for an existing certificate…")
    eff_now = hostmod.instance_settings(s, grp)
    if hostmod.effective_mode(first) == TLSMode.acme and not force:
        health = _acme_ready(eff_now, port)
        if health.get("ready"):
            rep.push("done", "A publicly trusted certificate is already issued.", True, "certificate")
            return {"phase": "done"}
        rep.checks.append({"name": "certificate", "ok": False, "detail": health.get("problem") or "not issued yet"})
    else:
        rep.checks.append({"name": "certificate", "ok": False,
                           "detail": "pinned self-signed only so far" if first.tls_mode == HostTLS.auto else "none"})

    # --- is the instance up? (the probe and the CA both need it / the port)
    if not service.instances.get(port) or not service.instances[port].is_running():
        rep.push("failed", f"Hysteria 2 is not running on UDP {port}; fix that first, then check again.", False, "listening")
        return {"phase": "failed"}

    # --- UDP port forwarding, once per address + port
    public_ok = True
    for h in grp:
        if not is_ipv4(h.address):
            continue
        try:
            ip = str(nat.check_address(h.address, h.client_port))
        except nat.NatError as exc:
            public_ok = False
            rep.push("failed", str(exc), False, "address")
            return {"phase": "failed"}
        if nat.already_checked(ip, h.client_port):
            rep.checks.append({"name": "forward", "ok": True, "detail": f"{ip}:{h.client_port} was verified before"})
            continue
        rep.push("probing", f"Checking that UDP {ip}:{h.client_port} reaches this server…")
        report = nat.probe(ip, h.client_port, hostmod.instance_settings(s, grp, h), service.binary)
        if report["verdict"] == "reachable":
            nat.remember(ip, h.client_port, "reachable", True)
            rep.checks.append({"name": "forward", "ok": True, "detail": f"{ip}:{h.client_port} answered"})
        elif report["verdict"] == "not_listening":
            rep.push("failed", "Hysteria 2 is not listening yet.", False, "forward")
            return {"phase": "failed"}
        else:
            # not proof of a broken forward: many routers cannot loop packets to their own public address
            rep.checks.append({"name": "forward", "ok": None,
                               "detail": f"{ip}:{h.client_port} could not be confirmed from inside (hairpin NAT?)"})

    # --- can a CA reach this address?
    probe_eff = hostmod.instance_settings(s, grp)
    probe_eff.tls.mode = TLSMode.acme
    probe_eff.tls.acme.domains = hostmod.group_addresses(grp)
    chosen = None
    problems: List[str] = []
    for challenge in (("http", "tls") if probe_eff.tls.acme.challenge.value != "dns" else ("dns",)):
        probe_eff.tls.acme.challenge = type(probe_eff.tls.acme.challenge)(challenge)
        pre = certs.acme_preflight(probe_eff, public_ip=quick.detect_public_ipv4())
        if pre["ok"]:
            chosen = challenge
            break
        problems = pre["problems"]
    if chosen is None:
        why = " ".join(problems) or "preflight failed"
        rep.push("failed", f"No public certificate: {why} The pinned self-signed certificate stays in place.",
                 False, "ca_reachable")
        return {"phase": "failed"}
    rep.checks.append({"name": "ca_reachable", "ok": True, "detail": f"challenge {chosen} possible"})

    # --- request it
    rep.push("issuing", "Requesting the certificate…")
    with service._lock:                      # load -> change -> apply must not interleave with a save from the dashboard
        cur = store.load_settings()
        if port not in hostmod.groups(cur):
            return {"phase": "skipped"}
        data = cur.model_dump(mode="json")
        data["tls"]["acme"]["challenge"] = chosen
        for h in data["hosts"]:
            if h["tls_mode"] == "auto" and (h.get("server_port") or h.get("port") or 8443) == port and not h["is_disabled"]:
                h["auto_acme"] = True
        new = Hysteria2Settings.model_validate(data)
        try:
            apply_settings(new)
        except ManageError as exc:
            rep.push("failed", f"The CA did not issue a certificate: {exc.detail} The previous certificate is back in use.",
                     False, "issue")
            return {"phase": "failed"}
    # the lock is released while waiting: status polling and other saves must not block for a minute
    eff = hostmod.instance_settings(new, hostmod.groups(new)[port])
    deadline = time.monotonic() + ISSUE_WAIT_SECONDS
    health: Dict = {}
    while time.monotonic() < deadline:
        health = _acme_ready(eff, port)
        if health.get("ready"):
            break
        time.sleep(3)
    if not health.get("ready"):
        if first.tls_mode == HostTLS.auto:                       # go back to what worked
            with service._lock:
                cur = store.load_settings()
                data = cur.model_dump(mode="json")
                for h in data["hosts"]:
                    if (h.get("server_port") or h.get("port") or 8443) == port:
                        h["auto_acme"] = False
                try:
                    apply_settings(Hysteria2Settings.model_validate(data))
                except ManageError as exc:
                    log.error("hysteria2: could not return to the self-signed certificate: %s", exc.detail)
        rep.push("failed", f"Not issued: {health.get('problem') or 'timeout'}. Let's Encrypt must reach TCP "
                           f"{'80' if chosen == 'http' else '443'} on this address (router forward) and the CA "
                           "must support the address type. The pinned self-signed certificate stays in place.",
                 False, "issue")
        return {"phase": "failed"}
    rep.push("done", "Certificate issued and verified. Links no longer carry a pin: clients that use the subscription "
                     "update by themselves.", True, "issue")
    return {"phase": "done"}
