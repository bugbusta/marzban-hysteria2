from pydantic import BaseModel


class SystemStats(BaseModel):
    version: str
    mem_total: int
    mem_used: int
    cpu_cores: int
    cpu_usage: float
    total_user: int
    online_users: int                     # seen in the last 24 hours (kept for API compatibility)
    online_now: int = 0                   # connected right now (traffic seen within online_window_seconds)
    online_now_hysteria2: int = 0
    online_window_seconds: int = 60
    users_active: int
    users_on_hold: int
    users_disabled: int
    users_expired: int
    users_limited: int
    incoming_bandwidth: int
    outgoing_bandwidth: int
    incoming_bandwidth_speed: int
    outgoing_bandwidth_speed: int
