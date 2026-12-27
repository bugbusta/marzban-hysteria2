import os
from datetime import datetime

from sqlalchemy import (
    bindparam,
    or_,
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Table,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import column_property
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import relationship
from sqlalchemy.sql.expression import select, text

from app import xray
from app.db.base import Base
from app.models.node import NodeStatus
from app.models.proxy import (
    ProxyHostALPN,
    ProxyHostFingerprint,
    ProxyHostSecurity,
    ProxyTypes,
)
from app.models.user import ReminderType, UserDataLimitResetStrategy, UserStatus


class Admin(Base):
    __tablename__ = "admins"

    id = Column(Integer, primary_key=True)
    username = Column(String(34), unique=True, index=True)
    hashed_password = Column(String(128))
    users = relationship("User", back_populates="admin")
    created_at = Column(DateTime, default=datetime.utcnow)
    is_sudo = Column(Boolean, default=False)
    password_reset_at = Column(DateTime, nullable=True)
    telegram_id = Column(BigInteger, nullable=True, default=None)
    discord_webhook = Column(String(1024), nullable=True, default=None)
    users_usage = Column(BigInteger, nullable=False, default=0)
    usage_logs = relationship("AdminUsageLogs", back_populates="admin")
    # default device limit for this admin's users (NULL = inherit the global default, 0 = unlimited)
    device_limit = Column(Integer, nullable=True, default=None)


class AdminUsageLogs(Base):
    __tablename__ = "admin_usage_logs"

    id = Column(Integer, primary_key=True)
    admin_id = Column(Integer, ForeignKey("admins.id"))
    admin = relationship("Admin", back_populates="usage_logs")
    used_traffic_at_reset = Column(BigInteger, nullable=False)
    reset_at = Column(DateTime, default=datetime.utcnow)


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(34, collation='NOCASE'), unique=True, index=True)
    proxies = relationship("Proxy", back_populates="user", cascade="all, delete-orphan")
    status = Column(Enum(UserStatus), nullable=False, default=UserStatus.active, index=True)
    used_traffic = Column(BigInteger, default=0)
    node_usages = relationship("NodeUserUsage", back_populates="user", cascade="all, delete-orphan")
    notification_reminders = relationship("NotificationReminder", back_populates="user", cascade="all, delete-orphan")
    data_limit = Column(BigInteger, nullable=True)
    data_limit_reset_strategy = Column(
        Enum(UserDataLimitResetStrategy),
        nullable=False,
        default=UserDataLimitResetStrategy.no_reset,
    )
    usage_logs = relationship("UserUsageResetLogs", back_populates="user")  # maybe rename it to reset_usage_logs?
    expire = Column(Integer, nullable=True, index=True)
    admin_id = Column(Integer, ForeignKey("admins.id"), index=True)
    group_id = Column(Integer, ForeignKey("user_groups.id", ondelete="SET NULL"), nullable=True, index=True)
    group = relationship("UserGroup", back_populates="users")

    @property
    def group_name(self):
        return self.group.name if self.group is not None else None

    sub_branding = Column(JSON, nullable=True)     # per-user Happ/subscription look; None fields inherit from the group

    @property
    def group_branding(self):
        """Group branding with this user's own fields laid over it (a field set on the user wins; None = inherit)."""
        base = dict(self.group.branding or {}) if self.group is not None else {}
        own = self.sub_branding or {}
        for k, v in own.items():
            if v is not None:
                base[k] = v
        return base or None

    @property
    def group_device_limit(self):
        return self.group.device_limit if self.group is not None else None
    admin = relationship("Admin", back_populates="users")
    sub_revoked_at = Column(DateTime, nullable=True, default=None)
    sub_updated_at = Column(DateTime, nullable=True, default=None)
    sub_last_user_agent = Column(String(512), nullable=True, default=None)
    created_at = Column(DateTime, default=datetime.utcnow)
    note = Column(String(500), nullable=True, default=None)
    online_at = Column(DateTime, nullable=True, default=None, index=True)
    on_hold_expire_duration = Column(BigInteger, nullable=True, default=None)
    on_hold_timeout = Column(DateTime, nullable=True, default=None)

    # * Positive values: User will be deleted after the value of this field in days automatically.
    # * Negative values: User won't be deleted automatically at all.
    # * NULL: Uses global settings.
    auto_delete_in_days = Column(Integer, nullable=True, default=None)

    edit_at = Column(DateTime, nullable=True, default=None)
    # per-user device limit (NULL = inherit admin/global default, 0 = unlimited)
    device_limit = Column(Integer, nullable=True, default=None)
    devices = relationship("UserDevice", back_populates="user", cascade="all, delete-orphan")
    last_status_change = Column(DateTime, default=datetime.utcnow, nullable=True)

    next_plan = relationship(
        "NextPlan",
        uselist=False,
        back_populates="user",
        cascade="all, delete-orphan"
    )

    @hybrid_property
    def reseted_usage(self) -> int:
        return int(sum([log.used_traffic_at_reset for log in self.usage_logs]))

    @reseted_usage.expression
    def reseted_usage(cls):
        return (
            select(func.sum(UserUsageResetLogs.used_traffic_at_reset)).
            where(UserUsageResetLogs.user_id == cls.id).
            label('reseted_usage')
        )

    @property
    def lifetime_used_traffic(self) -> int:
        return int(
            sum([log.used_traffic_at_reset for log in self.usage_logs])
            + self.used_traffic
        )

    @property
    def last_traffic_reset_time(self):
        return self.usage_logs[-1].reset_at if self.usage_logs else self.created_at

    @property
    def excluded_inbounds(self):
        _ = {}
        for proxy in self.proxies:
            _[proxy.type] = [i.tag for i in proxy.excluded_inbounds]
        return _

    @property
    def inbounds(self):
        _ = {}
        for proxy in self.proxies:
            _[proxy.type] = []
            excluded_tags = [i.tag for i in proxy.excluded_inbounds]
            for inbound in xray.config.inbounds_by_protocol.get(proxy.type, []):
                if inbound["tag"] not in excluded_tags:
                    _[proxy.type].append(inbound["tag"])

        return _


excluded_inbounds_association = Table(
    "exclude_inbounds_association",
    Base.metadata,
    Column("proxy_id", ForeignKey("proxies.id")),
    Column("inbound_tag", ForeignKey("inbounds.tag")),
)

template_inbounds_association = Table(
    "template_inbounds_association",
    Base.metadata,
    Column("user_template_id", ForeignKey("user_templates.id")),
    Column("inbound_tag", ForeignKey("inbounds.tag")),
)


class NextPlan(Base):
    __tablename__ = 'next_plans'

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    data_limit = Column(BigInteger, nullable=False)
    expire = Column(Integer, nullable=True)
    add_remaining_traffic = Column(Boolean, nullable=False, default=False, server_default='0')
    fire_on_either = Column(Boolean, nullable=False, default=True, server_default='0')

    user = relationship("User", back_populates="next_plan")


class UserTemplate(Base):
    __tablename__ = "user_templates"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    data_limit = Column(BigInteger, default=0)
    expire_duration = Column(BigInteger, default=0)  # in seconds
    username_prefix = Column(String(20), nullable=True)
    username_suffix = Column(String(20), nullable=True)

    inbounds = relationship(
        "ProxyInbound", secondary=template_inbounds_association
    )


class UserUsageResetLogs(Base):
    __tablename__ = "user_usage_logs"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    user = relationship("User", back_populates="usage_logs")
    used_traffic_at_reset = Column(BigInteger, nullable=False)
    reset_at = Column(DateTime, default=datetime.utcnow)


class Proxy(Base):
    __tablename__ = "proxies"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    user = relationship("User", back_populates="proxies")
    type = Column(Enum(ProxyTypes), nullable=False)
    settings = Column(JSON, nullable=False)
    excluded_inbounds = relationship(
        "ProxyInbound", secondary=excluded_inbounds_association
    )


class Hysteria2Config(Base):
    """Single-row store for the Hysteria 2 server settings (data) and runtime state (state)."""
    __tablename__ = "hysteria2_settings"

    id = Column(Integer, primary_key=True)
    data = Column(JSON, nullable=False, default=dict)
    state = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class Hysteria2UserStats(Base):
    """Per-user upload/download as reported by the Hysteria 2 Traffic Stats API (tx=upload, rx=download,
    client perspective). Total usage still lives in users.used_traffic (the source of truth for limits)."""
    __tablename__ = "hysteria2_user_stats"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    upload = Column(BigInteger, nullable=False, default=0)
    download = Column(BigInteger, nullable=False, default=0)
    last_activity = Column(DateTime, nullable=True)


class UserGroup(Base):
    """A named set of users that share a device limit, protocols and subscription branding (title, announcement, support
    link, update interval, remark template). Every branding field left empty falls back to the global branding."""
    __tablename__ = "user_groups"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), unique=True, nullable=False, index=True)
    description = Column(String(255), nullable=True)
    device_limit = Column(Integer, nullable=True)           # null = inherit (admin / global default)
    protocols = Column(JSON, nullable=True)                 # ["vless", "hysteria2", ...] or null = not managed by the group
    branding = Column(JSON, nullable=True)                  # {title, announce, support_url, update_interval, remark_template}
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    users = relationship("User", back_populates="group")


class PanelSetting(Base):
    """Small key/value store for panel-wide settings that were environment-only before (e.g. subscription branding)."""
    __tablename__ = "panel_settings"

    key = Column(String(64), primary_key=True)
    value = Column(JSON, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class ProxyInbound(Base):
    __tablename__ = "inbounds"

    id = Column(Integer, primary_key=True)
    tag = Column(String(256), unique=True, nullable=False, index=True)
    hosts = relationship(
        "ProxyHost", back_populates="inbound", cascade="all, delete-orphan"
    )


class ProxyHost(Base):
    __tablename__ = "hosts"
    # __table_args__ = (
    #     UniqueConstraint('inbound_tag', 'remark'),
    # )

    id = Column(Integer, primary_key=True)
    remark = Column(String(256), unique=False, nullable=False)
    address = Column(String(256), unique=False, nullable=False)
    port = Column(Integer, nullable=True)
    path = Column(String(256), unique=False, nullable=True)
    sni = Column(String(1000), unique=False, nullable=True)
    host = Column(String(1000), unique=False, nullable=True)
    security = Column(
        Enum(ProxyHostSecurity),
        unique=False,
        nullable=False,
        default=ProxyHostSecurity.inbound_default,
    )
    alpn = Column(
        Enum(ProxyHostALPN),
        unique=False,
        nullable=False,
        default=ProxyHostSecurity.none,
        server_default=ProxyHostSecurity.none.name
    )
    fingerprint = Column(
        Enum(ProxyHostFingerprint),
        unique=False,
        nullable=False,
        default=ProxyHostSecurity.none,
        server_default=ProxyHostSecurity.none.name
    )

    inbound_tag = Column(String(256), ForeignKey("inbounds.tag"), nullable=False)
    inbound = relationship("ProxyInbound", back_populates="hosts")
    allowinsecure = Column(Boolean, nullable=True)
    is_disabled = Column(Boolean, nullable=True, default=False)
    mux_enable = Column(Boolean, nullable=False, default=False, server_default='0')
    fragment_setting = Column(String(100), nullable=True)
    noise_setting = Column(String(2000), nullable=True)
    random_user_agent = Column(Boolean, nullable=False, default=False, server_default='0')
    use_sni_as_host = Column(Boolean, nullable=False, default=False, server_default="0")


class System(Base):
    __tablename__ = "system"

    id = Column(Integer, primary_key=True)
    uplink = Column(BigInteger, default=0)
    downlink = Column(BigInteger, default=0)


class JWT(Base):
    __tablename__ = "jwt"

    id = Column(Integer, primary_key=True)
    secret_key = Column(
        String(64), nullable=False, default=lambda: os.urandom(32).hex()
    )


class TLS(Base):
    __tablename__ = "tls"

    id = Column(Integer, primary_key=True)
    key = Column(String(4096), nullable=False)
    certificate = Column(String(2048), nullable=False)


class Node(Base):
    __tablename__ = "nodes"

    id = Column(Integer, primary_key=True)
    name = Column(String(256, collation='NOCASE'), unique=True)
    address = Column(String(256), unique=False, nullable=False)
    port = Column(Integer, unique=False, nullable=False)
    api_port = Column(Integer, unique=False, nullable=False)
    xray_version = Column(String(32), nullable=True)
    status = Column(Enum(NodeStatus), nullable=False, default=NodeStatus.connecting)
    last_status_change = Column(DateTime, default=datetime.utcnow)
    message = Column(String(1024), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    uplink = Column(BigInteger, default=0)
    downlink = Column(BigInteger, default=0)
    user_usages = relationship("NodeUserUsage", back_populates="node", cascade="all, delete-orphan")
    usages = relationship("NodeUsage", back_populates="node", cascade="all, delete-orphan")
    usage_coefficient = Column(Float, nullable=False, server_default=text("1.0"), default=1)


class NodeUserUsage(Base):
    __tablename__ = "node_user_usages"
    __table_args__ = (
        UniqueConstraint('created_at', 'user_id', 'node_id'),
    )

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, unique=False, nullable=False)  # one hour per record
    user_id = Column(Integer, ForeignKey("users.id"))
    user = relationship("User", back_populates="node_usages")
    node_id = Column(Integer, ForeignKey("nodes.id"))
    node = relationship("Node", back_populates="user_usages")
    used_traffic = Column(BigInteger, default=0)


class NodeUsage(Base):
    __tablename__ = "node_usages"
    __table_args__ = (
        UniqueConstraint('created_at', 'node_id'),
    )

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, unique=False, nullable=False)  # one hour per record
    node_id = Column(Integer, ForeignKey("nodes.id"))
    node = relationship("Node", back_populates="usages")
    uplink = Column(BigInteger, default=0)
    downlink = Column(BigInteger, default=0)


class NotificationReminder(Base):
    __tablename__ = "notification_reminders"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"))
    user = relationship("User", back_populates="notification_reminders")
    type = Column(Enum(ReminderType), nullable=False)
    threshold = Column(Integer, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)



class UserDevice(Base):
    """A client device seen through the subscription endpoint. Only a salted HMAC of the client-sent hardware id is
    stored (never the raw value), scoped per user so the same device under two accounts is not linkable."""
    __tablename__ = "user_devices"
    __table_args__ = (UniqueConstraint("user_id", "device_hash", name="uq_user_devices_user_hash"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    user = relationship("User", back_populates="devices")
    device_hash = Column(String(64), nullable=False)
    name = Column(String(128), nullable=True)
    device_type = Column(String(16), nullable=True)      # mobile | desktop | unknown
    platform = Column(String(64), nullable=True)         # x-device-os
    os_version = Column(String(64), nullable=True)       # x-ver-os
    model = Column(String(128), nullable=True)           # x-device-model
    client = Column(String(255), nullable=True)          # user-agent (trimmed)
    first_seen = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_seen = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    last_ip = Column(String(45), nullable=True)
    blocked = Column(Boolean, nullable=False, default=False)
    source = Column(String(16), nullable=False, default="subscription")  # subscription | admin


class DeviceEvent(Base):
    """History: registered / removed / blocked / unblocked / limit_exceeded / limit_changed / reset / rejected."""
    __tablename__ = "device_events"

    id = Column(Integer, primary_key=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    user_id = Column(Integer, nullable=True, index=True)   # no FK: history outlives a deleted user
    username = Column(String(34), nullable=True)
    device_id = Column(Integer, nullable=True)
    type = Column(String(24), nullable=False, index=True)
    actor = Column(String(34), nullable=True)               # admin username, "system", or "client"
    ip = Column(String(45), nullable=True)
    detail = Column(String(255), nullable=True)


class DeviceLimitConfig(Base):
    """Single-row store: global Device Limit settings (data) and the HMAC key used to hash device ids (secret)."""
    __tablename__ = "device_limit_settings"

    id = Column(Integer, primary_key=True)
    data = Column(JSON, nullable=False, default=dict)
    secret = Column(String(128), nullable=True)
    gateway_keys = Column(JSON, nullable=True)  # [{id, name, hash, created_at, last_used}] for external subscription services
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


# live "registered devices" per user, computed in SQL so lists/API responses never need a second query
def _ip_cutoff():
    from app.device_limit.service import ip_cutoff   # late import: the service imports the models
    return ip_cutoff()


User.device_count = column_property(
    select(func.count(UserDevice.id))
    .where(UserDevice.user_id == User.id, UserDevice.blocked.is_(False),
           or_(func.coalesce(UserDevice.device_type, "") != "ip",
               UserDevice.last_seen >= bindparam("ip_cutoff", callable_=_ip_cutoff, type_=DateTime)))  # evaluated per query
    .correlate_except(UserDevice)
    .scalar_subquery()
)


# --------------------------------------------------------------------------- Google API (Drive sync bot) + access policy
class GoogleApiSetting(Base):
    """Single-row store of the "Google API" section: Drive sync bot settings, Telegram bot token and the Telegram ids that
    may use it. ``revision`` grows on every change so the bot notices edits with one cheap request."""
    __tablename__ = "google_api_settings"

    id = Column(Integer, primary_key=True)
    data = Column(JSON, nullable=False, default=dict)
    revision = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String(64), nullable=True)


class GoogleApiMirror(Base):
    """Server-side copy of what the bot keeps in its local data.db (kind 'drive_link' / 'custom_link'), so the bot's
    database can be rebuilt from the panel after a disk loss. ``key`` is the Marzban user id (drive_link) or scope+hash."""
    __tablename__ = "google_api_mirror"
    __table_args__ = (UniqueConstraint("kind", "key", name="uq_google_api_mirror_kind_key"),)

    id = Column(Integer, primary_key=True)
    kind = Column(String(24), nullable=False, index=True)
    key = Column(String(128), nullable=False)
    user_id = Column(Integer, nullable=True, index=True)
    data = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class UserAccessPolicy(Base):
    """Per-user active-time budget (timer) and allowed hours/days (schedule). NULL columns inherit the group's policy.
    ``user_created_at`` guards against id reuse: a row whose user was deleted (and the id handed to a new user) is dropped."""
    __tablename__ = "user_access_policy"

    user_id = Column(Integer, primary_key=True)
    user_created_at = Column(DateTime, nullable=True)
    timer_limit_seconds = Column(Integer, nullable=True)        # NULL = inherit, 0 = no limit
    timer_reset = Column(String(8), nullable=True)              # none | daily | weekly | monthly (NULL = inherit)
    timer_used_seconds = Column(Integer, nullable=False, default=0)
    timer_seen_at = Column(DateTime, nullable=True)             # last users.online_at that was already credited
    timer_period = Column(String(16), nullable=True)            # id of the reset period the used time belongs to
    schedule = Column(JSON, nullable=True)                      # {"enabled":bool,"tz":"Asia/Ashgabat","rules":[{"days":[0-6],"start":"08:00","end":"22:00"}]}
    auto_disabled_reason = Column(String(16), nullable=True)    # timer | schedule: set only when the ENGINE disabled the user
    auto_disabled_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class GroupAccessPolicy(Base):
    """Default timer / schedule for every member of a group (a user's own policy wins)."""
    __tablename__ = "group_access_policy"

    group_id = Column(Integer, primary_key=True)
    timer_limit_seconds = Column(Integer, nullable=True)
    timer_reset = Column(String(8), nullable=True)
    schedule = Column(JSON, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AccessEvent(Base):
    """Audit trail of what the access engine did (timer exhausted, outside hours, re-enabled, ...); the bot relays these."""
    __tablename__ = "access_events"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, nullable=True, index=True)
    username = Column(String(34), nullable=True)
    type = Column(String(24), nullable=False)
    detail = Column(String(255), nullable=True)
    actor = Column(String(34), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
