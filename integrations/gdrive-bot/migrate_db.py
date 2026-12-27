#!/usr/bin/env python3
"""Mevcut bir data.db'yi yeni sürüme AKTARIR (özgün dosyaya dokunmaz).

  python3 migrate_db.py KAYNAK_data.db [HEDEF_yol_veya_klasör]

- Kaynak dosya salt-okunur açılır, bütünlük kontrolü yapılır (bozuksa durur).
- Hedefte zaten bir data.db varsa önce zaman damgalı yedeği alınır; hiçbir şey sessizce ezilmez.
- Kopyalama SQLite backup API ile yapılır (tutarlı), ardından db.init() eksik sütunları/tabloları EKLER
  (marzban_id, missing_count, ...). Mevcut kullanıcı/link/Drive eşlemeleri aynen korunur.
"""
import os
import shutil
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def count(path):
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tabs = {r[0] for r in c.execute("select name from sqlite_master where type='table'")}
        n = lambda t: c.execute(f"select count(*) from {t}").fetchone()[0] if t in tabs else 0
        return n("subscriptions"), n("custom_links")
    finally:
        c.close()


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    src = os.path.abspath(os.path.expanduser(sys.argv[1]))
    dst = os.path.abspath(os.path.expanduser(sys.argv[2])) if len(sys.argv) > 2 else os.path.join(HERE, "data.db")
    if os.path.isdir(dst) or dst.endswith("/"):
        os.makedirs(dst, exist_ok=True)
        dst = os.path.join(dst, "data.db")
    if not os.path.isfile(src):
        sys.exit(f"HATA: kaynak bulunamadı: {src}")
    c = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        ok = c.execute("pragma integrity_check").fetchone()[0]
    finally:
        c.close()
    if ok != "ok":
        sys.exit(f"HATA: kaynak veritabanı bozuk ({ok}). Başka bir yedek deneyin.")
    before = count(src)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst) and os.path.samefile(src, dst):
        print("Kaynak ve hedef aynı dosya: yalnızca şema güncelleniyor.")
    elif os.path.exists(dst):
        keep = f"{dst}.önceki-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(dst, keep)
        print(f"Hedefte var olan data.db yedeklendi: {keep}")
    if not (os.path.exists(dst) and os.path.samefile(src, dst)):
        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        d = sqlite3.connect(dst)
        try:
            s.backup(d)
        finally:
            d.close()
            s.close()
    os.environ["MZBOT_DB_PATH"] = dst
    if not os.environ.get("MZBOT_CONFIG"):      # config.load() boş bir config.json OLUŞTURMASIN
        import tempfile
        os.environ["MZBOT_CONFIG"] = os.path.join(tempfile.mkdtemp(), "config.json")
    sys.path.insert(0, HERE)
    import db
    db.init()                                   # eksik sütun/tabloları ekler, hiçbir veriyi silmez
    after = count(dst)
    chk = sqlite3.connect(dst)
    try:
        good = chk.execute("pragma integrity_check").fetchone()[0] == "ok"
    finally:
        chk.close()
    if after != before or not good:
        sys.exit(f"HATA: aktarım doğrulanamadı: önce {before}, sonra {after}, bütünlük={good}")
    print(f"Tamam ✅  {dst}\n   abonelik: {after[0]}   goşmaça kod: {after[1]}   bütünlük: ok")


if __name__ == "__main__":
    main()
