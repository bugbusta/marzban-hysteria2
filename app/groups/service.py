"""Group helpers: branding resolution (group > global > environment defaults), remark templates, protocol sync."""
import logging
import re
import threading
import time
from typing import Dict, Iterable, List, Optional, Tuple

from pydantic import BaseModel, Field, field_validator

from app.db import GetDB
from app.db.models import PanelSetting, Proxy, User, UserGroup
from app.models.proxy import ProxyTypes
from config import SUB_PROFILE_TITLE, SUB_SUPPORT_URL, SUB_UPDATE_INTERVAL

log = logging.getLogger("uvicorn.error")

# every variable a remark template may use (the host remark itself is {REMARK})
TEMPLATE_VARIABLES = ["REMARK", "USERNAME", "GROUP", "SERVER_IP", "DATA_USAGE", "DATA_LIMIT", "DATA_LEFT", "DAYS_LEFT",
                      "EXPIRE_DATE", "JALALI_EXPIRE_DATE", "TIME_LEFT", "STATUS_EMOJI", "STATUS_TEXT"]
BRANDING_FIELDS = ("title", "announce", "support_url", "update_interval", "remark_template", "happ_lines", "web_page_url")


class Branding(BaseModel):
    """Tri-state per field: None = inherit (group -> global -> built-in default), "" = hide it, text = use it."""
    title: Optional[str] = Field(None, max_length=128)
    announce: Optional[str] = Field(None, max_length=1024)
    support_url: Optional[str] = Field(None, max_length=256)
    update_interval: Optional[float] = Field(None, ge=0, le=744)   # hours (1.5 = 1 h 30 min); 0 = do not send the header
    remark_template: Optional[str] = Field(None, max_length=200)
    web_page_url: Optional[str] = Field(None, max_length=256)      # the (i) button of Happ: profile-web-page-url
    happ_lines: Optional[str] = Field(None, max_length=8000)       # Happ directive lines of this group (one per line)

    @field_validator("update_interval")
    @classmethod
    def _interval(cls, v):
        if v is None:
            return v
        v = round(float(v), 4)
        if 0 < v < 1 / 60:
            raise ValueError("update interval must be at least 1 minute")
        return int(v) if v == int(v) else v          # keep whole hours as ints: {"update_interval": 12}

    @field_validator("title", "announce", "support_url", "remark_template", "happ_lines", "web_page_url", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("support_url", "web_page_url")
    @classmethod
    def _url(cls, v):
        if v and not re.match(r"^(https?://|tg://|mailto:)", v, re.I):
            raise ValueError("support link must start with https://, http://, tg:// or mailto:")
        return v

    @field_validator("happ_lines")
    @classmethod
    def _happ(cls, v):
        if v:
            from app.subscription import happ
            happ.parse_lines(v)
        return v

    @field_validator("remark_template")
    @classmethod
    def _tpl(cls, v):
        if v:
            check_template(v)
        return v


def check_template(tpl: str) -> None:
    """Reject templates that would raise at subscription time (unknown positional fields, bad format specs)."""
    try:
        fields = [f for _, f, _, _ in __import__("string").Formatter().parse(tpl) if f is not None]
    except ValueError as exc:
        raise ValueError(f"invalid template: {exc}")
    for f in fields:
        if f not in TEMPLATE_VARIABLES:
            raise ValueError(f"unknown field {{{f}}}; use only: " + ", ".join("{%s}" % v for v in TEMPLATE_VARIABLES))
    if "{REMARK}" not in tpl:
        raise ValueError("the template must contain {REMARK} (the original config name), e.g. \"{GROUP} | {REMARK}\"")


# ------------------------------------------------------------------ global branding (panel_settings.branding)
_cache: Dict[str, object] = {"v": None, "at": 0.0}
_lock = threading.Lock()


def load_global(db=None) -> Branding:
    def read(s):
        row = s.get(PanelSetting, "branding")
        return Branding(**(row.value or {})) if row else Branding()
    try:
        if db is not None:
            b = read(db)
        else:
            with GetDB() as s:
                b = read(s)
    except Exception as exc:
        log.debug("branding: cannot read global settings: %s", exc)
        return _cache["v"] or Branding()           # type: ignore[return-value]
    with _lock:
        _cache["v"], _cache["at"] = b, time.monotonic()
    return b


def save_global(db, b: Branding) -> Branding:
    row = db.get(PanelSetting, "branding")
    data = b.model_dump()
    if row is None:
        db.add(PanelSetting(key="branding", value=data))
    else:
        row.value = data
    db.commit()
    with _lock:
        _cache["v"], _cache["at"] = b, time.monotonic()
    return b


def _pick(group_val, global_val, default):
    """None inherits; "" (or 0 for the interval) hides; anything else wins."""
    for v in (group_val, global_val):
        if v is not None:
            return v
    return default


def effective_branding(group: Optional[UserGroup], g: Branding) -> Dict[str, Optional[object]]:
    gb = Branding(**(group.branding or {})) if group is not None and group.branding else Branding()
    return {
        "title": _pick(gb.title, g.title, SUB_PROFILE_TITLE),
        "announce": _pick(gb.announce, g.announce, ""),
        "support_url": _pick(gb.support_url, g.support_url, SUB_SUPPORT_URL),
        "update_interval": _pick(gb.update_interval, g.update_interval, SUB_UPDATE_INTERVAL),
        "remark_template": _pick(gb.remark_template, g.remark_template, ""),
        "web_page_url": _pick(gb.web_page_url, g.web_page_url, ""),
        "happ_lines": gb.happ_lines,          # None = the global Happ directives
        "group": group.name if group is not None else "",
    }


# ------------------------------------------------------------------ protocols
def parse_protocols(values: Iterable[str]) -> List[ProxyTypes]:
    out: List[ProxyTypes] = []
    for v in values:
        try:
            p = ProxyTypes(str(v).lower())
        except ValueError:
            raise ValueError(f"unknown protocol '{v}' (use: " + ", ".join(p.value for p in ProxyTypes) + ")")
        if p not in out:
            out.append(p)
    return out


def sync_protocols(db, dbuser: User, add: Iterable[ProxyTypes] = (), remove: Iterable[ProxyTypes] = ()) -> Tuple[List[str], List[str]]:
    """Add / remove protocol rows of one user (no commit). Returns (added, removed) protocol names."""
    have = {p.type: p for p in dbuser.proxies}
    added, removed = [], []
    for t in add:
        if t not in have:
            settings = t.settings_model().dict(no_obj=True)
            dbuser.proxies.append(Proxy(type=t, settings=settings))
            added.append(t.value)
    for t in remove:
        if t in have:
            db.delete(have[t])
            removed.append(t.value)
    return added, removed


def push_to_cores(dbuser: User) -> None:
    """Make the running Xray cores / Hysteria 2 pick the change up now (best effort; they re-read it on restart anyway)."""
    try:
        from app import xray
        xray.operations.update_user(dbuser)
    except Exception as exc:
        log.warning("groups: could not push %s to the cores: %s", dbuser.username, exc)


def push_ids_to_cores(ids: List[int]) -> None:
    """Background part of a bulk change: own session, small chunks, one broken user never stops the rest."""
    from sqlalchemy.orm import selectinload
    for i in range(0, len(ids), 100):
        try:
            with GetDB() as db:
                for u in db.query(User).options(selectinload(User.proxies)).filter(User.id.in_(ids[i:i + 100])).all():
                    push_to_cores(u)
        except Exception as exc:
            log.error("groups: updating the cores failed for a chunk of users: %s", exc)


_GLOBAL_TTL = 30.0
_refreshing = threading.Lock()


def global_branding() -> Branding:
    """Cached global branding for code that must never wait on the database (response serialisation). Stale values are
    served at once and refreshed in the background."""
    cur = _cache["v"]
    age = time.monotonic() - float(_cache["at"])      # type: ignore[arg-type]
    if cur is not None and age <= _GLOBAL_TTL:
        return cur                                      # type: ignore[return-value]
    if _refreshing.acquire(blocking=False):
        def run():
            try:
                load_global()
            finally:
                _refreshing.release()
        if cur is None:
            run()                                       # cold start: load once, synchronously
        else:
            threading.Thread(target=run, daemon=True, name="branding").start()
    return _cache["v"] or Branding()                    # type: ignore[return-value]
