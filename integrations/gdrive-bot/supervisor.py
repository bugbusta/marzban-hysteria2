"""Birleşik kurulumda botun giriş noktası (docker: `python supervisor.py`).

Bot belirteci panelden (Google API bölümü) girilir. Belirteç yokken bot çıkmaz/yeniden başlama döngüsüne girmez:
burada panel ayarları çekilir ve belirteç gelince bot.py'ye geçilir (aynı süreç, os.execv). Panel henüz açılmadıysa beklenir."""
import asyncio
import logging
import os
import sys
import time

import config
import db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("supervisor")
for _n in ("httpx", "httpcore", "apscheduler.executors.default"):   # her HTTP isteği için günlük satırı yazmasın (15 sn'de bir poll = günlük şişmesi)
    logging.getLogger(_n).setLevel(logging.WARNING)


async def pull():
    import panel_link
    try:
        await panel_link.sync_settings()
    except Exception as e:
        log.info("panel bekleniyor: %s", e)


def ready(cfg: dict) -> bool:
    return bool(cfg.get("bot_token"))


def main():
    db.init()
    waited = 0
    while True:
        cfg = config.load()
        if cfg.get("marzban_base_url") and cfg.get("marzban_username") and cfg.get("marzban_password"):
            asyncio.run(pull())
            cfg = config.load()
            drive_ok = cfg.get("google_api_key") and (cfg.get("gdrive_oauth_refresh_token") or cfg.get("service_account_path"))
            if drive_ok and not cfg.get("onboarding_done"):
                config.update(onboarding_done=True)     # Drive bilgileri panelden geldi: sihirbaz gerekmez
        if ready(config.load()):
            log.info("Bot belirteci hazır, bot başlatılıyor.")
            os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot.py")])
        if waited % 600 == 0:
            log.info("Bot belirteci bekleniyor: panel -> menü -> Google API bölümüne girin.")
        time.sleep(10)
        waited += 10


if __name__ == "__main__":
    main()
