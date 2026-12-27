"""Daha önce dağıtılmış linkleri OTOMATİK geri tanır. Yalnızca link geçmişine EKLER: güncel linkler asla değişmez;
eski linkler de bir sonraki senkronda güncel içeriği alır. Kaynaklar: recovery_links.json, botun kendi yedekleri
ve gdrive-bot klasörüne konan old*.db dosyaları. Her kaynak yalnızca bir kez işlenir."""
import glob
import hashlib
import json
import logging
import os
import sqlite3

import db

log = logging.getLogger("recover-links")
BUNDLED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "recovery_links.json")


def _pairs(path: str) -> list:
    if path.endswith(".json"):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return con.execute("SELECT username, drive_file_id FROM subscriptions").fetchall()
    finally:
        con.close()


def import_all() -> int:
    db.init()
    # müşteri verisi Docker imajına girmez: kurulum aracı dosyayı botun veri klasörüne koyar
    local = os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "recovery_links.json")
    sources = [p for p in dict.fromkeys([local, BUNDLED]) if os.path.isfile(p)]
    sources += sorted(glob.glob(os.path.join(db.resolve_backup_dir(), "data-*.db")))
    sources += sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(db.DB_PATH)), "old*.db")))
    added = 0
    for path in sources:
        try:
            st = os.stat(path)
            mark = "imported_" + hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()
            if db.meta_get(mark):
                continue
            for name, fid in _pairs(path):
                if name and fid and fid not in db.history_ids(name):
                    db.history_add(name, fid)
                    added += 1
            db.meta_set(mark, "1")
        except Exception as e:          # bozuk bir kaynak senkronu asla durdurmaz
            log.warning("Eski link kaynağı okunamadı (%s): %s", path, e)
    return added


if __name__ == "__main__":
    print("Link geçmişine eklenen:", import_all())
