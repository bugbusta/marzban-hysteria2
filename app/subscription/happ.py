"""Happ support, built into the subscription itself (no patching of source files, no image rebuilds, no timers).

What Happ reads from a subscription:
  * body lines starting with ``#``: ``#providerid <ID>`` plus Happ directives (``#ping-type: proxy-head`` ...)
  * response headers: ``profile-title``, ``announce``, ``support-url``, ``profile-update-interval``,
    ``subscription-userinfo`` (these are produced by ``app.routers.subscription.branding_headers``)

This module owns the body lines and the personalised texts:
  * global settings (panel_settings key ``happ``): Provider ID, on/off switch, directive lines
  * per-group override of the directive lines (``UserGroup.branding['happ_lines']``): None = inherit, "" = none, text = use
  * ``HAPP_PROVIDER_ID`` / ``HAPP_ENABLED`` from .env seed the Provider ID (the installer writes it), the panel can override
Happ is active only while a Provider ID exists, so a panel without one produces exactly the subscription it always did.
Nothing here may ever break a subscription: every failure path returns "no extra lines".
"""
import logging
import re
import threading
import time
from typing import Dict, Iterable, List, Optional

from pydantic import BaseModel, Field, field_validator

log = logging.getLogger("uvicorn.error")

PROVIDER_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
MAX_LINES = 40
MAX_LINE = 300

# the lines the previous marzban-happ script wrote; used while the operator has not chosen any of their own
DEFAULT_DIRECTIVES: List[str] = [
    "#ping-type: proxy-head",
    "#check-url-via-proxy: https://cp.cloudflare.com/generate_204",
    "#proxy-ping-mode: keepalive",
    "#proxy-ping-timeout: 10",
    "#subscription-ping-onopen-enabled: 1",
    "#ping-result: time",
    "#subscriptions-collapse: 0",
    "#subscriptions-expand-now: 1",
]

# placeholders usable in the title / announcement (and the per-group texts); unknown {names} are left untouched
PERSONAL_VARIABLES = ["USERNAME", "GROUP", "DATA_USAGE", "DATA_LIMIT", "DATA_LEFT", "DAYS_LEFT", "EXPIRE_DATE",
                      "JALALI_EXPIRE_DATE", "TIME_LEFT", "STATUS_EMOJI", "STATUS_TEXT"]
_PLACEHOLDER = re.compile(r"\{([A-Z_]+)\}")


def parse_lines(text: Optional[str]) -> List[str]:
    """Directive text (one per line) -> clean list. Raises ValueError with a readable message."""
    out: List[str] = []
    for raw in (text or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line:
            continue
        if not line.startswith("#"):
            raise ValueError(f"every Happ line must start with '#': {line[:40]!r}")
        if line.lower().startswith("#providerid"):
            continue                                   # the Provider ID has its own field; never duplicated by hand
        if len(line) > MAX_LINE:
            raise ValueError(f"line too long (max {MAX_LINE}): {line[:40]!r}")
        out.append(line)
    if len(out) > MAX_LINES:
        raise ValueError(f"too many lines (max {MAX_LINES})")
    return out


class HappSettings(BaseModel):
    """Global Happ settings. ``provider_id`` None = use HAPP_PROVIDER_ID from .env; ``directives`` None = the defaults."""
    enabled: bool = True
    force_links: bool = False        # Happ clients get the link format even where JSON is configured (needed for #providerid there)
    provider_id: Optional[str] = Field(None, max_length=64)
    directives: Optional[str] = Field(None, max_length=MAX_LINES * (MAX_LINE + 1))

    @field_validator("provider_id", mode="before")
    @classmethod
    def _pid(cls, v):
        if v is None:
            return None
        v = str(v).strip()
        if v and not PROVIDER_RE.match(v):
            raise ValueError("Provider ID: 4-64 characters, letters, digits, '-' and '_' only")
        return v

    @field_validator("directives")
    @classmethod
    def _dir(cls, v):
        if v is not None:
            parse_lines(v)
        return v


# ------------------------------------------------------------------ storage (panel_settings, cached)
_cache: Dict[str, object] = {"v": None, "at": 0.0}
_lock = threading.Lock()
_refreshing = threading.Lock()
_TTL = 15.0


def _env_defaults():
    from config import HAPP_ENABLED, HAPP_PROVIDER_ID
    return bool(HAPP_ENABLED), (HAPP_PROVIDER_ID or "").strip()


def load(db=None) -> HappSettings:
    from app.db import GetDB
    from app.db.models import PanelSetting

    def read(s):
        row = s.get(PanelSetting, "happ")
        return HappSettings(**(row.value or {})) if row else HappSettings()
    try:
        if db is not None:
            st = read(db)
        else:
            with GetDB() as s:
                st = read(s)
    except Exception as exc:
        log.debug("happ: cannot read settings: %s", exc)
        return _cache["v"] or HappSettings()            # type: ignore[return-value]
    with _lock:
        _cache["v"], _cache["at"] = st, time.monotonic()
    return st


def save(db, st: HappSettings) -> HappSettings:
    from app.db.models import PanelSetting
    row = db.get(PanelSetting, "happ")
    data = st.model_dump()
    if row is None:
        db.add(PanelSetting(key="happ", value=data))
    else:
        row.value = data
    db.commit()
    with _lock:
        _cache["v"], _cache["at"] = st, time.monotonic()
    return st


def settings() -> HappSettings:
    """Cached; a stale value is served at once and refreshed in the background (a subscription never waits on this)."""
    cur = _cache["v"]
    age = time.monotonic() - float(_cache["at"])        # type: ignore[arg-type]
    if cur is not None and age <= _TTL:
        return cur                                       # type: ignore[return-value]
    if _refreshing.acquire(blocking=False):
        def run():
            try:
                load()
            finally:
                _refreshing.release()
        if cur is None:
            run()
        else:
            threading.Thread(target=run, daemon=True, name="happ-settings").start()
    return _cache["v"] or HappSettings()                 # type: ignore[return-value]


def effective(st: Optional[HappSettings] = None) -> Dict[str, object]:
    """Resolved global values: where the Provider ID comes from, and the directive list in force."""
    st = st or settings()
    env_on, env_pid = _env_defaults()
    pid = st.provider_id if st.provider_id else env_pid
    source = "panel" if st.provider_id else ("env" if env_pid else "none")
    on = bool(st.enabled and env_on and pid)
    try:
        lines = parse_lines(st.directives) if st.directives is not None else list(DEFAULT_DIRECTIVES)
    except ValueError:
        lines = list(DEFAULT_DIRECTIVES)
    return {"active": on, "provider_id": pid, "source": source, "directives": lines,
            "using_default_directives": st.directives is None}


def active() -> bool:
    try:
        return bool(effective()["active"])
    except Exception:
        return False


def force_links() -> bool:
    """True only when Happ is active AND the operator asked for it: connections must never change format on their own."""
    try:
        return bool(effective()["active"] and settings().force_links)
    except Exception:
        return False


def body_lines(group_branding: Optional[dict] = None) -> List[str]:
    """The ``#`` lines to put in front of the links for a user of this group ([] when Happ is not configured)."""
    try:
        eff = effective()
        if not eff["active"]:
            return []
        lines = ["#providerid " + str(eff["provider_id"])]
        own = (group_branding or {}).get("happ_lines")
        if own is not None:                                # "" is a valid choice: this group gets no extra directives
            lines += parse_lines(own)
        else:
            lines += list(eff["directives"])               # type: ignore[arg-type]
        return lines
    except Exception as exc:
        log.warning("happ: lines skipped: %s", exc)
        return []


def prepend(links: Iterable[str], group_branding: Optional[dict] = None) -> List[str]:
    return body_lines(group_branding) + [x for x in links if x]


def personalize(text: str, variables) -> str:
    """Fill {USERNAME}, {GROUP}, {DAYS_LEFT} ... in a title / announcement. Unknown names stay as written; never raises."""
    if not text or "{" not in text:
        return text
    try:
        def sub(m):
            name = m.group(1)
            if name in PERSONAL_VARIABLES and name in variables:
                return str(variables[name])
            return m.group(0)
        return _PLACEHOLDER.sub(sub, text)
    except Exception:
        return text
