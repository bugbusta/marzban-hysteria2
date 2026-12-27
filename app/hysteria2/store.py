"""Persistence: DB row for settings/state + 0600 secret files on the persistent volume."""
import json
import os
import secrets
import tempfile
import time
from datetime import datetime
from threading import RLock
from typing import Any, Dict

from app.db import GetDB
from app.db.models import Hysteria2Config
from config import HYSTERIA2_DATA_DIR

from .schema import Hysteria2Settings

_lock = RLock()


def data_dir() -> str:
    os.makedirs(HYSTERIA2_DATA_DIR, mode=0o700, exist_ok=True)
    return HYSTERIA2_DATA_DIR


def atomic_write(path: str, content: str, mode: int = 0o600) -> None:
    """Write via temp file + fsync + rename so a crash never leaves a half-written file."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def secrets_store() -> Dict[str, str]:
    """Stats-API secret and auth-URL token, generated once, kept out of the DB and the repo."""
    path = os.path.join(data_dir(), "secrets.json")
    with _lock:
        try:
            with open(path) as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}
        changed = False
        for key in ("stats_secret", "auth_token"):
            if len(data.get(key, "")) < 32:
                data[key] = secrets.token_urlsafe(32)
                changed = True
        if changed:
            atomic_write(path, json.dumps(data))
        return data


def _row(db) -> Hysteria2Config:
    row = db.query(Hysteria2Config).first()
    if row is None:
        row = Hysteria2Config(data={}, state={})
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


# Settings are read on every subscription fetch, status poll and watchdog tick: keep the raw row for a few seconds
# (dropped on every save from this process; the TTL covers writes made by another process such as the installer CLI).
_CACHE_TTL = 5.0
_cache: Dict[str, Any] = {"data": None, "at": 0.0, "stamp": 0}


def stamp() -> int:
    """Changes whenever the settings were saved by this process; lets callers cache derived data."""
    return _cache["stamp"]


def load_settings() -> Hysteria2Settings:
    with _lock:
        now = time.monotonic()
        if _cache["data"] is None or now - _cache["at"] > _CACHE_TTL:
            with GetDB() as db:
                _cache["data"] = json.loads(json.dumps(_row(db).data or {}))
            _cache["at"] = now
        return Hysteria2Settings.model_validate(json.loads(json.dumps(_cache["data"])))


def save_settings(settings: Hysteria2Settings) -> None:
    with _lock, GetDB() as db:
        row = _row(db)
        row.data = json.loads(settings.model_dump_json())
        row.updated_at = datetime.utcnow()
        db.commit()
        _cache["data"], _cache["stamp"] = None, _cache["stamp"] + 1


def load_state() -> Dict[str, Any]:
    with _lock, GetDB() as db:
        return dict(_row(db).state or {})


def update_state(**kwargs) -> Dict[str, Any]:
    with _lock, GetDB() as db:
        row = _row(db)
        state = dict(row.state or {})
        state.update(kwargs)
        row.state = state  # reassign so SQLAlchemy sees the JSON change
        db.commit()
        return state
