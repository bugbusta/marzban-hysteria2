"""
subscriptions tablosu: her Marzban kullanıcısının hangi Google Drive
dosyasına karşılık geldiğini ve son içerik hash'ini tutar.
Bu sayede sync.py her taramada sadece DEĞİŞENLERİ günceller (az güç, çok iş).
"""
import hashlib
import json
import logging
import shutil
import sqlite3
import os
import glob
import tarfile
import time
import threading
from contextlib import contextmanager

import config

log = logging.getLogger("db")
_BASE = os.path.dirname(os.path.abspath(__file__))


def resolve_db_path() -> str:
    """data.db nerede? Öncelik: MZBOT_DB_PATH ortam değişkeni > config.json "bot_db_path" > botun klasörü.
    (Kurulumda sorulan yol buraya yazılır; yol bir klasörse içindeki data.db kullanılır.)"""
    p = os.environ.get("MZBOT_DB_PATH")
    if not p:
        try:
            p = (config.load() or {}).get("bot_db_path")
        except Exception:
            p = None
    if not p:
        return os.path.join(_BASE, "data.db")
    p = os.path.expanduser(p)
    return os.path.join(p, "data.db") if os.path.isdir(p) else p


def resolve_backup_dir() -> str:
    d = os.environ.get("MZBOT_BACKUP_DIR")
    if not d:
        try:
            d = (config.load() or {}).get("backup_dir")
        except Exception:
            d = None
    return os.path.expanduser(d) if d else os.path.join(os.path.dirname(DB_PATH), "backups")


DB_PATH = resolve_db_path()
_lock = threading.RLock()  # RLock: init() içinden yardımcılar çağrılabilsin
BACKUP_DIR = resolve_backup_dir()


def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _session():
    """Commit eder VE bağlantıyı gerçekten kapatır (sqlite3'ün kendi with'i kapatmaz)."""
    conn = _conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def integrity_ok(path: str | None = None) -> bool:
    path = path or DB_PATH
    if not os.path.exists(path):
        return True
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            return conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False


_ready = {"key": None}


def _db_key():
    try:
        return (DB_PATH, os.stat(DB_PATH).st_ino)
    except OSError:
        return None


def init(force: bool = False):
    """Şema + bütünlük denetimi. Her sync çağrısı init() çağırdığı için süreç başına BİR kez çalışır (20 bin kayıtta
    integrity_check ≈15 ms/çağrı idi); dosya değişirse (geri yükleme / silinme) otomatik yeniden çalışır."""
    global DB_PATH, BACKUP_DIR
    if not force and _ready["key"] is not None and _ready["key"] == _db_key():
        return
    if os.path.dirname(DB_PATH):
        os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    if not integrity_ok():
        # bozuk veritabanı: bozuğu sakla, en son sağlam yedeği geri yükle (veri kaybını en aza indirir)
        bad = DB_PATH + time.strftime(".corrupt-%Y%m%d-%H%M%S")
        shutil.move(DB_PATH, bad)
        for ext in ("-wal", "-shm"):
            if os.path.exists(DB_PATH + ext):
                os.remove(DB_PATH + ext)
        restored = restore_latest_backup()
        log.error("data.db bozuk bulundu (%s'e taşındı); yedekten geri yüklendi: %s", bad, restored)
    with _lock, _session() as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                username TEXT PRIMARY KEY,
                drive_file_id TEXT NOT NULL,
                content_hash TEXT,
                media_link TEXT,
                last_seen_expire INTEGER,
                last_seen_status TEXT,
                fingerprint TEXT,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        # Goşmaça kodlar tablosu: YENİ tablo, mevcut tablolara dokunmaz
        c.execute("""
            CREATE TABLE IF NOT EXISTS custom_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                scope TEXT NOT NULL,          -- '*' = hemmesi, ýa-da Marzban ulanyjy ady
                link TEXT NOT NULL,
                remark TEXT,
                proto TEXT,
                label TEXT,
                endpoint TEXT,
                name_key TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(scope, link)
            )
        """)
        c.execute("CREATE INDEX IF NOT EXISTS idx_custom_scope ON custom_links(scope)")
        # eski data.db dosyalarında fingerprint sütunu olmayabilir
        cols = [r["name"] for r in c.execute("PRAGMA table_info(subscriptions)").fetchall()]
        if "fingerprint" not in cols:
            c.execute("ALTER TABLE subscriptions ADD COLUMN fingerprint TEXT")
        # panel entegrasyonu: kullanıcıyı panel kimliğiyle takip et (yeniden adlandırma Drive linkini bozmasın)
        if "marzban_id" not in cols:
            c.execute("ALTER TABLE subscriptions ADD COLUMN marzban_id INTEGER")
        if "missing_count" not in cols:
            c.execute("ALTER TABLE subscriptions ADD COLUMN missing_count INTEGER DEFAULT 0")
        c.execute("CREATE INDEX IF NOT EXISTS idx_subscriptions_mid ON subscriptions(marzban_id)")
        c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        # link geçmişi: her kullanıcının gördüğü her dosya kimliği kalıcı olarak saklanır (yedek döngüsü silemez)
        c.execute("CREATE TABLE IF NOT EXISTS link_history (username TEXT NOT NULL, drive_file_id TEXT NOT NULL, "
                  "media_link TEXT, first_seen TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (username, drive_file_id))")
        c.execute("INSERT OR IGNORE INTO link_history (username, drive_file_id, media_link, first_seen) "
                  "SELECT username, drive_file_id, media_link, updated_at FROM subscriptions")
        import rbac                      # çok yöneticili yetkilendirme: yalnızca YENİ tablolar/tetikleyiciler
        rbac.init(c)
    _ready["key"] = _db_key()


def history_ids(username: str) -> list:
    """Bu ada daha önce verilmiş tüm Drive dosyaları (en eski önce). Başka bir kullanıcının güncel dosyası hariç."""
    with _lock, _session() as c:
        return [r[0] for r in c.execute(
            "SELECT drive_file_id FROM link_history WHERE username=? AND drive_file_id NOT IN "
            "(SELECT drive_file_id FROM subscriptions WHERE username<>?) ORDER BY first_seen, rowid", (username, username))]


def owners_of(drive_file_id: str) -> set:
    with _lock, _session() as c:
        return {r[0] for r in c.execute(
            "SELECT username FROM link_history WHERE drive_file_id=? UNION SELECT username FROM subscriptions "
            "WHERE drive_file_id=?", (drive_file_id, drive_file_id))}


def history_add(username: str, drive_file_id: str, link: str | None = None):
    with _lock, _session() as c:
        c.execute("INSERT OR IGNORE INTO link_history (username, drive_file_id, media_link) VALUES (?,?,?)",
                  (username, drive_file_id, link))


def get(username: str):
    with _lock, _session() as c:
        row = c.execute("SELECT * FROM subscriptions WHERE username=?", (username,)).fetchone()
        return dict(row) if row else None


def all_rows():
    with _lock, _session() as c:
        rows = c.execute("SELECT * FROM subscriptions").fetchall()
        return [dict(r) for r in rows]


def upsert(username, drive_file_id, content_hash, media_link, expire=None, status=None, fingerprint=None,
           marzban_id=None):
    with _lock, _session() as c:
        c.execute("""
            INSERT INTO subscriptions (username, drive_file_id, content_hash, media_link, last_seen_expire, last_seen_status, fingerprint, updated_at, marzban_id, missing_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, 0)
            ON CONFLICT(username) DO UPDATE SET
                drive_file_id=excluded.drive_file_id,
                content_hash=excluded.content_hash,
                media_link=excluded.media_link,
                last_seen_expire=excluded.last_seen_expire,
                last_seen_status=excluded.last_seen_status,
                fingerprint=excluded.fingerprint,
                updated_at=CURRENT_TIMESTAMP,
                marzban_id=COALESCE(excluded.marzban_id, subscriptions.marzban_id),
                missing_count=0
        """, (username, drive_file_id, content_hash, media_link, expire, status, fingerprint, marzban_id))
        c.execute("INSERT OR IGNORE INTO link_history (username, drive_file_id, media_link) VALUES (?,?,?)",
                  (username, drive_file_id, media_link))


# ---------------- Link kilidi: API anahtarı sabitlenir, linkler ayar değişince değişmez ----------------

def key_of(link: str | None) -> str | None:
    return link.split("&key=", 1)[1] if link and "&key=" in link else None


def link_key() -> str | None:
    """Linklerde kullanılan sabit anahtar. İlk seferde mevcut linklerin çoğunluğundan alınır."""
    k = meta_get("link_key")
    if k:
        return k
    keys = [key_of(r.get("media_link")) for r in all_rows()]
    keys = [x for x in keys if x]
    if not keys:
        return None
    k = max(set(keys), key=keys.count)
    meta_set("link_key", k)
    return k


def media_link(file_id: str, api_key: str) -> str:
    k = link_key()
    if not k:
        k = api_key
        meta_set("link_key", k)
    return f"https://www.googleapis.com/drive/v3/files/{file_id}?alt=media&key={k}"


# ---------------- Panel kimliği (marzban_id) / yeniden adlandırma / silme freni ----------------

def set_marzban_id(username: str, marzban_id: int):
    with _lock, _session() as c:
        c.execute("UPDATE subscriptions SET marzban_id=? WHERE username=? AND (marzban_id IS NULL OR marzban_id<>?)",
                  (marzban_id, username, marzban_id))


def rename_row(old: str, new: str) -> bool:
    """Kullanıcı adı değişti: Drive dosyası/linki AYNI kalır, sadece satırın adı (ve ona özel kodlar) taşınır.
    Hedef ad zaten varsa False döner (hiçbir şey değişmez)."""
    with _lock, _session() as c:
        if c.execute("SELECT 1 FROM subscriptions WHERE username=?", (new,)).fetchone():
            return False
        n = c.execute("UPDATE subscriptions SET username=?, missing_count=0, updated_at=CURRENT_TIMESTAMP WHERE username=?",
                      (new, old)).rowcount
        if n:
            c.execute("UPDATE OR IGNORE custom_links SET scope=? WHERE scope=?", (new, old))
            c.execute("DELETE FROM custom_links WHERE scope=?", (old,))
        if n:
            c.execute("UPDATE OR IGNORE user_owners SET username=? WHERE username=?", (new, old))
            c.execute("UPDATE OR IGNORE link_history SET username=? WHERE username=?", (new, old))
        return bool(n)


def bump_missing(username: str) -> int:
    """Marzban listesinde görünmeyen kullanıcının 'kaybolma sayacını' artırır (silme için ardışık 2 tur gerekir)."""
    with _lock, _session() as c:
        c.execute("UPDATE subscriptions SET missing_count=COALESCE(missing_count,0)+1 WHERE username=?", (username,))
        r = c.execute("SELECT missing_count FROM subscriptions WHERE username=?", (username,)).fetchone()
        return int(r["missing_count"]) if r else 0


def clear_missing(usernames):
    names = list(usernames)
    if not names:
        return
    with _lock, _session() as c:
        for i in range(0, len(names), 500):
            chunk = names[i:i + 500]
            c.execute("UPDATE subscriptions SET missing_count=0 WHERE missing_count<>0 AND username IN (%s)"
                      % ",".join("?" * len(chunk)), chunk)


def meta_get(key: str, default=None):
    with _lock, _session() as c:
        r = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r["value"] if r else default


def meta_set(key: str, value):
    with _lock, _session() as c:
        c.execute("INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))


def meta_del(key: str):
    with _lock, _session() as c:
        c.execute("DELETE FROM meta WHERE key=?", (key,))


def db_stats() -> dict:
    with _lock, _session() as c:
        n = c.execute("SELECT COUNT(*) n FROM subscriptions").fetchone()["n"]
        w = c.execute("SELECT COUNT(*) n FROM subscriptions WHERE marzban_id IS NOT NULL").fetchone()["n"]
        cl = c.execute("SELECT COUNT(*) n FROM custom_links").fetchone()["n"]
    return {"path": DB_PATH, "subscriptions": n, "with_panel_id": w, "custom_links": cl}


# ---------------- Panel aynası (veri kaybında panelden geri kurulum) ----------------

def mirror_drive_items() -> list:
    """Panele gönderilecek kayıtlar: panel kimliği bilinen her kullanıcı için Drive dosya eşlemesi (API anahtarı DAHİL DEĞİL)."""
    out = []
    for r in all_rows():
        if r.get("marzban_id") is None:
            continue
        aliases = [i for i in history_ids(r["username"]) if i != r["drive_file_id"]]
        out.append({"key": str(r["marzban_id"]), "user_id": int(r["marzban_id"]),
                    "data": {"username": r["username"], "drive_file_id": r["drive_file_id"],
                             "content_hash": r.get("content_hash"), "fingerprint": r.get("fingerprint"),
                             "status": r.get("last_seen_status"), "expire": r.get("last_seen_expire"),
                             **({"aliases": aliases} if aliases else {})}})
    return out


def _custom_key(scope: str, link: str) -> str:
    return f"{scope}|{hashlib.sha1(link.encode('utf-8')).hexdigest()[:24]}"[:128]


def mirror_custom_items() -> list:
    out = []
    with _lock, _session() as c:
        for r in c.execute("SELECT * FROM custom_links ORDER BY id").fetchall():
            out.append({"key": _custom_key(r["scope"], r["link"]), "user_id": None,
                        "data": {"scope": r["scope"], "link": r["link"], "remark": r["remark"], "proto": r["proto"],
                                 "label": r["label"], "endpoint": r["endpoint"], "name_key": r["name_key"]}})
    return out


def mirror_digest(items: list) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def restore_from_mirror(drive_items: list, custom_items: list, id_to_username: dict, api_key: str) -> dict:
    """Yerel veritabanı boş/kayıpsa panelin aynasından Drive eşlemesini ve goşmaça kodları geri kurar.
    Sadece panelde hâlâ var olan kullanıcılar (güncel adlarıyla) geri yüklenir; mevcut satırların ÜSTÜNE yazmaz."""
    res = {"subscriptions": 0, "custom_links": 0, "skipped": 0}
    with _lock, _session() as c:
        for it in drive_items:
            d, mid = it.get("data") or {}, it.get("user_id")
            uname = id_to_username.get(mid)
            if not uname or not d.get("drive_file_id"):
                res["skipped"] += 1
                continue
            link = f"https://www.googleapis.com/drive/v3/files/{d['drive_file_id']}?alt=media&key={api_key}"
            cur = c.execute(
                "INSERT OR IGNORE INTO subscriptions (username, drive_file_id, content_hash, media_link, last_seen_expire, "
                "last_seen_status, fingerprint, marzban_id, missing_count) VALUES (?,?,?,?,?,?,?,?,0)",
                (uname, d["drive_file_id"], d.get("content_hash"), link, d.get("expire"), d.get("status"),
                 d.get("fingerprint"), mid))
            res["subscriptions"] += cur.rowcount
        known = set(id_to_username.values()) | {"*"}
        for it in custom_items:
            d = it.get("data") or {}
            if d.get("scope") not in known or not d.get("link"):
                res["skipped"] += 1
                continue
            cur = c.execute(
                "INSERT OR IGNORE INTO custom_links (scope, link, remark, proto, label, endpoint, name_key) VALUES (?,?,?,?,?,?,?)",
                (d["scope"], d["link"], d.get("remark", ""), d.get("proto", ""), d.get("label", ""),
                 d.get("endpoint", ""), d.get("name_key", "")))
            res["custom_links"] += cur.rowcount
    return res


def merge_from_mirror(drive_items: list, id_to_username: dict, api_key: str) -> int:
    """Dolu ama ESKİ olabilecek data.db'yi panel aynasıyla birleştirir. Panel kaydı ana link olur; yereldeki
    farklı dosya link geçmişinde kalır (o da güncellenmeye devam eder): hiçbir link ölmez."""
    changed = 0
    for it in drive_items:
        d, uname = it.get("data") or {}, id_to_username.get(it.get("user_id"))
        fid = d.get("drive_file_id")
        if not uname or not fid:
            continue
        for a in [*(d.get("aliases") or []), fid]:
            history_add(uname, a)
        row = get(uname)
        if row is None or row["drive_file_id"] != fid:
            if row is not None:
                history_add(uname, row["drive_file_id"], row.get("media_link"))
            upsert(uname, fid, None, media_link(fid, api_key), marzban_id=it.get("user_id"))
            changed += 1
    return changed


def delete(username: str):
    with _lock, _session() as c:
        c.execute("DELETE FROM subscriptions WHERE username=?", (username,))
        c.execute("DELETE FROM user_owners WHERE username=?", (username,))   # kota/ad serbest kalsın


def search(query: str):
    """Gelişmiş arama: büyük/küçük harf duyarsız, kısmi eşleşme, boşluk/özel karakter toleranslı."""
    q = normalize(query)
    with _lock, _session() as c:
        rows = c.execute("SELECT * FROM subscriptions").fetchall()
    results = []
    for r in rows:
        uname_norm = normalize(r["username"])
        if q and q in uname_norm:
            results.append(dict(r))
    import rbac
    return rbac.filter_rows(results)        # alt yönetici yalnızca kendi kullanıcılarını görür


# ---------------- Güvenlik: yedek + yardımcılar ----------------

def normalize(text: str) -> str:
    """Arama için: küçük harf, sadece harf/rakam."""
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def restore_latest_backup() -> str | None:
    """En son sağlam data-*.db yedeğini DB_PATH'e kopyalar. Yedek yoksa boş veritabanı (init oluşturur) ve None."""
    for f in sorted(glob.glob(os.path.join(resolve_backup_dir(), "data-*.db")), reverse=True):
        if integrity_ok(f):
            shutil.copy2(f, DB_PATH)
            _ready["key"] = None          # geri yüklenen dosyada yeni tablolar olmayabilir: init yeniden çalışsın
            return f
    return None


def backup_bundle(keep: int = 10) -> str | None:
    """Tek dosyada TAM yedek: veritabanı (tutarlı kopya) + config.json + secrets/. Kurulum/taşıma için tek dosya yeter.
    Şunları içerir: data.db, config.json, secrets/*. (config.json gizli anahtarlar içerir: dosyayı güvenli sakla.)"""
    if not os.path.exists(DB_PATH):
        return None
    bdir = resolve_backup_dir()
    os.makedirs(bdir, exist_ok=True)
    tmp = os.path.join(bdir, ".bundle-tmp.db")
    with _lock:
        src = sqlite3.connect(DB_PATH, timeout=30)
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    dest = os.path.join(bdir, time.strftime("bundle-%Y%m%d-%H%M%S.tar.gz"))
    with tarfile.open(dest, "w:gz") as tf:
        tf.add(tmp, arcname="data.db")
        if os.path.exists(config.CONFIG_PATH):
            tf.add(config.CONFIG_PATH, arcname="config.json")
        sec = os.path.join(os.path.dirname(os.path.abspath(config.CONFIG_PATH)), "secrets")
        if os.path.isdir(sec):
            tf.add(sec, arcname="secrets")
    os.remove(tmp)
    os.chmod(dest, 0o600)
    for old_b in sorted(glob.glob(os.path.join(bdir, "bundle-*.tar.gz")))[:-keep]:
        try:
            os.remove(old_b)
        except OSError:
            pass
    return dest


def backup(min_interval_hours: float = 6, keep: int = 20, force: bool = False):
    """data.db'nin tutarlı bir yedeğini backups/ klasörüne alır (sqlite backup API).
    En son yedek min_interval_hours'tan yeniyse atlar. Eski yedekler döndürülür.
    Hiçbir tabloya/sütuna dokunmaz. Yedek dosya yolunu ya da None döndürür."""
    if not os.path.exists(DB_PATH):
        return None
    bdir = resolve_backup_dir()
    os.makedirs(bdir, exist_ok=True)
    existing = sorted(glob.glob(os.path.join(bdir, "data-*.db")))
    if existing and not force:
        if time.time() - os.path.getmtime(existing[-1]) < min_interval_hours * 3600:
            return None
    dest = os.path.join(bdir, time.strftime("data-%Y%m%d-%H%M%S.db"))
    with _lock:
        src = sqlite3.connect(DB_PATH, timeout=30)
        try:
            dst = sqlite3.connect(dest)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    if not integrity_ok(dest):       # bozuk yedek asla saklanmaz (eski sağlamları döndürmesin)
        try:
            os.remove(dest)
        except OSError:
            pass
        raise RuntimeError("Yedek bütünlük denetiminden geçmedi; atıldı")
    existing = sorted(glob.glob(os.path.join(bdir, "data-*.db")))
    for old in existing[:-keep]:
        try:
            os.remove(old)
        except OSError:
            pass
    return dest


def rebuild_links(api_key: str) -> int:
    """Google API Key değiştiğinde saklı media_link'leri yeni anahtarla yeniden üretir.
    Sadece media_link sütununu günceller, başka hiçbir şeye dokunmaz."""
    backup(force=True)
    meta_set("link_key", api_key)      # yalnızca bilinçli komutla değişir
    n = 0
    with _lock, _session() as c:
        rows = c.execute("SELECT username, drive_file_id FROM subscriptions").fetchall()
        for r in rows:
            link = f"https://www.googleapis.com/drive/v3/files/{r['drive_file_id']}?alt=media&key={api_key}"
            c.execute("UPDATE subscriptions SET media_link=? WHERE username=?", (link, r["username"]))
            n += 1
    return n


# ---------------- Goşmaça kodlar (custom_links) ----------------

def _item_values(scope, it):
    return (scope, it["link"], it.get("remark", ""), it.get("proto", ""), it.get("label", ""),
            it.get("endpoint", ""), it.get("key", ""))


def custom_add(scopes, items, mode: str = "append") -> dict:
    """items: links.parse_link çıktıları (ok=True). mode:
      append  -> mevcutların ÜSTÜNE ekler (aynı link zaten varsa atlar)
      replace -> o kapsamdaki (scope) TÜM eski kodları siler, yenileri ekler
      byname  -> aynı ada (remark) sahip eski kodları siler/yerine koyar, diğerlerini ekler
    Tek transaction: hata olursa hiçbir şey değişmez."""
    res = {"added": 0, "removed": 0, "skipped": 0}
    with _lock, _session() as c:
        for scope in scopes:
            if mode == "replace":
                res["removed"] += c.execute("DELETE FROM custom_links WHERE scope=?", (scope,)).rowcount
            elif mode == "byname":
                keys = {it.get("key") for it in items}
                for row in c.execute("SELECT id, name_key FROM custom_links WHERE scope=?", (scope,)).fetchall():
                    if row["name_key"] in keys:
                        c.execute("DELETE FROM custom_links WHERE id=?", (row["id"],))
                        res["removed"] += 1
            for it in items:
                cur = c.execute(
                    "INSERT OR IGNORE INTO custom_links (scope, link, remark, proto, label, endpoint, name_key) "
                    "VALUES (?,?,?,?,?,?,?)", _item_values(scope, it))
                if cur.rowcount:
                    res["added"] += 1
                else:
                    res["skipped"] += 1
    return res


def custom_list(scope: str):
    with _lock, _session() as c:
        rows = c.execute("SELECT * FROM custom_links WHERE scope=? ORDER BY id", (scope,)).fetchall()
        return [dict(r) for r in rows]


def custom_get(link_id: int):
    with _lock, _session() as c:
        row = c.execute("SELECT * FROM custom_links WHERE id=?", (link_id,)).fetchone()
        return dict(row) if row else None


def custom_delete(link_id: int):
    """Siler ve silinen satırı döndürür (yoksa None)."""
    with _lock, _session() as c:
        row = c.execute("SELECT * FROM custom_links WHERE id=?", (link_id,)).fetchone()
        if row:
            c.execute("DELETE FROM custom_links WHERE id=?", (link_id,))
        return dict(row) if row else None


def custom_update(link_id: int, it: dict) -> bool:
    """Tek kodu yeni kodla değiştirir. Aynı kapsamda zaten varsa ValueError."""
    with _lock, _session() as c:
        row = c.execute("SELECT scope FROM custom_links WHERE id=?", (link_id,)).fetchone()
        if not row:
            return False
        try:
            c.execute("UPDATE custom_links SET link=?, remark=?, proto=?, label=?, endpoint=?, name_key=? WHERE id=?",
                      (it["link"], it.get("remark", ""), it.get("proto", ""), it.get("label", ""),
                       it.get("endpoint", ""), it.get("key", ""), link_id))
        except sqlite3.IntegrityError:
            raise ValueError("duplicate")
        return True


def custom_clear(scope: str) -> int:
    with _lock, _session() as c:
        return c.execute("DELETE FROM custom_links WHERE scope=?", (scope,)).rowcount


def custom_rename_scope(old: str, new: str):
    """Kullanıcı adı değişince onun kodlarını yeni ada taşır."""
    with _lock, _session() as c:
        c.execute("UPDATE OR IGNORE custom_links SET scope=? WHERE scope=?", (new, old))
        c.execute("DELETE FROM custom_links WHERE scope=?", (old,))  # çakışıp kalanlar


def custom_map() -> dict:
    """{'*': [link,...], 'ali': [link,...]} — sync sırasında bir kez okunur."""
    out = {}
    with _lock, _session() as c:
        for r in c.execute("SELECT scope, link FROM custom_links ORDER BY id").fetchall():
            out.setdefault(r["scope"], []).append(r["link"])
    return out


def custom_stats() -> dict:
    with _lock, _session() as c:
        g = c.execute("SELECT COUNT(*) n FROM custom_links WHERE scope='*'").fetchone()["n"]
        u = c.execute("SELECT COUNT(*) n, COUNT(DISTINCT scope) k FROM custom_links WHERE scope<>'*'").fetchone()
        return {"global": g, "user_links": u["n"], "users": u["k"]}


def custom_count(scope: str) -> int:
    with _lock, _session() as c:
        return c.execute("SELECT COUNT(*) n FROM custom_links WHERE scope=?", (scope,)).fetchone()["n"]
