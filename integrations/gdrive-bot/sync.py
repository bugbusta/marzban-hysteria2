"""
Az güç, çok iş prensibi:
- Her tur Marzban'daki TÜM kullanıcı adlarını çeker (hafif istek).
- DB'de olmayan yeni kullanıcı varsa -> detay çek, Drive'a yükle, kaydet.
- DB'de olup Marzban'da artık olmayan -> Drive'dan sil, DB'den sil
  (ama Marzban boş/yarım döndüyse toplu silmeyi ENGELLEYEN güvenlik freni vardır ve silme için
  kullanıcının ARDIŞIK İKİ turda kayıp görünmesi gerekir).
- Var olan kullanıcı için detay çekilir, fingerprint (host/expire/limit) değiştiyse
  SADECE O ZAMAN Drive dosyası güncellenir.
- Drive dosyası bulunamazsa (404) sync DURMAZ: dosya yeniden oluşturulur, DB satırı güncellenir.
- Tek bir kullanıcıda hata olursa diğerleri devam eder (hata sonunda raporlanır).
- Aynı anda iki TAM senkron çalışmasın diye _run_lock vardır; her kullanıcının kendi kilidi de
  olduğu için uzun bir senkron sürerken tek kullanıcı işlemleri (🔄 Täzele, detay açma) beklemez.
- Goşmaça kodlar (db.custom_links) Marzban linklerinin arkasına eklenir ve fingerprint'e dahildir:
  kod eklenir/silinir/değişirse ilgili kullanıcıların Drive dosyası otomatik güncellenir.

Panel entegrasyonu (Marzban'da "Google API" bölümü varsa; yoksa eski davranış aynen sürer):
- Kullanıcılar panel KİMLİĞİ (id) ile takip edilir: kullanıcı panelde/botta/API'den yeniden adlandırılınca Drive dosyası ve
  LİNKİ aynı kalır (dosya adı güncellenir); eskiden bu "biri silindi, biri eklendi" gibi görünürdü.
- "Happ satırlarını ekle" açıksa, Happ penceresindeki ayarlar (#providerid, direktifler, başlık, duyuru, destek linki,
  güncelleme aralığı) Drive dosyasının en üstüne yazılır; Happ ayarı değişince dosyalar otomatik yenilenir.
- Drive eşlemesi panele de yansıtılır (ayna): data.db kaybolursa panelden geri kurulur.

Gözegçilik (watch): seçilen bir kullanıcının LINK içeriği değişirse run_sync(force=True) ile
HEPSİ yenilenir (fetch_watch_signature).
"""
import asyncio
import datetime
import functools
import glob
import hashlib
import logging
import os
import secrets
import sqlite3
import sys
import urllib.request
import config
import rbac
from marzban_api import MarzbanError, MarzbanClient, MarzbanNotFound
import gdrive_api
from gdrive_api import GDrive

_REAL_GDRIVE = GDrive
import db
import recover_links
import membudget

log = logging.getLogger("sync")

_run_lock = asyncio.Lock()      # run_sync / repair_drive aynı anda çalışmaz
_user_locks: dict = {}          # kullanıcı başına kilit (aynı kullanıcıya çift Drive yüklemesini önler)
MAX_ERR_LINES = 5
MISSING_CONFIRM = 2             # silmeden önce kaç ardışık turda "Marzban'da yok" görünmeli


def _ulock(uname: str) -> asyncio.Lock:
    lk = _user_locks.get(uname)
    if lk is None:
        lk = _user_locks[uname] = asyncio.Lock()
    return lk


def custom_extras(cfg: dict, cmap: dict, uname: str, status) -> list:
    """Bu kullanıcıya eklenecek goşmaça kodlar: önce global ('*'), sonra kullanıcıya özel.
    Varsayılan: sadece işjeň/saklanan kullanıcılara verilir (öçürilen/möhleti gutaran
    kullanıcı goşmaça kodla erişmeye devam etmesin); ayarlardan değiştirilebilir."""
    if status not in (None, "active", "on_hold") and not cfg.get("custom_include_inactive"):
        return []
    out, seen = [], set()
    for l in list(cmap.get("*", [])) + list(cmap.get(uname, [])):
        if l not in seen:
            seen.add(l)
            out.append(l)
    return out


def is_auth_error(e: Exception) -> bool:
    return "invalid_grant" in str(e) or e.__class__.__name__ == "RefreshError"


class LinkLocked(RuntimeError):
    """Dağıtılmış linklerin değişmesine yol açacak işlem engellendi."""


LOCK_MSG = "🔒 Link kilidi: hiçbir link değişmedi. Eski Google hesabını/OAuth istemcisini yeniden bağlayın."
MAX_AUTO_RECREATE = 2           # onarım düğmesi en çok bu kadar gerçekten silinmiş dosyayı yeniden açar


async def _assert_same_account(gd) -> None:
    """Yazmadan önce: kayıtlı dosyalardan en az biri görünmeli; yoksa yanlış hesap/istemci bağlıdır."""
    rows = db.all_rows()
    if not rows:
        return
    step = max(1, len(rows) // 5)
    for row in rows[::step][:5]:
        if await asyncio.to_thread(gd.ensure_live, row["drive_file_id"]):
            return
    index = await _drive_index(gd)      # örnekler yoksa bile: listede bize ait tek dosya varsa hesap doğrudur
    if index and any(index.live(r["drive_file_id"]) or index.by_name.get(f"{r['username']}.txt") for r in rows):
        return
    raise LinkLocked(LOCK_MSG)


def _short(e: Exception, n: int = 160) -> str:
    t = " ".join(str(e).split())
    return t if len(t) <= n else t[: n - 1] + "…"


async def _make_gdrive(cfg: dict) -> GDrive:
    # from_config ağ isteği yapar (token yenileme); event loop'u bloklamasın
    if GDrive is not _REAL_GDRIVE:                       # testlerde sahte Drive
        return await asyncio.to_thread(GDrive.from_config, cfg)
    try:
        return await asyncio.to_thread(gdrive_api.cached, cfg)
    except Exception:
        gdrive_api.drop_cache()                          # bozuk oturumu bırak; sonraki tur temiz kurar
        raise


def _mz(cfg: dict) -> MarzbanClient:
    return MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"), cfg.get("marzban_password"))


def _fingerprint(detail: dict, extras, header) -> str:
    fp = MarzbanClient.user_fingerprint(detail)
    if extras:  # goşmaça kod yoksa fingerprint ESKİSİYLE aynı kalır (güncellemede toplu yeniden yazma olmaz)
        fp += "::C:" + hashlib.sha1("\n".join(extras).encode("utf-8")).hexdigest()
    if header:  # Happ satırı yoksa fingerprint ESKİSİYLE aynı kalır
        look = [h for h in header if not h.startswith("#subscription-userinfo")]
        fp += "::H:" + hashlib.sha1("\n".join(look).encode("utf-8")).hexdigest()
        usage = [h for h in header if h.startswith("#subscription-userinfo")]
        if usage:
            fp += "::U:" + usage[0]
    return fp


# ---------------------------------------------------------------- panel bağlamı (kimlikler + Happ satırları)

async def panel_ctx(cfg: dict, mz: MarzbanClient) -> dict:
    """Panelde Google API bölümü varsa kimlik haritasını ve (açıksa) Happ satırlarını getirir.
    Panel eski/uyumsuzsa ya da hata verirse linked=False döner ve bot ESKİ davranışla çalışır."""
    ctx = {"linked": False, "id_by_name": {}, "name_by_id": {}, "happ": {}}
    try:
        if not await mz.capabilities():
            return ctx
        index = await mz.users_index()
        ctx["id_by_name"] = {r["username"]: r["id"] for r in index}
        ctx["name_by_id"] = {r["id"]: r["username"] for r in index}
        ctx["created"] = {r["id"]: r.get("created_at") for r in index}
        ctx["linked"] = True
        ctx["happ"] = (await mz.happ_lines_all()).get("users") or {}     # panel hangi satırların yazılacağına kendisi karar verir
    except Exception as e:
        # Happ satırları olmadan yazmak herkesin ayarını SİLERDİ: bu tur hiçbir dosyaya dokunulmaz
        raise MarzbanError(f"Panel ayarları alınamadı, dosyalara dokunulmadı: {_short(e)}") from e
    return ctx


async def apply_renames(gd: GDrive, ctx: dict) -> int:
    """Panelde yeniden adlandırılan kullanıcıların satırını/dosya adını taşır; LİNK DEĞİŞMEZ.
    Kimliği bilinmeyen eski satırlara kimlik atar (ilk entegrasyonda otomatik)."""
    if not ctx["linked"]:
        return 0
    n = 0
    for row in db.all_rows():
        uname, mid = row["username"], row.get("marzban_id")
        cur = ctx["name_by_id"].get(mid) if mid is not None else None
        born = (ctx.get("created") or {}).get(mid)
        known = db.meta_get(f"born_{mid}") if mid is not None else None
        if born and ctx["id_by_name"].get(uname) == mid:
            if known != born:
                db.meta_set(f"born_{mid}", born)
        elif born and known and known != born:
            # SQLite son silinen kimliği yeniden kullanır: bu bir ad değişikliği değil, BAŞKA bir kullanıcı
            cur = None
        elif born and not known:
            db.meta_set(f"born_{mid}", born)
        if cur and cur != uname and uname not in ctx["id_by_name"]:
            async with _ulock(uname):
                if db.rename_row(uname, cur):
                    try:
                        await asyncio.to_thread(gd.rename_file, row["drive_file_id"], f"{cur}.txt")
                    except Exception as e:
                        if is_auth_error(e):
                            raise
                        log.warning("Drive dosya adı güncellenemedi (%s -> %s): %s", uname, cur, e)
                    log.info("Yeniden adlandırma algılandı: %s -> %s (link korundu)", uname, cur)
                    n += 1
        elif mid is None and uname in ctx["id_by_name"]:
            db.set_marzban_id(uname, ctx["id_by_name"][uname])
    return n


async def push_mirror(mz: MarzbanClient) -> None:
    """Drive eşlemesini ve goşmaça kodları panele yansıtır (değişmediyse istek yapmaz). Hata sync'i bozmaz."""
    try:
        for kind, items in (("drive_link", db.mirror_drive_items()), ("custom_link", db.mirror_custom_items())):
            dig = db.mirror_digest(items)
            if db.meta_get(f"mirror_{kind}") == dig:
                continue
            if items:
                await mz.mirror_put(kind, items, replace=True)
            else:   # boş liste "hepsini sil" demek değildir (panel reddeder): kalanları tek tek sil
                for it in await mz.mirror_get(kind):
                    await mz.mirror_delete(kind, it["key"])
            db.meta_set(f"mirror_{kind}", dig)
    except Exception as e:
        log.warning("Panel aynası güncellenemedi (sonraki turda tekrar denenir): %s", e)


async def restore_if_empty(cfg: dict) -> dict | None:
    """Yerel data.db boşsa ve panelde ayna varsa Drive eşlemesini panelden geri kurar (veri kaybı → yeni linkler olmasın)."""
    db.init()
    if db.db_stats()["subscriptions"] > 0:
        return None
    mz = _mz(cfg)
    try:
        if not await mz.capabilities():
            return None
        drive_items = await mz.mirror_get("drive_link")
        if not drive_items:
            return None
        custom_items = await mz.mirror_get("custom_link")
        index = await mz.users_index()
    except Exception as e:
        log.warning("Panel aynası okunamadı: %s", e)
        return None
    res = db.restore_from_mirror(drive_items, custom_items, {r["id"]: r["username"] for r in index},
                                 cfg.get("google_api_key") or "")
    log.warning("data.db boştu: panel aynasından geri kuruldu: %s", res)
    return res


# ---------------------------------------------------------------- tek kullanıcı

LEASE_ALIVE_MIN = 60
HEARTBEAT_MIN = 15


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


def _parse_time(v):
    try:
        return datetime.datetime.fromisoformat((v or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def install_id() -> str:
    """Bu kurulumun kalıcı kimliği: data.db ile yedeklenir, yani taşınan/geri yüklenen kurulum AYNI kurulumdur."""
    v = db.meta_get("install_id")
    if not v:
        v = secrets.token_hex(8)
        db.meta_set("install_id", v)
    return v


async def _announce(gd, index) -> None:
    """Diğer kurulumlara "buradayım" der (en çok HEARTBEAT_MIN dakikada bir istek)."""
    if index is None or not hasattr(gd, "heartbeat"):
        return
    name = GDrive.LEASE + install_id()
    mine = next(((fid, m) for fid, m in index.files.items() if m["name"] == name and not m["trashed"]), None)
    at = _parse_time(mine[1].get("modified")) if mine else None
    if at and (_utcnow() - at).total_seconds() < HEARTBEAT_MIN * 60:
        return
    try:
        await asyncio.to_thread(gd.heartbeat, mine[0] if mine else None)
    except Exception as e:
        if is_auth_error(e):
            raise
        log.warning("Kurulum işareti yazılamadı: %s", _short(e))


class DriveIndex:
    """Tur başında alınan Drive dosya listesi: var mı, içeriği ne, aynı adlı başka dosya var mı."""

    def __init__(self, files: dict):
        self.files = files
        self._alive = None
        self.marks_left = 150           # tur başına en çok bu kadar "yalnızca işaretle" isteği
        self.by_name: dict = {}
        for fid, m in sorted(files.items(), key=lambda kv: (kv[1]["created"], kv[0])):
            if not m["trashed"]:
                self.by_name.setdefault(m["name"], []).append(fid)

    def _alive_installs(self) -> set:
        """Son LEASE_ALIVE_MIN dakikada çalıştığını bildiren DİĞER kurulumlar."""
        if self._alive is None:
            prefix, now, self._alive = GDrive.LEASE if hasattr(GDrive, "LEASE") else ".marzban-install-", _utcnow(), set()
            for m in self.files.values():
                name = m.get("name") or ""
                if name.startswith(prefix) and not m["trashed"] and name[len(prefix):] != install_id():
                    at = _parse_time(m.get("modified"))
                    if at and (now - at).total_seconds() < LEASE_ALIVE_MIN * 60:
                        self._alive.add(name[len(prefix):])
        return self._alive

    def foreign(self, fid: str) -> bool:
        """Dosya ŞU AN çalışan başka bir kuruluma mı ait? (Eski kurulum kapalıysa dosyaları devralınır: link aynı kalır.)"""
        owner = (self.files.get(fid) or {}).get("owner")
        return bool(owner and owner != install_id() and owner in self._alive_installs())

    def unmarked(self, fid: str) -> bool:
        m = self.files.get(fid)
        return bool(m and "owner" in m and m["owner"] != install_id())

    def live(self, fid: str) -> bool:
        m = self.files.get(fid)
        return bool(m and not m["trashed"])

    def same(self, fid: str, content: bytes) -> bool:
        return self.live(fid) and self.files[fid]["md5"] == hashlib.md5(content).hexdigest()

    def named(self, uname: str) -> list:
        """Bu kullanıcının adını taşıyan ve BAŞKASINA ait olmayan dosyalar (en eski önce)."""
        return [i for i in self.by_name.get(f"{uname}.txt", []) if not self.foreign(i) and not (db.owners_of(i) - {uname})]


async def _drive_index(gd) -> DriveIndex | None:
    if not hasattr(gd, "list_files"):
        return None
    try:
        index = DriveIndex(await asyncio.to_thread(gd.list_files))
    except Exception as e:
        if is_auth_error(e):
            raise
        log.warning("Drive listesi alınamadı, dosyalar tek tek denetlenecek: %s", _short(e))
        return None
    gd.install_id = install_id()
    await _announce(gd, index)
    return index


async def _exists(gd, index, fid: str) -> bool:
    """Listede varsa istek yapmaz; yoksa/çöpteyse Drive'a ayrıca sorar (çöpten geri alır)."""
    return bool(index and index.live(fid)) or await asyncio.to_thread(gd.ensure_live, fid)


async def _sync_one(gd: GDrive, api_key: str, uname: str, detail: dict,
                    existing_row: dict | None, force: bool = False, extras: list | None = None,
                    header: list | None = None, marzban_id: int | None = None, index=None) -> str:
    """Tek kullanıcı için Drive/DB güncellemesi.
    Döner: 'added' | 'updated' | 'recreated' | 'refreshed' | 'unchanged'
      recreated -> Drive'da dosya yoktu (404), yeniden oluşturuldu (LİNK DEĞİŞTİ)
      refreshed -> force modunda içerik aynıydı ama Drive'a yeniden yazıldı"""
    fingerprint = _fingerprint(detail, extras, header)
    content = MarzbanClient.build_subscription_content(detail, extras, header)
    content_hash = GDrive.hash_content(content)
    filename = f"{uname}.txt"
    expire, status = detail.get("expire"), detail.get("status")

    named = index.named(uname) if index else []
    for fid in named:           # aynı adlı her dosya eski bir linktir: geçmişe al, güncel kalsın
        db.history_add(uname, fid)

    if existing_row is None:
        file_id = None
        olds = list(dict.fromkeys([*db.history_ids(uname), *named]))    # eski linki/dosyayı kullan (yeni link açma)
        if olds and index is None and hasattr(gd, "list_files"):
            raise RuntimeError("Drive listesi okunamadı; eski link doğrulanamadan yazılmadı (sonraki turda denenecek)")
        for old_id in olds:
            if index and index.foreign(old_id):
                continue                        # çalışan başka bir panelin dosyası: ona dokunma, kendi dosyanı aç
            if await _exists(gd, index, old_id):
                if not (index and index.same(old_id, content)):
                    await asyncio.to_thread(gd.update_content, old_id, content)
                file_id = old_id
                break
        if file_id is None:
            file_id = await asyncio.to_thread(gd.upload_new, filename, content)
        link = db.media_link(file_id, api_key)
        db.upsert(uname, file_id, content_hash, link, expire=expire, status=status, fingerprint=fingerprint,
                  marzban_id=marzban_id)
        return "added"

    old_fp = existing_row.get("fingerprint") or ""
    changed = old_fp != fingerprint
    file_id = existing_row["drive_file_id"]
    link = existing_row.get("media_link") or db.media_link(file_id, api_key)

    if index and index.foreign(file_id):
        raise LinkLocked(f"LİNK KİLİDİ: {uname} dosyasını çalışan BAŞKA bir panel yönetiyor; dokunulmadı. "
                         f"Diğer paneli kapatın: {LEASE_ALIVE_MIN} dk sonra bu panel aynı linkleri devralır")

    adopted = False
    if index and not index.live(file_id) and not await asyncio.to_thread(gd.ensure_live, file_id):
        other = next((i for i in named if i != file_id and index.live(i)), None)
        if other is None:
            raise LinkLocked(f"LİNK KİLİDİ: {uname} dosyası Drive'da yok; link değiştirilmedi (Drive onarımını kullanın)")
        file_id, link, adopted = other, db.media_link(other, api_key), True     # var olan dosyayı sahiplen

    if index and index.live(file_id):
        need_write = force or not index.same(file_id, content)          # Drive'daki GERÇEK içerikle karşılaştır
    else:
        need_write = force or (changed and existing_row.get("content_hash") != content_hash)

    recreated = False
    if need_write:
        # Otomatik senkron ASLA yeni dosya (= yeni link) açmaz
        if not await _exists(gd, index, file_id):
            raise LinkLocked(f"LİNK KİLİDİ: {uname} dosyası Drive'da yok; link değiştirilmedi (Drive onarımını kullanın)")
        file_id, recreated = await asyncio.to_thread(gd.update_or_create, file_id, filename, content)
        if recreated:
            link = db.media_link(file_id, api_key)

    if not need_write and index and index.marks_left > 0 and index.unmarked(file_id) and hasattr(gd, "mark"):
        index.marks_left -= 1
        await asyncio.to_thread(gd.mark, file_id)

    if not (need_write or changed or adopted):
        if marzban_id is not None and existing_row.get("marzban_id") != marzban_id:
            db.set_marzban_id(uname, marzban_id)
        return "unchanged"
    db.upsert(uname, file_id, content_hash, link, expire=expire, status=status, fingerprint=fingerprint,
              marzban_id=marzban_id)

    if recreated:
        return "recreated"
    if adopted:
        return "recovered"
    if force:
        return "updated" if changed else "refreshed"
    if not need_write:
        return "unchanged"                   # yalnızca iç imza değişti, dosya aynı: "güncellendi" sayılmaz
    if not changed:
        return "repaired"                    # Drive'daki içerik bozuk/eskiydi
    if "::U:" in fingerprint and "::U:" in old_fp and old_fp.split("::U:")[0] == fingerprint.split("::U:")[0]:
        return "usage"                       # yalnızca trafik sayacı satırı
    return "updated"


RETIRED_CONTENT = b"#profile-title: Inactive\n"


async def _sync_aliases(gd: GDrive, uname: str, detail: dict, extras, header, force: bool = False,
                        index=None) -> None:
    """Kullanıcının daha önce aldığı TÜM linkler güncel içeriği gösterir."""
    row = db.get(uname)
    if not row:
        return
    olds = [i for i in db.history_ids(uname) if i != row["drive_file_id"]]
    if not olds:
        return
    content = MarzbanClient.build_subscription_content(detail, extras, header)
    digest = GDrive.hash_content(content)
    for fid in olds:
        if index and index.foreign(fid):
            continue
        if index and index.live(fid):
            if not force and index.same(fid, content):
                continue
        elif not force and db.meta_get(f"alias_{fid}") in (digest, "gone"):
            continue
        try:
            if await asyncio.to_thread(gd.ensure_live, fid):
                await asyncio.to_thread(gd.update_content, fid, content)
                db.meta_set(f"alias_{fid}", digest)
            else:
                db.meta_set(f"alias_{fid}", "gone")
        except Exception as e:
            if is_auth_error(e):
                raise
            log.warning("Eski link güncellenemedi (%s): %s", uname, _short(e))


async def _retire(gd: GDrive, uname: str, row: dict, index=None) -> None:
    """Silinen kullanıcı: dosya ASLA silinmez, içi boşaltılır (geri gelirse aynı link çalışır)."""
    if index is None:
        index = await _drive_index(gd)
    for fid in dict.fromkeys([row["drive_file_id"], *db.history_ids(uname)]):
        if index and index.foreign(fid):
            continue
        if await asyncio.to_thread(gd.ensure_live, fid):
            await asyncio.to_thread(gd.update_content, fid, RETIRED_CONTENT)
            db.meta_set(f"alias_{fid}", "retired")


_mirror_merged = {"done": False}


async def _merge_mirror_once(cfg: dict, mz: MarzbanClient, ctx: dict) -> None:
    if _mirror_merged["done"] or not ctx["linked"]:
        return
    try:
        n = db.merge_from_mirror(await mz.mirror_get("drive_link"), ctx["name_by_id"], cfg["google_api_key"])
    except Exception as e:      # ayna okunamadıysa ÜSTÜNE YAZMA: bu tur push yapılmaz
        log.warning("Panel aynası okunamadı: %s", e)
        ctx["mirror_unsafe"] = True
        return
    _mirror_merged["done"] = True
    if n:
        log.warning("data.db panel aynasıyla birleştirildi: %d kayıt düzeltildi", n)


def _header_of(happ: dict, uname: str):
    """Panel bu kullanıcı için satır üretemediyse (None) dosyasına dokunulmaz."""
    if uname in happ and happ[uname] is None:
        raise MarzbanError("panel bu kullanıcının Happ satırlarını üretemedi")
    return happ.get(uname)


async def run_sync(cfg: dict, force: bool = False) -> dict:
    zero = {"added": 0, "updated": 0, "removed": 0, "recreated": 0, "refreshed": 0, "usage": 0, "repaired": 0, "recovered": 0}
    if not cfg.get("enabled", True):
        # panelden "Google API" kapatıldı: Drive'a hiçbir şey yazılmaz/silinmez
        return {**zero, "renamed": 0, "pending_removal": 0, "failed": 0, "errors": [], "removal_skipped": 0,
                "total_in_marzban": 0, "paused": True}
    async with _run_lock:
        seen_at_start = config.load().get("drive_refresh_seen")
        db.init()
        try:
            await asyncio.to_thread(db.backup)  # en çok 6 saatte bir otomatik yedek
        except Exception as e:
            log.warning("DB yedeği alınamadı: %s", e)
        n_old = await asyncio.to_thread(recover_links.import_all)
        if n_old:
            log.info("Eski linkler tanındı: %d", n_old)

        mz = _mz(cfg)
        gd = await _make_gdrive(cfg)
        await _assert_same_account(gd)
        api_key = cfg["google_api_key"]
        cmap = db.custom_map()

        marzban_users = await mz.load_users_spooled()      # büyükse diske taşınır (RAM bütçesi)
        marzban_usernames = marzban_users.usernames()
        ctx = await panel_ctx(cfg, mz)
        await _merge_mirror_once(cfg, mz, ctx)
        index = await _drive_index(gd)
        renamed = await apply_renames(gd, ctx)
        existing_names = [row["username"] for row in db.all_rows()]

        c = dict(zero)
        errors, ok_count = [], 0

        # ---- silinenler (güvenlik frenli + ardışık iki tur doğrulaması) ----
        db.clear_missing([u for u in existing_names if u in marzban_usernames])
        to_remove = [u for u in existing_names if u not in marzban_usernames]
        removal_skipped = 0
        if to_remove and (
            not marzban_usernames
            or (len(to_remove) > 5 and len(to_remove) > len(existing_names) * 0.5)
        ):
            log.warning("Toplu silme engellendi: %d/%d kullanıcı Marzban listesinde yok görünüyor.",
                        len(to_remove), len(existing_names))
            removal_skipped = len(to_remove)
            to_remove = []
        pending_removal = 0
        confirmed = []
        for uname in to_remove:
            if db.bump_missing(uname) >= MISSING_CONFIRM:
                confirmed.append(uname)
            else:
                pending_removal += 1
        for uname in confirmed:
            async with _ulock(uname):
                row = db.get(uname)
                if not row:
                    continue
                try:
                    await _retire(gd, uname, row, index)
                except Exception as e:
                    if is_auth_error(e):
                        raise
                    errors.append(f"{uname}: {_short(e)}")
                    continue
                if row.get("marzban_id") is not None:
                    db.meta_del(f"born_{row['marzban_id']}")
                db.delete(uname)
                db.custom_clear(uname)  # kullanıcı gitti, ona özel kodlar da gitsin
                c["removed"] += 1

        # ---- eklenen / güncellenen ----
        for n_done, u in enumerate(marzban_users):
            uname = u["username"]
            if n_done % 200 == 199 and membudget.pressure() >= 1:
                membudget.relieve()
                await asyncio.sleep(0.2 if membudget.pressure() == 1 else 1.0)    # baskı varken yavaşla, nefes aldır
            try:
                async with _ulock(uname):
                    # liste yanıtı zaten links/status/expire/limit içerir: kullanıcı başına ek istek (N+1) YOK
                    detail = u if (u.get("links") is not None and "status" in u) else await mz.get_user(uname)
                    extras = custom_extras(cfg, cmap, uname, detail.get("status"))
                    # satır kilit İÇİNDE taze okunur (tek-kullanıcı işlemi araya girmiş olabilir)
                    outcome = await _sync_one(gd, api_key, uname, detail, db.get(uname),
                                              force=force, extras=extras, header=_header_of(ctx["happ"], uname),
                                              marzban_id=ctx["id_by_name"].get(uname), index=index)
                    await _sync_aliases(gd, uname, detail, extras, _header_of(ctx["happ"], uname), force, index)
            except Exception as e:
                if is_auth_error(e):
                    raise
                log.warning("Kullanıcı senkron hatası %s: %s", uname, e)
                errors.append(f"{uname}: {_short(e)}")
                if len(errors) >= 5 and ok_count == 0:
                    raise  # hepsi patlıyor: sorun kullanıcıda değil bağlantıda/ayarda
                continue
            ok_count += 1
            if outcome in c:
                c[outcome] += 1

        if ctx["linked"] and not ctx.get("mirror_unsafe"):
            await push_mirror(mz)
        now_cfg = config.load()     # yenileme isteği: başarıyla uygulanınca (hata varsa en çok 3 deneme) kapanır
        if now_cfg.get("refresh_pending") and now_cfg.get("drive_refresh_seen") == seen_at_start:
            tries = int(now_cfg.get("refresh_tries") or 0) + 1
            done = not errors or tries >= 3
            config.update(refresh_pending=not done, refresh_tries=0 if done else tries)
        total_in_marzban = len(marzban_users)
        marzban_users.close()

        return {
            **c,
            "renamed": renamed,
            "pending_removal": pending_removal,
            "failed": len(errors),
            "errors": errors[:MAX_ERR_LINES],
            "removal_skipped": removal_skipped,
            "total_in_marzban": total_in_marzban,
        }


async def _single_header(cfg: dict, mz: MarzbanClient, username: str):
    """Tek kullanıcı için Happ satırları (özellik kapalıysa / panel uygun değilse None)."""
    try:
        if not await mz.capabilities():
            return None
        return await mz.happ_lines(username) or None
    except MarzbanNotFound:
        return None
    except Exception as e:
        raise MarzbanError(f"Happ satırları alınamadı, dosyaya dokunulmadı: {_short(e)}") from e


async def sync_single(cfg: dict, username: str, force: bool = False):
    """Tek bir kullanıcıyı Marzban'dan çekip Drive/DB kaydını günceller.
    Marzban'da kullanıcı bulunamazsa MarzbanNotFound fırlatır."""
    db.init()
    mz = _mz(cfg)
    gd = await _make_gdrive(cfg)
    await _assert_same_account(gd)
    index = await _drive_index(gd)
    async with _ulock(username):
        detail = await mz.get_user(username)
        extras = custom_extras(cfg, db.custom_map(), username, detail.get("status"))
        header = await _single_header(cfg, mz, username)
        await _sync_one(gd, cfg["google_api_key"], username, detail, db.get(username),
                        force=force, extras=extras, header=header, index=index)
        await _sync_aliases(gd, username, detail, extras, header, index=index)
        return db.get(username)


async def _sync_users_locked(cfg: dict, usernames, force: bool = False) -> dict:
    """Verilen kullanıcıları (goşmaça kod değişince) güncelle. run_sync ile aynı sonuç şekli."""
    db.init()
    mz = _mz(cfg)
    gd = await _make_gdrive(cfg)
    await _assert_same_account(gd)
    api_key = cfg["google_api_key"]
    cmap = db.custom_map()
    happ = {}
    if await mz.capabilities():
        happ = (await mz.happ_lines_all()).get("users") or {}
    c = {"added": 0, "updated": 0, "removed": 0, "recreated": 0, "refreshed": 0, "usage": 0, "repaired": 0, "recovered": 0}
    index = await _drive_index(gd)
    errors, missing = [], 0
    for uname in usernames:
        try:
            async with _ulock(uname):
                detail = await mz.get_user(uname)
                extras = custom_extras(cfg, cmap, uname, detail.get("status"))
                outcome = await _sync_one(gd, api_key, uname, detail, db.get(uname), force=force, extras=extras,
                                          header=_header_of(happ, uname), index=index)
                await _sync_aliases(gd, uname, detail, extras, _header_of(happ, uname), index=index)
        except MarzbanNotFound:
            missing += 1
            continue
        except Exception as e:
            if is_auth_error(e):
                raise
            errors.append(f"{uname}: {_short(e)}")
            continue
        if outcome in c:
            c[outcome] += 1
    if errors:          # kalanlar 5 dakika içinde tam turda yeniden denenir
        config.update(refresh_pending=True, refresh_tries=0)
    return {**c, "failed": len(errors), "errors": errors[:MAX_ERR_LINES], "removal_skipped": 0,
            "total_in_marzban": len(usernames), "missing": missing}


async def sync_users(cfg: dict, usernames, force: bool = False) -> dict:
    """Tam turla aynı kilit: eski anlık görüntü yeni ayarın üstüne yazamaz."""
    async with _run_lock:
        return await _sync_users_locked(cfg, usernames, force)


async def apply_custom(cfg: dict, scopes) -> dict:
    """Goşmaça kodlar değişti -> etkilenenleri güncelle. '*' varsa herkes (run_sync, sadece
    farklı olanların Drive dosyası yazılır), yoksa sadece adı geçen kullanıcılar."""
    scopes = list(scopes)
    if "*" in scopes:
        return await run_sync(cfg)
    return await sync_users(cfg, scopes)


def _rank(qn: str, uname: str) -> int:
    n = db.normalize(uname)
    if n == qn:
        return 0
    if n.startswith(qn):
        return 1
    return 2


async def live_search(cfg: dict, query: str) -> dict:
    """Arama HER ZAMAN Marzban'a sorulur (yerel DB'ye değil). Sonuç sırası:
    tam eşleşme -> öneki eşleşen -> içinde geçen. DB'ye YAZMAZ, Drive'a dokunmaz
    (Drive dosyası, kullanıcı detayı açılınca sync_single ile oluşturulur).
    Marzban'a ulaşılamazsa yerel DB'den (uyarıyla) cevap verir.
    Döner: {"rows": [...], "source": "marzban"|"local", "error": Exception|None}
    Her satırda: username, last_seen_status, last_seen_expire, in_db, exact."""
    qn = db.normalize(query)
    if not qn:
        return {"rows": [], "source": "marzban", "error": None}

    try:
        users = await _mz(cfg).list_users()
    except Exception as e:
        log.warning("Canlı arama: Marzban'a ulaşılamadı, yerel DB kullanılıyor: %s", e)
        rows = db.search(query)
        for r in rows:
            r["in_db"] = True
            r["exact"] = _rank(qn, r["username"]) == 0
        rows.sort(key=lambda r: (_rank(qn, r["username"]), r["username"].lower()))
        return {"rows": rows, "source": "local", "error": e}

    local = {r["username"]: r for r in db.all_rows()}
    matched = [u for u in users if qn in db.normalize(u["username"])]
    matched.sort(key=lambda u: (_rank(qn, u["username"]), u["username"].lower()))

    rows = []
    for u in matched:
        uname = u["username"]
        base = dict(local[uname]) if uname in local else {
            "username": uname, "drive_file_id": None, "media_link": None, "updated_at": None,
        }
        base["last_seen_status"] = u.get("status")     # taze bilgi (sadece görüntü için, DB'ye yazılmaz)
        base["last_seen_expire"] = u.get("expire")
        base["in_db"] = uname in local
        base["exact"] = _rank(qn, uname) == 0
        rows.append(base)
    return {"rows": rows, "source": "marzban", "error": None}


async def repair_drive(cfg: dict, allow_new_links: bool = False) -> dict:
    """DB'deki her kayıt için Drive dosyası gerçekten var mı diye bakar; olmayanları
    (404 / çöp kutusu) Marzban'daki güncel içerikle (goşmaça kodlar dahil) YENİDEN oluşturur
    ve DB'yi günceller. Marzban'da artık olmayan kullanıcıların kaydına DOKUNMAZ."""
    async with _run_lock:
        db.init()
        await asyncio.to_thread(db.backup, 0, 20, True)  # işlemden önce zorunlu yedek
        mz = _mz(cfg)
        gd = await _make_gdrive(cfg)
        if not allow_new_links:
            await _assert_same_account(gd)
            gone = 0
            for row in db.all_rows():
                gone += not await asyncio.to_thread(gd.ensure_live, row["drive_file_id"])
            if gone > MAX_AUTO_RECREATE:
                raise LinkLocked(f"{LOCK_MSG} (görünmeyen dosya: {gone})")
        api_key = cfg["google_api_key"]
        cmap = db.custom_map()
        names = {u["username"] for u in await mz.list_users()}
        ctx = await panel_ctx(cfg, mz)
        await apply_renames(gd, ctx)
        names = {u["username"] for u in await mz.list_users()} if ctx["linked"] else names

        res = {"checked": 0, "missing": 0, "recreated": 0, "not_in_marzban": 0, "failed": 0, "errors": []}
        for row in db.all_rows():
            uname = row["username"]
            if uname not in names:
                res["not_in_marzban"] += 1
                continue
            res["checked"] += 1
            try:
                async with _ulock(uname):
                    row = db.get(uname) or row
                    if await asyncio.to_thread(gd.ensure_live, row["drive_file_id"]):
                        continue      # var, ya da çöp kutusundan geri alındı: link DEĞİŞMEDİ
                    res["missing"] += 1
                    detail = await mz.get_user(uname)
                    extras = custom_extras(cfg, cmap, uname, detail.get("status"))
                    header = ctx["happ"].get(uname)
                    fp = _fingerprint(detail, extras, header)
                    content = MarzbanClient.build_subscription_content(detail, extras, header)
                    new_id = await asyncio.to_thread(gd.upload_new, f"{uname}.txt", content)
                    db.upsert(uname, new_id, GDrive.hash_content(content), db.media_link(new_id, api_key),
                              expire=detail.get("expire"), status=detail.get("status"), fingerprint=fp,
                              marzban_id=ctx["id_by_name"].get(uname))
                    res["recreated"] += 1
            except Exception as e:
                if is_auth_error(e):
                    raise
                res["failed"] += 1
                if len(res["errors"]) < MAX_ERR_LINES:
                    res["errors"].append(f"{uname}: {_short(e)}")
        if ctx["linked"]:
            await push_mirror(mz)
        return res


async def fetch_watch_signature(cfg: dict):
    """İzlenen kullanıcının link içeriği imzasını döndürür. Linki yoksa None
    (devre dışı/süresi dolmuş kullanıcıda linkler boşalabilir; bunu 'değişiklik' sayma).
    İzlenen kullanıcı yeniden adlandırıldıysa panel kimliğiyle yeni adı bulur ve takibi sürdürür."""
    username = cfg.get("watch_username")
    if not username:
        raise ValueError("Gözegçilik ulanyjysy saýlanmadyk")
    mz = _mz(cfg)
    try:
        detail = await mz.get_user(username)
    except MarzbanNotFound:
        wid = cfg.get("watch_user_id")
        if wid is None:
            raise
        new_name = None
        try:
            if await mz.capabilities():
                new_name = {r["id"]: r["username"] for r in await mz.users_index()}.get(wid)
        except Exception:
            pass
        if not new_name:
            raise
        import config as _cfg
        _cfg.update(watch_username=new_name)   # takip yeni ada taşındı
        detail = await mz.get_user(new_name)
    if not (detail.get("links") or []):
        return None
    return MarzbanClient.links_signature(detail)


# ---------------------------------------------------------------- eski linkleri geri getirme
def _old_candidates(extra_dbs) -> dict:
    """{('id', panel_id) | ('name', ad): [(dosya_id, link), ...]} — en eski kaynak önce."""
    sources = list(extra_dbs) + sorted(glob.glob(os.path.join(db.resolve_backup_dir(), "data-*.db"))) + [db.DB_PATH]
    out: dict = {}
    for path in sources:
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            queries = []
            if path == db.DB_PATH and "link_history" in tables:
                queries.append("SELECT * FROM link_history ORDER BY first_seen")
            if "subscriptions" in tables:
                queries.append("SELECT * FROM subscriptions")
            for q in queries:
                for r in map(dict, conn.execute(q)):
                    keys = [("name", r["username"])]
                    if r.get("marzban_id") is not None:
                        keys.append(("id", r["marzban_id"]))
                    for k in keys:
                        item = (r["drive_file_id"], r.get("media_link"))
                        if item not in out.setdefault(k, []):
                            out[k].append(item)
        finally:
            conn.close()
    return out


def _link_works(link: str) -> bool:
    try:
        with urllib.request.urlopen(urllib.request.Request(link, headers={"Range": "bytes=0-0"}), timeout=20) as r:
            return r.status in (200, 206)
    except Exception:
        return False


async def restore_old_links(cfg: dict, extra_dbs=(), apply: bool = False) -> dict:
    """Her kullanıcıya dağıtılmış EN ESKİ çalışan linki geri verir. apply=False yalnızca rapor üretir."""
    async with _run_lock:
        db.init()
        gd = await _make_gdrive(cfg)
        old = _old_candidates(extra_dbs)
        res = {"restored": [], "same": [], "not_found": [], "key_broken": []}
        plan = []
        for row in db.all_rows():
            name = row["username"]
            cands = list(old.get(("id", row.get("marzban_id")), []))
            cands += [c for c in old.get(("name", name), []) if c not in cands]
            for file_id, link in cands:
                if not link or not await asyncio.to_thread(gd.ensure_live, file_id):
                    continue
                if not await asyncio.to_thread(_link_works, link):
                    res["key_broken"].append(name)
                    continue
                if link == row.get("media_link"):
                    res["same"].append(name)
                else:
                    res["restored"].append(name)
                    plan.append((file_id, link, name))
                break
            else:
                res["not_found"].append(name)
        if apply and plan:
            await asyncio.to_thread(db.backup, 0, 1000, True)
            with db._lock, db._session() as c:
                c.executemany("UPDATE subscriptions SET drive_file_id=?, media_link=?, content_hash=NULL, "
                              "fingerprint=NULL WHERE username=?", plan)
            keys = [db.key_of(p[1]) for p in plan]
            db.meta_set("link_key", max(set(keys), key=keys.count))
        return res


# ---------------------------------------------------------------- RBAC servis katmanı
# Telegram kapısı + API koruması zaten var; burası bir işleyici yanlışlıkla toplu işlem çağırsa bile alt yöneticiyi durdurur.
# Yetki doğrulandıktan sonra iç işler (Happ/ayna/grup okumaları) aktörsüz "system" bağlamında çalışır.
def _guarded(fn, owner=False, users=None):
    @functools.wraps(fn)
    async def wrapper(*a, **k):
        if owner:
            rbac.require_owner(fn.__name__)
        elif users is not None:
            rbac.require_owns_all(users(a, k))
        with rbac.system():
            return await fn(*a, **k)
    return wrapper


def _arg(i, name):
    return lambda a, k: (k[name] if name in k else a[i])


run_sync = _guarded(run_sync, owner=True)
repair_drive = _guarded(repair_drive, owner=True)
restore_old_links = _guarded(restore_old_links, owner=True)
restore_if_empty = _guarded(restore_if_empty, owner=True)
fetch_watch_signature = _guarded(fetch_watch_signature, owner=True)
sync_single = _guarded(sync_single, users=lambda a, k: [k["username"] if "username" in k else a[1]])
sync_users = _guarded(sync_users, users=lambda a, k: list(k["usernames"] if "usernames" in k else a[1]))


_apply_custom_inner = apply_custom


async def apply_custom(cfg: dict, scopes) -> dict:       # noqa: F811
    scopes = list(scopes)
    if "*" in scopes:
        rbac.require_owner("apply_custom:*")
    else:
        rbac.require_owns_all(scopes)
    with rbac.system():
        return await _apply_custom_inner(cfg, scopes)


def _cli(argv) -> int:
    """python sync.py restore-links [eski.db ...] [--apply]   |   python sync.py accept-new-links --apply"""
    cmd, apply = (argv[0] if argv else ""), "--apply" in argv
    cfg = config.load()
    if cmd == "restore-links":
        res = asyncio.run(restore_old_links(cfg, [a for a in argv[1:] if a != "--apply"], apply))
        for k, label in (("restored", "Eski linke dönecek"), ("same", "Zaten doğru"),
                         ("not_found", "Eski dosya bulunamadı"), ("key_broken", "Eski API anahtarı çalışmıyor")):
            print(f"{label}: {len(res[k])} {', '.join(res[k])}")
        print("UYGULANDI" if apply else "Deneme modu: hiçbir şey değişmedi (--apply ile uygulayın)")
        return 0
    if cmd == "accept-new-links" and apply:      # eski hesap geri alınamıyorsa, BİR kez
        db.init()
        db.meta_set("link_key", cfg["google_api_key"])
        db.rebuild_links(cfg["google_api_key"])
        print(asyncio.run(repair_drive(cfg, allow_new_links=True)))
        return 0
    print(_cli.__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
