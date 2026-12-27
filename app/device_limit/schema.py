import ipaddress
from typing import List, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class DeviceLimitSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    # First run = OBSERVATION: counting is on, the default limit is 0 (unlimited), so nothing is ever refused until you
    # set a limit. The panel shows how many devices each subscription has been seen on.
    enabled: bool = True
    default_limit: int = Field(0, ge=0, le=1000)  # 0 = unlimited
    allow_unlimited: bool = True
    max_limit: int = Field(50, ge=1, le=1000)   # hard cap for any per-user / per-admin / default value
    identification_mode: Literal["hwid_header"] = "hwid_header"
    # what counts as "a device" at subscription delivery:
    #   hwid         the x-hwid header (default; the only identity that survives IP changes)
    #   ip           the client's IP address (weak: NAT shares one IP, mobile networks change it)
    #   hwid_then_ip the x-hwid when the client sends one, otherwise its IP
    count_by: Literal["hwid", "ip", "hwid_then_ip"] = "hwid"
    ip_window_hours: int = Field(24, ge=1, le=720)   # an IP only counts towards the limit while it was seen this recently
    # proxies whose X-Forwarded-For is believed (everything else is taken from the TCP peer, so a client cannot fake its IP)
    trusted_proxies: List[str] = Field(default_factory=lambda: ["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128"],
                                       max_length=50)
    # clients that send no hardware id (or an invalid one): "allow" = not counted, "deny" = 404 like Remnawave
    missing_hwid_policy: Literal["allow", "deny"] = "allow"
    registration_policy: Literal["auto", "admin_only"] = "auto"   # auto-register on first subscription fetch
    removal_policy: Literal["manual", "inactive_days"] = "manual"
    inactive_days: int = Field(60, ge=1, le=3650)                 # used when removal_policy == inactive_days
    history_retention_days: int = Field(90, ge=1, le=3650)
    user_management_enabled: bool = False       # users may list/remove their own devices via their subscription token
    admin_management_enabled: bool = True       # non-sudo admins may manage devices of their own users
    active_window_hours: int = Field(24, ge=1, le=720)            # "recently active" threshold shown in the panel
    rate_new_per_ip_per_min: int = Field(20, ge=1, le=1000)
    rate_new_per_user_per_hour: int = Field(10, ge=1, le=1000)
    # strict = missing_hwid_policy "deny": clients that send no device id get nothing, and the HTML subscription page
    # and /info stop listing the configs (otherwise anyone could omit x-hwid and stay uncounted)

    @model_validator(mode="after")
    def _proxies(self):
        clean = []
        for c in self.trusted_proxies:
            try:
                clean.append(str(ipaddress.ip_network(str(c).strip(), strict=False)))
            except ValueError:
                raise ValueError(f"trusted_proxies: '{c}' is not an IP address or CIDR")
        self.trusted_proxies = clean
        return self

    @model_validator(mode="after")
    def _consistent(self):
        if self.default_limit == 0 and not self.allow_unlimited:
            raise ValueError("default_limit 0 (unlimited) needs allow_unlimited")
        if self.default_limit > self.max_limit:
            raise ValueError("default_limit cannot exceed max_limit")
        return self
