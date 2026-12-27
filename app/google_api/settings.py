"""Settings of the Google API section (one JSON row in ``google_api_settings``).

Patch semantics: a writer sends only the keys it changed, so the panel UI and the Telegram bot never overwrite each other's
unrelated edits. Secrets are masked in normal reads; the bot (a sudo admin) reads them with ``reveal``.
"""
import logging
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.db import GetDB
from app.db.models import GoogleApiSetting, PanelSetting

log = logging.getLogger("uvicorn.error")

MASK = "********"
SECRET_FIELDS = ("bot_token", "google_api_key", "gdrive_oauth_client_secret", "gdrive_oauth_refresh_token")
BOT_TOKEN_RE = re.compile(r"^\d{6,12}:[A-Za-z0-9_-]{30,60}$")
HEARTBEAT_KEY = "google_api_heartbeat"


class GoogleApiSettings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    enabled: bool = True                              # master switch: off = the bot stops syncing to Drive
    # ---- Telegram bot
    bot_token: str = ""
    admin_ids: List[int] = Field(default_factory=list, max_length=50)   # ONLY these Telegram ids may use the bot
    # ---- Google
    google_api_key: str = ""
    gdrive_auth_mode: Literal["oauth", "service_account"] = "oauth"
    gdrive_oauth_client_id: str = ""
    gdrive_oauth_client_secret: str = ""
    gdrive_oauth_refresh_token: str = ""
    gdrive_folder_id: Optional[str] = None
    service_account_path: Optional[str] = None        # path ON THE BOT HOST
    gdrive_needs_reauth: bool = False
    # ---- sync behaviour
    update_interval_minutes: int = Field(30, ge=1, le=10080)
    include_happ_headers: bool = False                # put the panel's Happ lines (#providerid, directives) at the top of the Drive file
    include_happ_branding: bool = True                # ... and the Happ dialog's title / announcement / support link / update interval too
    include_usage_info: bool = True                   # the "34.8 GB / ∞" bar: #subscription-userinfo line in the Drive files
    usage_bucket_mb: int = Field(100, ge=1, le=10240) # usage is rounded down to this step so a file is rewritten only when it matters
    bot_language: Literal["tm", "tr"] = "tm"          # language of the Telegram bot (tm = Türkmençe, tr = Türkçe)
    smart_announce: bool = True                       # automatic per-user notice in the Happ announcement (expired / expiring / quota low)
    smart_days: int = Field(3, ge=1, le=60)           # "expiring" starts this many days before the end
    smart_traffic_pct: int = Field(90, ge=50, le=100) # "quota low" starts at this percentage of the data limit
    memory_guard: bool = True                         # keep the panel inside its memory budget (releases caches, small batches, disk spool)
    memory_budget_mb: int = Field(560, ge=128, le=16384)
    memory_soft_pct: int = Field(75, ge=40, le=95)
    memory_hard_pct: int = Field(90, ge=50, le=99)
    drive_refresh_at: Optional[str] = None            # bumped by the panel when Happ looks change: the bot rewrites the Drive files at once
    custom_default_mode: Literal["ask", "append", "replace", "byname"] = "ask"
    custom_include_inactive: bool = False
    # ---- watch (a user whose links changing refreshes every Drive file)
    watch_enabled: bool = False
    watch_username: Optional[str] = None
    watch_interval_seconds: int = Field(600, ge=30, le=86400)
    watch_notify: bool = True
    # ---- access policy engine (timer / schedule)
    access_engine_enabled: bool = True
    access_timezone: str = "Asia/Ashgabat"
    access_idle_gap_seconds: int = Field(30, ge=5, le=600)   # a pause shorter than this still counts as "active"
    access_notify: bool = True                               # the bot tells the admins when a user is stopped / started
    # ---- bot database + backups (informational for the panel, used by the bot installer)
    bot_db_path: Optional[str] = None
    backup_enabled: bool = True
    backup_interval_hours: int = Field(6, ge=1, le=720)
    backup_keep: int = Field(20, ge=1, le=500)

    @model_validator(mode="after")
    def _mem_order(self):
        if self.memory_soft_pct >= self.memory_hard_pct:
            raise ValueError("memory soft threshold must be lower than the hard threshold")
        return self

    @field_validator("bot_token", mode="before")
    @classmethod
    def _token(cls, v):
        v = (v or "").strip()
        if v and not BOT_TOKEN_RE.match(v):
            raise ValueError("Telegram bot token must look like 123456789:AA... (get it from @BotFather)")
        return v

    @field_validator("google_api_key", "gdrive_oauth_client_id", "gdrive_oauth_client_secret",
                     "gdrive_oauth_refresh_token", mode="before")
    @classmethod
    def _nospace(cls, v):
        v = (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v))
        if re.search(r"\s", v):
            raise ValueError("must not contain spaces or line breaks")
        return v

    @field_validator("admin_ids", mode="before")
    @classmethod
    def _ids(cls, v):
        if v is None:
            return []
        if isinstance(v, str):
            v = [p for p in re.split(r"[\s,;]+", v) if p]
        out: List[int] = []
        for x in v:
            try:
                i = int(x)
            except (TypeError, ValueError):
                raise ValueError(f"Telegram id must be a number: {x!r}")
            if i <= 0:
                raise ValueError(f"Telegram id must be positive: {i}")
            if i not in out:
                out.append(i)
        return out

    @field_validator("access_timezone")
    @classmethod
    def _tz(cls, v):
        from app.google_api.access import resolve_tz
        if resolve_tz(v, strict=True) is None:
            raise ValueError(f"unknown time zone: {v!r} (example: Asia/Ashgabat or UTC+5)")
        return v.strip()

    @field_validator("watch_username", "gdrive_folder_id", "service_account_path", "bot_db_path", mode="before")
    @classmethod
    def _blank_none(cls, v):
        if isinstance(v, str):
            v = v.strip()
        return v or None


_lock = threading.RLock()
_cache: Dict[str, Any] = {"v": None, "rev": 0, "init": False, "at": 0.0}
_TTL = 5.0


def _row(db) -> GoogleApiSetting:
    row = db.query(GoogleApiSetting).first()
    if row is None:
        row = GoogleApiSetting(id=1, data={}, revision=1)
        db.add(row)
        db.commit()
    return row


def load(fresh: bool = False) -> Tuple[GoogleApiSettings, int, bool]:
    """(settings, revision, initialized). ``initialized`` is False until somebody saved the section once."""
    with _lock:
        if not fresh and _cache["v"] is not None and time.monotonic() - _cache["at"] < _TTL:
            return _cache["v"], _cache["rev"], _cache["init"]
    with GetDB() as db:
        row = _row(db)
        data = dict(row.data or {})
        rev = int(row.revision or 1)
    try:
        s = GoogleApiSettings.model_validate(data)
    except Exception as exc:           # a hand-edited / old row must never take the panel down
        log.warning("google-api: stored settings invalid (%s), using defaults", exc)
        s = GoogleApiSettings()
    with _lock:
        _cache.update(v=s, rev=rev, init=bool(data), at=time.monotonic())
    return s, rev, bool(data)


def get() -> GoogleApiSettings:
    try:
        return load()[0]
    except Exception as exc:
        log.warning("google-api: settings unavailable (%s)", exc)
        return _cache["v"] or GoogleApiSettings()


def revision() -> int:
    return load()[1]


def touch_refresh(reason: str = "manual") -> None:
    """Bump the revision with a fresh timestamp so the bot notices and refreshes the Drive files immediately. Never raises."""
    try:
        if not get().include_happ_headers and reason.startswith("happ"):
            return                                    # the Drive files do not carry Happ lines: nothing to refresh
        save_patch({"drive_refresh_at": datetime.utcnow().isoformat() + "Z"}, actor=f"refresh:{reason}"[:60])
    except Exception as exc:
        log.warning("google-api: refresh request failed: %s", exc)


def masked(s: GoogleApiSettings) -> Dict[str, Any]:
    d = s.model_dump()
    for k in SECRET_FIELDS:
        d[k] = MASK if d.get(k) else ""
    return d


def save_patch(patch: Dict[str, Any], actor: str = "panel") -> Tuple[GoogleApiSettings, int, List[str]]:
    """Merge ``patch`` into the stored settings. Masked secrets / unknown keys are ignored. Raises ValueError (pydantic's
    ValidationError is a ValueError) when the result is invalid. Returns (settings, revision, changed_keys)."""
    known = set(GoogleApiSettings.model_fields)
    clean = {k: v for k, v in (patch or {}).items() if k in known and not (k in SECRET_FIELDS and v in (MASK, None))}
    with _lock, GetDB() as db:
        row = _row(db)
        cur = GoogleApiSettings.model_validate(dict(row.data or {})).model_dump()
        new = GoogleApiSettings.model_validate({**cur, **clean})
        nd = new.model_dump()
        changed = sorted(k for k in nd if nd[k] != cur.get(k))
        if changed or not row.data:
            row.data = nd
            row.revision = int(row.revision or 1) + (1 if changed else 0)
            row.updated_by = (actor or "panel")[:64]
            db.commit()
            if changed:
                log.info("google-api: settings changed by %s: %s", actor, ", ".join(c for c in changed if c not in SECRET_FIELDS)
                         + (" (+secrets)" if any(c in SECRET_FIELDS for c in changed) else ""))
        rev = int(row.revision or 1)
    with _lock:
        _cache.update(v=new, rev=rev, init=True, at=time.monotonic())
    return new, rev, changed


# ------------------------------------------------------------------ bot heartbeat
def save_heartbeat(data: Dict[str, Any]) -> None:
    keep = {k: data.get(k) for k in ("version", "host", "last_sync_at", "last_sync_added", "last_sync_updated",
                                      "last_sync_removed", "last_sync_failed", "total_users", "db_path", "db_users",
                                      "gdrive_ok", "gdrive_error", "marzban_ok", "paused", "panel_features") if k in data}
    keep["seen_at"] = datetime.utcnow().isoformat()
    with GetDB() as db:
        row = db.get(PanelSetting, HEARTBEAT_KEY)
        if row is None:
            db.add(PanelSetting(key=HEARTBEAT_KEY, value=keep))
        else:
            row.value = keep
        db.commit()


def load_heartbeat() -> Optional[Dict[str, Any]]:
    with GetDB() as db:
        row = db.get(PanelSetting, HEARTBEAT_KEY)
        return dict(row.value) if row and row.value else None
