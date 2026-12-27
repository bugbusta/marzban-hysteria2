"""Unified install: the panel prepares everything the Google Drive bot needs, so nobody types a URL / user / password.

When GOOGLE_BOT_PROVISION=1 (the installer sets it) the panel, at start-up:
  * makes sure a dedicated sudo admin ``google-bot`` exists (random password, never shown),
  * writes ``<GOOGLE_BOT_DIR>/config.json`` (default /var/lib/marzban/gdrive-bot) with the panel address + that login.
The bot (a second compose service on the same image) reads this file. Existing values are never overwritten, the password is
only generated once. Bot token / authorized Telegram IDs / Drive keys come from the dashboard (Google API section) as usual.
"""
import json
import logging
import os
import secrets

log = logging.getLogger("uvicorn.error")
ADMIN = "google-bot"


def bot_dir() -> str:
    return os.environ.get("GOOGLE_BOT_DIR") or "/var/lib/marzban/gdrive-bot"


def provision() -> bool:
    if os.environ.get("GOOGLE_BOT_PROVISION", "0") != "1":
        return False
    from passlib.context import CryptContext
    from app.db import GetDB
    from app.db.models import Admin
    from config import UVICORN_PORT, UVICORN_SSL_CERTFILE, UVICORN_SSL_KEYFILE

    d = bot_dir()
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "config.json")
    cfg = {}
    if os.path.isfile(path):
        try:
            cfg = json.load(open(path, encoding="utf-8"))
        except Exception:
            cfg = {}
    scheme = "https" if (UVICORN_SSL_CERTFILE and UVICORN_SSL_KEYFILE) else "http"
    url = f"{scheme}://127.0.0.1:{UVICORN_PORT}"
    with GetDB() as db:
        adm = db.query(Admin).filter(Admin.username == ADMIN).first()
        if adm is not None and cfg.get("marzban_username") == ADMIN and cfg.get("marzban_password"):
            changed = cfg.get("marzban_base_url") != url
            if not changed:
                return False
            cfg["marzban_base_url"] = url
        else:
            pw = secrets.token_urlsafe(24)
            hashed = CryptContext(schemes=["bcrypt"], deprecated="auto").hash(pw)
            if adm is None:
                db.add(Admin(username=ADMIN, hashed_password=hashed, is_sudo=True))
            else:
                adm.hashed_password, adm.is_sudo = hashed, True
            db.commit()
            cfg.update(marzban_base_url=url, marzban_username=ADMIN, marzban_password=pw)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    log.info("google-api: bot login prepared in %s", path)
    return True
