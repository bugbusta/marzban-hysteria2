"""The single apply path for Hysteria 2 settings (hosts screen, legacy import, certificate provisioning).

Capability checks, self-signed certificates for the instances that need one, validation with the real binary, start of
the instances that changed, health check, rollback on failure.
"""
import os
from typing import Dict

from . import certs, hosts as hostmod, quick, store
from .schema import HostTLS, Hysteria2Settings, ObfsType
from .service import ConfigRejected, Hysteria2Error, service
from .users import cache


class ManageError(Exception):
    def __init__(self, status: int, detail):
        super().__init__(str(detail))
        self.status, self.detail = status, detail


def acme_precheck(new: Hysteria2Settings, current: Hysteria2Settings) -> None:
    """Refuse an explicit Let's Encrypt host that cannot get a certificate (domain not ours, challenge port taken).
    Hysteria would otherwise start and serve no usable certificate, which looks "running" while every client fails.
    Only for hosts set to "Let's Encrypt" whose address/port/mode changed; "Auto" hosts are handled in the background
    and keep their pinned self-signed certificate when the CA says no. Skippable with HYSTERIA2_SKIP_ACME_PREFLIGHT=1."""
    if os.environ.get("HYSTERIA2_SKIP_ACME_PREFLIGHT") == "1" or not new.enabled:
        return
    known = {(h.address, h.listen_port, h.tls_mode) for h in current.hosts}   # exact copies need no new check
    for port, grp in hostmod.groups(new).items():
        # a port that already uses a CA certificate must not fall back to a self-signed one (old links would stop working)
        # because a host was added whose address cannot get a certificate
        serving = any(h.auto_acme and h.listen_port == port and not h.is_disabled for h in current.hosts)
        explicit = [h for h in grp if h.tls_mode == HostTLS.acme or (serving and h.tls_mode == HostTLS.auto)]
        if not explicit or all((h.address, h.listen_port, h.tls_mode) in known for h in explicit):
            continue
        eff = hostmod.instance_settings(new, grp)
        eff.tls.acme.domains = hostmod.group_addresses(grp)
        rep = certs.acme_preflight(eff, public_ip=quick.detect_public_ipv4())
        if not rep["ok"]:
            raise ManageError(422, "acme_preflight: " + " ".join(rep["problems"]) + " " + rep["suggestion"])


def apply_settings(new: Hysteria2Settings) -> Dict:
    caps = service.binary_info().get("capabilities", {})
    for h in hostmod.active(new):
        if h.obfs.type == ObfsType.gecko and not caps.get("gecko"):
            raise ManageError(400, f"'{h.remark}': Gecko obfuscation is not supported by the installed hysteria binary")
    if new.enabled:
        try:
            hostmod.ensure_self_signed(new, service.binary)
        except (certs.CertError, OSError) as exc:
            raise ManageError(422, f"Could not create the self-signed certificate: {exc}")
    try:
        status = service.apply(new)
    except ConfigRejected as exc:
        raise ManageError(422, f"Configuration rejected, nothing was changed: {exc}")
    except Hysteria2Error as exc:
        raise ManageError(500, str(exc))
    cache.invalidate()
    return status
