"""Strict, validated description of everything the panel can configure for Hysteria 2.

Hysteria 2 silently ignores unknown config keys, so *this* schema is the first line of
defence against typos: every model forbids extra fields and every option below maps to a key
of the official server config (https://v2.hysteria.network/docs/advanced/Full-Server-Config/).
Rendering to the YAML consumed by the hysteria binary lives in ``render.py``.
"""
import ipaddress
import re
import secrets
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)([A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)(\.[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)*$"
)
# Integers only: hysteria v2.13.0 rejects decimals ("1.5 gbps" -> unsupported unit). The binary also
# enforces a minimum of 65536 B/s; that is checked by the binary-backed trial run (service.validate).
BANDWIDTH_RE = re.compile(r"^\d+\s?(bps|kbps|mbps|gbps|tbps|b|k|kb|m|mb|g|gb|t|tb)$", re.IGNORECASE)
DURATION_RE = re.compile(r"^\d+(\.\d+)?(ns|us|ms|s|m|h)$")
SIZE_RE = re.compile(r"^\d+$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value.strip("[]"))
        return True
    except ValueError:
        return False


def is_ipv4(value: str) -> bool:
    try:
        return ipaddress.ip_address(value.strip("[]")).version == 4
    except ValueError:
        return False


def validate_host(value: str, *, allow_ip: bool = True, field: str = "host") -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"{field} cannot be empty")
    if is_ip(value):
        if not allow_ip:
            raise ValueError(f"{field} must be a DNS name, not an IP address")
        if not is_ipv4(value):
            raise ValueError(f"{field}: IPv6 addresses are not supported (IPv6 is disabled by design)")
        return value.strip("[]")
    if not HOSTNAME_RE.match(value):
        raise ValueError(f"{field} is not a valid hostname or IP address")
    return value.lower()


def validate_duration(value: Optional[str], field: str) -> Optional[str]:
    if value in (None, ""):
        return None
    if not DURATION_RE.match(value):
        raise ValueError(f"{field} must be a duration such as 30s, 4m or 1h")
    return value


class TLSMode(str, Enum):
    acme = "acme"                # Hysteria's built-in ACME client obtains/renews the certificate
    manual = "manual"            # operator supplied cert + key files
    self_signed = "self_signed"  # generated with `hysteria cert`; clients must pin the fingerprint


class IPMode(str, Enum):
    # IPv6 is intentionally not offered: the server listens on IPv4 only and links never carry IPv6.
    ipv4 = "ipv4"


class SniGuard(str, Enum):
    disable = "disable"
    dns_san = "dns-san"
    strict = "strict"


class ACMEChallenge(str, Enum):
    http = "http"
    tls = "tls"
    dns = "dns"


class ACMECA(str, Enum):
    letsencrypt = "letsencrypt"
    zerossl = "zerossl"


class ObfsType(str, Enum):
    none = "none"
    salamander = "salamander"
    gecko = "gecko"  # present in hysteria >= 2.13 (probed at runtime, see service.capabilities())


class MasqueradeType(str, Enum):
    none = "none"
    file = "file"
    proxy = "proxy"
    string = "string"


class ResolverType(str, Enum):
    system = "system"  # key omitted: hysteria uses the OS resolver
    udp = "udp"
    tcp = "tcp"
    tls = "tls"
    https = "https"


class AuthMode(str, Enum):
    # "http": every connection is validated by Marzban at connect time (default, recommended).
    http = "http"
    # "userpass": static user list rendered from the DB; every change needs a config reload.
    userpass = "userpass"


class NetworkSettings(Strict):
    ip_mode: IPMode = IPMode.ipv4
    # Server bind address (what the OS socket binds to). Empty = all interfaces.
    # Deliberately separate from public_hostname / tls_sni.
    bind_address: str = ""
    udp_port: int = Field(8443, ge=1, le=65535)
    # Optional port advertised to clients (NAT / port-hopping front); defaults to udp_port.
    client_port: Optional[int] = Field(None, ge=1, le=65535)
    # Client-facing identity.
    public_ip: str = ""
    public_domain: str = ""
    public_hostname: str = ""  # explicit override of the host put in share links

    @field_validator("ip_mode", mode="before")
    @classmethod
    def _only_v4(cls, v):
        return IPMode.ipv4  # values stored by older builds ("dual"/"ipv6") are coerced to IPv4

    @field_validator("bind_address")
    @classmethod
    def _bind(cls, v):
        v = v.strip()
        if v and not is_ipv4(v):
            raise ValueError("bind_address must be an IPv4 address (leave empty to listen on all interfaces; IPv6 is disabled)")
        return v

    @field_validator("public_ip")
    @classmethod
    def _pip(cls, v):
        v = v.strip()
        if v and not is_ipv4(v):
            raise ValueError("public_ip must be an IPv4 address (IPv6 is disabled)")
        return v

    @field_validator("public_domain", "public_hostname")
    @classmethod
    def _host(cls, v):
        v = v.strip()
        return validate_host(v, field="hostname") if v else ""

    def client_host(self) -> str:
        """Host written into hysteria2:// links (never the bind address)."""
        return self.public_hostname or self.public_domain or self.public_ip

    def client_facing_port(self) -> int:
        return self.client_port or self.udp_port


class ACMESettings(Strict):
    domains: List[str] = []
    email: str = ""
    ca: ACMECA = ACMECA.letsencrypt
    challenge: ACMEChallenge = ACMEChallenge.http
    http_alt_port: Optional[int] = Field(None, ge=1, le=65535)
    tls_alt_port: Optional[int] = Field(None, ge=1, le=65535)
    dns_provider: str = ""
    dns_config: Dict[str, str] = {}
    listen_host: str = ""

    @field_validator("domains")
    @classmethod
    def _domains(cls, v):
        out = []
        for d in v:
            d = d.strip()
            if not d:
                continue
            # IP addresses are accepted here only so IP certificates can be *attempted*;
            # whether the CA really issues them is verified after issuance (see certs.py).
            out.append(validate_host(d, field="ACME domain"))
        if len(set(out)) != len(out):
            raise ValueError("duplicate ACME domains")
        return out

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        v = v.strip()
        if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
            raise ValueError("invalid ACME e-mail address")
        return v

    @model_validator(mode="after")
    def _dns(self):
        if self.challenge == ACMEChallenge.dns and not (self.dns_provider and self.dns_config):
            raise ValueError("DNS-01 challenge needs dns_provider and dns_config")
        if self.challenge == ACMEChallenge.dns and any(is_ip(d) for d in self.domains):
            raise ValueError("DNS-01 cannot be used for IP address certificates")
        return self


class TLSSettings(Strict):
    mode: TLSMode = TLSMode.acme
    # TLS SNI presented by clients (``sni=`` in share links). Not the bind address,
    # not necessarily the public hostname.
    sni: str = ""
    # Name the certificate is issued for / expected to contain.
    cert_hostname: str = ""
    sni_guard: SniGuard = SniGuard.dns_san
    cert_path: str = ""
    key_path: str = ""
    acme: ACMESettings = ACMESettings()
    # Self-signed only: SHA-256 pin put into share links (filled in by the service).
    pin_sha256: str = ""
    # Explicit "insecure=1" in links without a pin (the operator's own choice; never set implicitly).
    allow_insecure: bool = False

    @field_validator("sni", "cert_hostname")
    @classmethod
    def _names(cls, v):
        v = v.strip()
        return validate_host(v, field="name") if v else ""

    @model_validator(mode="after")
    def _paths(self):
        if self.mode == TLSMode.manual and not (self.cert_path and self.key_path):
            raise ValueError("manual TLS mode needs cert_path and key_path")
        return self


class ObfsSettings(Strict):
    type: ObfsType = ObfsType.none
    password: str = ""

    @model_validator(mode="after")
    def _pw(self):
        if self.type != ObfsType.none:
            if len(self.password) < 4:
                raise ValueError("obfuscation password must be at least 4 characters")
            if not re.fullmatch(r"[A-Za-z0-9_\-.~]+", self.password):
                raise ValueError("obfuscation password may only contain letters, digits and _-.~")
        return self


class MasqueradeSettings(Strict):
    type: MasqueradeType = MasqueradeType.none
    file_dir: str = ""
    proxy_url: str = ""
    proxy_rewrite_host: bool = False
    proxy_insecure: bool = False
    string_content: str = ""
    string_headers: Dict[str, str] = {}
    string_status_code: int = Field(200, ge=100, le=599)
    listen_http: str = ""
    listen_https: str = ""
    force_https: bool = False

    @model_validator(mode="after")
    def _req(self):
        if self.type == MasqueradeType.file and not self.file_dir:
            raise ValueError("file masquerade needs file_dir")
        if self.type == MasqueradeType.proxy:
            if not re.match(r"^https?://[^\s]+$", self.proxy_url):
                raise ValueError("proxy masquerade needs an http(s) proxy_url")
        if self.type == MasqueradeType.string and not self.string_content:
            raise ValueError("string masquerade needs string_content")
        return self


class QUICSettings(Strict):
    max_idle_timeout: Optional[str] = None
    max_incoming_streams: Optional[int] = Field(None, ge=1, le=100000)
    disable_path_mtu_discovery: bool = False
    init_stream_receive_window: Optional[int] = Field(None, ge=16384)
    max_stream_receive_window: Optional[int] = Field(None, ge=16384)
    init_conn_receive_window: Optional[int] = Field(None, ge=16384)
    max_conn_receive_window: Optional[int] = Field(None, ge=16384)

    @field_validator("max_idle_timeout")
    @classmethod
    def _d(cls, v):
        return validate_duration(v, "max_idle_timeout")


class BandwidthSettings(Strict):
    up: str = ""
    down: str = ""
    # Kept only so older saved settings still load; it is never written to the server config (see render.py).
    ignore_client_bandwidth: bool = False

    @field_validator("up", "down")
    @classmethod
    def _bw(cls, v):
        v = v.strip()
        if v and not BANDWIDTH_RE.match(v):
            raise ValueError("bandwidth must be a whole number with a unit, e.g. '100 mbps' or '1 gbps'")
        return v

    @model_validator(mode="after")
    def _ign(self):
        if self.ignore_client_bandwidth and (self.up or self.down):
            raise ValueError("ignore_client_bandwidth cannot be combined with up/down limits")
        return self


class UDPSettings(Strict):
    disable_udp: bool = False
    udp_idle_timeout: Optional[str] = None
    speed_test: bool = False

    @field_validator("udp_idle_timeout")
    @classmethod
    def _d(cls, v):
        return validate_duration(v, "udp_idle_timeout")


class ResolverSettings(Strict):
    type: ResolverType = ResolverType.system
    addr: str = ""
    timeout: Optional[str] = None
    sni: str = ""
    insecure: bool = False

    @field_validator("timeout")
    @classmethod
    def _d(cls, v):
        return validate_duration(v, "resolver timeout")

    @model_validator(mode="after")
    def _req(self):
        if self.type != ResolverType.system and not self.addr:
            raise ValueError("resolver needs addr")
        if self.insecure and self.type not in (ResolverType.tls, ResolverType.https):
            raise ValueError("resolver insecure only applies to tls/https resolvers")
        return self


class SniffSettings(Strict):
    enable: bool = False
    timeout: Optional[str] = None
    rewrite_domain: bool = False
    tcp_ports: str = ""
    udp_ports: str = ""

    @field_validator("timeout")
    @classmethod
    def _d(cls, v):
        return validate_duration(v, "sniff timeout")

    @field_validator("tcp_ports", "udp_ports")
    @classmethod
    def _ports(cls, v):
        v = v.strip()
        if v and not re.fullmatch(r"(all|\d{1,5}(-\d{1,5})?)(,\d{1,5}(-\d{1,5})?)*", v):
            raise ValueError("ports must be 'all' or a list like 80,443,8000-9000")
        return v


class LogSettings(Strict):
    level: str = Field("info", pattern=r"^(debug|info|warn|error)$")


class HostTLS(str, Enum):
    """How a host's certificate is obtained."""
    auto = "auto"                # pinned self-signed right away, a publicly trusted certificate is requested afterwards
    self_signed = "self_signed"  # pinned self-signed only
    acme = "acme"                # Let's Encrypt / ZeroSSL only
    manual = "manual"            # operator supplied files


class Hysteria2Host(Strict):
    """One client-facing Hysteria 2 entry, edited next to the Marzban hosts.

    Hosts that share the same server UDP port are served by one hysteria process, so they must agree on everything the
    server decides (obfuscation, masquerade, bandwidth, certificate). Anything else (address, port shown to clients,
    SNI, remark) is per host.
    """
    id: str = Field(default_factory=lambda: secrets.token_hex(4), pattern=r"^[A-Za-z0-9_-]{1,32}$")
    remark: str = "{USERNAME} [Hysteria2]"
    address: str = ""                                   # IPv4 or domain that clients connect to
    port: Optional[int] = Field(None, ge=1, le=65535)   # port written into links (router's outside port)
    server_port: Optional[int] = Field(None, ge=1, le=65535)  # UDP port hysteria listens on (default: port)
    sni: str = ""
    allow_insecure: bool = False
    is_disabled: bool = False
    tls_mode: HostTLS = HostTLS.auto
    acme_email: str = ""
    auto_acme: bool = False                             # managed: the automatic request succeeded for this host
    cert_path: str = ""                                 # managed for self-signed, supplied for manual
    key_path: str = ""
    pin_sha256: str = ""                                # managed
    obfs: ObfsSettings = ObfsSettings()
    masquerade: MasqueradeSettings = MasqueradeSettings()
    bandwidth: BandwidthSettings = BandwidthSettings()

    @field_validator("remark")
    @classmethod
    def _remark(cls, v):
        v = v.strip()
        if not v:
            raise ValueError("remark cannot be empty")
        return v[:256]

    @field_validator("address")
    @classmethod
    def _addr(cls, v):
        v = v.strip()
        return validate_host(v, field="address") if v else ""

    @field_validator("sni")
    @classmethod
    def _sni(cls, v):
        v = v.strip()
        return validate_host(v, field="SNI") if v else ""

    @field_validator("acme_email")
    @classmethod
    def _mail(cls, v):
        v = v.strip()
        if v and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v):
            raise ValueError("invalid e-mail address")
        return v

    @model_validator(mode="after")
    def _need(self):
        if not self.is_disabled and not self.address:
            raise ValueError("address is required")
        if self.tls_mode == HostTLS.manual and not (self.cert_path and self.key_path):
            raise ValueError("custom certificate needs a certificate and a key file path")
        return self

    @property
    def listen_port(self) -> int:
        return self.server_port or self.port or 8443

    @property
    def client_port(self) -> int:
        return self.port or self.listen_port

    def server_profile(self) -> dict:
        """Everything the server process decides: hosts on the same UDP port must have an identical profile."""
        prof = {
            "tls": self.tls_mode.value,
            "obfs": self.obfs.model_dump(mode="json"),
            "masquerade": self.masquerade.model_dump(mode="json"),
            "bandwidth": self.bandwidth.model_dump(mode="json"),
        }
        if self.tls_mode == HostTLS.auto:
            prof["auto_acme"] = self.auto_acme
        if self.tls_mode == HostTLS.manual:
            prof["cert"], prof["key"] = self.cert_path, self.key_path
        return prof


class Hysteria2Settings(Strict):
    """Everything persisted in the ``hysteria2_settings`` table.

    ``hosts`` is the source of truth for what is served and what clients receive. ``network``/``tls``/``obfs``/
    ``masquerade`` are the older single-server fields: they are only read once, to turn an existing installation into a
    first host (see ``_migrate_legacy``), and by the installer / legacy import that still describe one server.
    """

    enabled: bool = False
    auth_mode: AuthMode = AuthMode.http
    network: NetworkSettings = NetworkSettings()
    tls: TLSSettings = TLSSettings()
    obfs: ObfsSettings = ObfsSettings()
    masquerade: MasqueradeSettings = MasqueradeSettings()
    quic: QUICSettings = QUICSettings()
    bandwidth: BandwidthSettings = BandwidthSettings()
    udp: UDPSettings = UDPSettings()
    resolver: ResolverSettings = ResolverSettings()
    sniff: SniffSettings = SniffSettings()
    log: LogSettings = LogSettings()
    # Optional operator note shown in the dashboard; never sent to hysteria.
    remark_template: str = "{USERNAME} [Hysteria2]"
    hosts: List[Hysteria2Host] = []
    # True once the host list was saved from the Hosts screen: an empty list then means "no hosts", not "migrate".
    hosts_managed: bool = False

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy(cls, data):
        """Older installations have one server described by network/tls/obfs/masquerade: show it as the first host."""
        if not isinstance(data, dict) or data.get("hosts") or data.get("hosts_managed"):
            return data
        net, tls = data.get("network") or {}, data.get("tls") or {}
        if not isinstance(net, dict) or not isinstance(tls, dict):
            return data
        address = (net.get("public_hostname") or net.get("public_domain") or net.get("public_ip") or "").strip()
        if not address:
            return data
        udp_port = net.get("udp_port") or 8443
        client_port = net.get("client_port")
        mode = {"acme": "acme", "manual": "manual", "self_signed": "self_signed"}.get(tls.get("mode") or "acme", "auto")
        sni = (tls.get("sni") or tls.get("cert_hostname") or "").strip()
        host = {
            "id": "main", "address": address, "port": client_port or udp_port,
            "server_port": udp_port if client_port and client_port != udp_port else None,
            "sni": "" if sni == address else sni, "tls_mode": mode,
            "remark": data.get("remark_template") or "{USERNAME} [Hysteria2]",
            "acme_email": ((tls.get("acme") or {}).get("email") or "") if isinstance(tls.get("acme"), dict) else "",
            "cert_path": tls.get("cert_path") or "" if mode in ("manual", "self_signed") else "",
            "key_path": tls.get("key_path") or "" if mode in ("manual", "self_signed") else "",
            "pin_sha256": tls.get("pin_sha256") or "" if mode == "self_signed" else "",
            "obfs": data.get("obfs") or {}, "masquerade": data.get("masquerade") or {},
            "bandwidth": data.get("bandwidth") or {},
        }
        out = dict(data)
        out["hosts"] = [host]
        return out

    @model_validator(mode="after")
    def _hosts_consistent(self):
        ids = [h.id for h in self.hosts]
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate host ids")
        seen: Dict[int, Hysteria2Host] = {}
        for h in self.hosts:
            if h.is_disabled or not h.address:
                continue
            first = seen.setdefault(h.listen_port, h)
            if first is not h and first.server_profile() != h.server_profile():
                raise ValueError(
                    f"'{first.remark}' and '{h.remark}' both use server UDP port {h.listen_port} but differ in obfuscation, "
                    "masquerade, bandwidth or certificate settings. Hosts on one port share one server: make these "
                    "settings equal or give one of them another server port.")
        return self

    @staticmethod
    def new_obfs_password() -> str:
        return secrets.token_urlsafe(16)
