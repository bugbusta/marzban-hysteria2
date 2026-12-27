"""
Bot <-> Marzban paneli (Google API bölümü) bağlantısı.

Kural: panel ASIL kaynaktır, ama hiçbir şey sessizce ezilmez:
  1) Botta yerel olarak değişen ayarlar (son eşitlenen görüntüye göre) önce panele YAMA (patch) olarak gönderilir.
  2) Panelin sürümü (revision) değiştiyse ayarlar panelden okunup yerel config.json'a uygulanır.
  3) Panel henüz hiç kurulmadıysa (initialized=False) botun mevcut ayarları panele "ilk kurulum" olarak aktarılır.
Panelde Google API bölümü yoksa (eski panel) / ulaşılamıyorsa her şey eski gibi yerel config.json ile çalışır.
"""
import asyncio
import logging
import platform
import time
from datetime import datetime, timezone

import config
import db
from marzban_api import MarzbanClient

log = logging.getLogger("panel_link")
VERSION = "2.0.0"
EXTRA_KEYS = ("include_happ_branding", "bot_language")
PUSH_KEYS = tuple(config.SYNCED_KEYS) + EXTRA_KEYS


def mz_client(cfg: dict) -> MarzbanClient:
    return MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"), cfg.get("marzban_password"))


def _view(cfg: dict) -> dict:
    return {k: cfg.get(k) for k in PUSH_KEYS}


async def sync_settings(cfg: dict | None = None) -> dict:
    """Ayar eşitleme turu. Döner: {"linked","pulled","pushed","token_changed","refresh","changed":[anahtarlar]}"""
    cfg = cfg or config.load()
    out = {"linked": False, "pulled": False, "pushed": [], "token_changed": False, "refresh": False, "changed": []}
    if not (cfg.get("marzban_base_url") and cfg.get("marzban_username") and cfg.get("marzban_password")):
        return out
    mz = mz_client(cfg)
    try:
        if not await mz.capabilities():
            config.update(panel_linked=False)
            return out
        rev = await mz.google_revision()
    except Exception as e:
        log.debug("Panel ayarları okunamadı: %s", e)
        return out
    out["linked"] = True

    snap = cfg.get("panel_snapshot") or {}
    local = _view(cfg)
    # 3) ilk kurulum: panel boşsa botun ayarlarını aktar (token/admin dahil)
    if not rev.get("initialized"):
        patch = {k: v for k, v in local.items() if v not in (None, "", [])}
        try:
            r = await mz.google_patch_settings(patch)
            config.update(panel_revision=r["revision"], panel_snapshot=local, panel_linked=True,
                          drive_refresh_seen=cfg.get("drive_refresh_seen"))
            out["pushed"] = sorted(patch)
            log.info("Panel ilk kez kuruldu: %d ayar panele aktarıldı.", len(patch))
        except Exception as e:
            log.warning("Panele ilk aktarım başarısız: %s", e)
        return out

    # 1) yerel değişiklikleri panele gönder
    if snap:
        diff = {k: v for k, v in local.items() if k in snap and snap.get(k) != v and v is not None}
        if diff:
            try:
                r = await mz.google_patch_settings(diff)
                out["pushed"] = sorted(diff)
                cfg = config.update(panel_revision=r["revision"], panel_snapshot={**snap, **diff})
                snap = cfg["panel_snapshot"]
            except Exception as e:
                log.warning("Yerel ayarlar panele gönderilemedi (panel tarafı korunur): %s", e)
                return out

    # 2) panel değiştiyse çek
    if rev.get("revision") != cfg.get("panel_revision") or not snap:
        try:
            d = await mz.google_settings(reveal=True)
        except Exception as e:
            log.warning("Panel ayarları çekilemedi: %s", e)
            return out
        ps = d.get("settings") or {}
        upd, changed = {}, []
        for k in PUSH_KEYS:
            if k in ps and ps[k] != cfg.get(k) and (ps[k] is not None or k in ("gdrive_folder_id", "watch_username")):
                upd[k] = ps[k]
                changed.append(k)
        if "bot_token" in changed:
            out["token_changed"] = True
        refresh_at = ps.get("drive_refresh_at")
        if refresh_at and refresh_at != cfg.get("drive_refresh_seen"):
            upd["drive_refresh_seen"] = refresh_at
            upd["refresh_pending"] = True
            out["refresh"] = True
        # watch kullanıcı kimliği (yeniden adlandırmayı izlemek için)
        if "watch_username" in changed and ps.get("watch_username"):
            try:
                idx = {r["username"]: r["id"] for r in await mz.users_index()}
                upd["watch_user_id"] = idx.get(ps["watch_username"])
            except Exception:
                pass
        upd.update(panel_revision=d.get("revision"), panel_linked=True)
        merged = {**cfg, **upd}
        upd["panel_snapshot"] = _view(merged)
        if upd.get("bot_token"):
            pass
        config.update(**upd)
        out["pulled"], out["changed"] = True, changed
        if changed:
            log.info("Panelden uygulanan ayarlar: %s", ", ".join(c for c in changed if "secret" not in c and "token" not in c))
    elif not snap:
        config.update(panel_snapshot=local, panel_linked=True)
    else:
        config.update(panel_linked=True)
    return out


async def heartbeat(cfg: dict | None = None, sync_result: dict | None = None, gdrive_ok=None, gdrive_error=None,
                    marzban_ok=True):
    cfg = cfg or config.load()
    if not cfg.get("panel_linked"):
        return
    stats = db.db_stats()
    hb = {"version": VERSION, "host": platform.node()[:60], "db_path": db.resolve_db_path(),
          "db_users": stats.get("subscriptions"), "gdrive_ok": gdrive_ok, "marzban_ok": marzban_ok,
          "paused": not cfg.get("enabled", True)}
    if gdrive_error:
        hb["gdrive_error"] = str(gdrive_error)[:290]
    if sync_result:
        hb.update(last_sync_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  last_sync_added=sync_result.get("added"), last_sync_updated=sync_result.get("updated"),
                  last_sync_removed=sync_result.get("removed"), last_sync_failed=sync_result.get("failed"),
                  total_users=sync_result.get("total_in_marzban"))
    try:
        await mz_client(cfg).google_heartbeat({k: v for k, v in hb.items() if v is not None})
    except Exception as e:
        log.debug("Heartbeat gönderilemedi: %s", e)


async def fetch_events(cfg: dict | None = None):
    """Yeni erişim olayları (süre doldu / saat dışı / elle değişiklik). İlk çalışmada geçmişi bildirmez."""
    cfg = cfg or config.load()
    if not cfg.get("panel_linked"):
        return []
    mz = mz_client(cfg)
    last = int(cfg.get("access_last_event_id") or 0)
    try:
        d = await mz.access_events(since_id=last, limit=100)
    except Exception as e:
        log.debug("Olaylar okunamadı: %s", e)
        return []
    if last == 0:   # ilk açılış: eskileri yeniden bildirme
        config.update(access_last_event_id=d.get("last_id") or 0)
        return []
    evs = d.get("events") or []
    if evs:
        config.update(access_last_event_id=max(e["id"] for e in evs))
    return evs
