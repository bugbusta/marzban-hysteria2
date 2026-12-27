"""First-boot seeding of the Google API section.

If a file ``google_api_seed.json`` exists (env GOOGLE_API_SEED_FILE, default /var/lib/marzban/google_api_seed.json) and the section
has never been saved, its keys are applied once as a normal settings patch and the file is renamed to ``*.applied`` (secrets are
not left lying around twice). The installer writes this file; the personal build ships one with the owner's settings.
"""
import json
import logging
import os

from app.google_api import settings as gs

log = logging.getLogger("uvicorn.error")


def seed_path() -> str:
    return os.environ.get("GOOGLE_API_SEED_FILE") or "/var/lib/marzban/google_api_seed.json"


def apply_seed() -> bool:
    path = seed_path()
    if not os.path.isfile(path):
        return False
    try:
        _, _, initialized = gs.load(fresh=True)
        if initialized:
            log.info("google-api: seed file ignored (section already configured): %s", path)
            return False
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("seed must be a JSON object")
        gs.save_patch(data, actor="seed")
        os.replace(path, path + ".applied")
        log.info("google-api: first-boot settings applied from %s (%d keys)", path, len(data))
        return True
    except Exception as exc:                      # a bad seed must never stop the panel
        log.warning("google-api: seed not applied (%s)", exc)
        return False
