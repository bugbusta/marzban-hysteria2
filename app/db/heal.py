"""Repairs proxy credentials that can never work.

Upstream Marzban fills a MISSING password/id with a fresh random value every time the user is READ, without saving it.
A stored account like ``{"trojan": {}}`` (created by a bot, an old tool, a restore...) therefore shows a different password in
every subscription fetch and in the Xray core, and a stored ``"password": ""`` is sent to clients as is - Xray then refuses
the whole config with "Trojan password is not specified". This writes a real value ONCE so panel, core and subscription agree.
Only entries that were already unusable are touched; every valid UUID / password stays exactly as it is."""
import json
from typing import Tuple
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from app import logger
from app.db.models import Proxy
from app.models.proxy import ProxyTypes
from app.utils.system import random_password

DEFAULT_SS_METHOD = "chacha20-ietf-poly1305"


def _bad_password(v) -> bool:
    return not isinstance(v, str) or not v.strip()


def _bad_uuid(v) -> bool:
    try:
        UUID(str(v))
        return False
    except (ValueError, TypeError, AttributeError):
        return True


def fix_settings(ptype, settings) -> Tuple[dict, bool]:
    if isinstance(settings, (str, bytes)):          # double-encoded JSON (bots, restores): decode it, never overwrite healthy data
        try:
            settings = json.loads(settings)
        except ValueError:
            settings = None
    s = dict(settings) if isinstance(settings, dict) else {}
    changed = not isinstance(settings, dict)
    t = ptype.value if hasattr(ptype, "value") else str(ptype)
    t = t.lower()
    if t in ("trojan", "shadowsocks") and _bad_password(s.get("password")):
        s["password"], changed = random_password(), True
    if t in ("vmess", "vless") and _bad_uuid(s.get("id")):
        s["id"], changed = str(uuid4()), True
    if t == "shadowsocks" and not s.get("method"):
        s["method"], changed = DEFAULT_SS_METHOD, True
    return s, changed


def heal_proxy_credentials(db: Session) -> int:
    fixed = 0
    for row in db.query(Proxy).all():
        if row.type == ProxyTypes.Hysteria2:
            continue                      # has its own validation (length / charset) and its own repair path
        new, changed = fix_settings(row.type, row.settings)
        if changed:
            row.settings = json.loads(json.dumps(new))
            fixed += 1
    if fixed:
        db.commit()
    return fixed


def run_at_startup() -> None:
    from app.db import GetDB
    try:
        with GetDB() as db:
            n = heal_proxy_credentials(db)
        if n:
            logger.warning(f"Repaired {n} proxy account(s) that had no usable password/id (clients must refresh their subscription)")
    except Exception as exc:                  # never block the panel from starting
        logger.error(f"proxy credential check failed: {exc}")
