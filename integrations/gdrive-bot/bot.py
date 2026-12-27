import asyncio
import functools
from collections import OrderedDict
import html
import io
import json
import logging
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, ConversationHandler, TypeHandler, filters,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

import config
import rbac
import bot_rbac
import bot_health
import tg_net
import db
import links
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError
from marzban_api import MarzbanClient, MarzbanError, MarzbanNotFound
from gdrive_api import GDrive
import lang
from lang import T
import bot_ext
import bot_hostip
import panel_link
import sync as sync_mod
from sync import (run_sync, live_search, sync_single, repair_drive, apply_custom,
                  fetch_watch_signature, is_auth_error, restore_if_empty, sync_users)

GB_PRESETS = [1, 5, 10, 20, 50, 100]
DAY_PRESETS = [7, 30, 60, 90, 180, 365]
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")
for _n in ("httpx", "httpcore", "apscheduler.executors.default"):   # her HTTP isteği için günlük satırı yazmasın (15 sn'de bir poll = günlük şişmesi)
    logging.getLogger(_n).setLevel(logging.WARNING)

GDRIVE_DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
GDRIVE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GDRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
TM_TZ = timezone(timedelta(hours=5))  # Aşgabat wagty (UTC+5)

# ---- Conversation states (onboarding) ----
SA_JSON, GAPI_KEY, MZ_URL, MZ_USER, MZ_PASS, INTERVAL = range(6)
# ---- Conversation states (settings) ----
SET_INTERVAL = 100
# ---- Conversation states (search) ----
SEARCH_QUERY = 200



def is_admin(user_id: int) -> bool:
    """Ana yönetici (admin_ids) ya da AKTİF alt yönetici."""
    return rbac.resolve(user_id) is not None


def _deny_key(reason: str) -> str:
    return "rb_denied_perm" if reason not in ("owner", "not_owner", "idle", "not_found") else {
        "owner": "rb_denied_owner", "not_owner": "rb_denied_notyours", "not_found": "rb_denied_notyours"}.get(reason, "rb_denied_owner")


async def _apply_language(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Her gelen güncellemeden önce: config'teki bot_language'ı uygula (5 dk'lık turu beklemeden; config.load ucuzdur)."""
    try:
        lang.set_language(config.load().get("bot_language"))
    except Exception:
        pass


def admin_only(fn):
    """Admin olmayanların callback/metin/dosya göndermesini sessizce engeller
    (eskiden sadece /start ve /menu kontrol ediyordu)."""
    @functools.wraps(fn)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        actor = rbac.resolve(user.id) if user else None
        if actor is None:
            if update.callback_query:
                await update.callback_query.answer(T["not_admin"], show_alert=True)
            return
        if not actor.is_owner:
            q, m = update.callback_query, update.message
            if q is not None:
                ok, why = rbac.check_callback(actor, q.data or "", context.user_data)
            elif m is not None and m.document is not None:
                ok, why = rbac.check_text(actor, context.user_data)
            elif m is not None:
                ok, why = rbac.check_text(actor, context.user_data)
            else:
                ok, why = False, "idle"
            if not ok:
                if why != "idle":
                    rbac.audit("denied:" + (q.data.split(":")[0] if q else "text"), (q.data if q else None), why,
                               result="denied", actor=actor)
                    await _notify_denied(context.application, actor, q.data if q else "text", why)
                    if q is not None:
                        await q.answer(T[_deny_key(why)].format(perm=T.get("rb_p_" + why, why)), show_alert=True)
                    elif m is not None:
                        await m.reply_text(T[_deny_key(why)].format(perm=T.get("rb_p_" + why, why)))
                        for k in [k for k in list(context.user_data) if k.startswith("awaiting_") or k == "x_await"]:
                            context.user_data.pop(k, None)      # yetkisiz bekleme durumunu temizle
                return
        context.user_data["_actor"] = actor.tg_id
        try:
            rbac.audit_ui(actor, update.callback_query.data if update.callback_query else None, context.user_data)
        except Exception:
            pass
        with rbac.acting_as(actor):
            return await fn(update, context)
    return wrapper


async def _notify_denied(app, actor, what, why):
    """İsteğe bağlı (varsayılan kapalı): yetkisiz denemeyi ana yöneticilere bildir."""
    if not config.load().get("rbac_notify_denied", False):
        return
    for aid in config.load().get("admin_ids") or []:
        try:
            await app.bot.send_message(aid, T["rb_denied_notify"].format(name=actor.name or actor.tg_id, id=actor.tg_id, what=str(what)[:80]))
        except Exception:
            pass


# ================= FORMAT ÝARDAMÇYLARY =================

_STATUS_KEYS = {
    "active": "status_active",
    "disabled": "status_disabled",
    "limited": "status_limited",
    "expired": "status_expired",
    "on_hold": "status_on_hold",
}


def format_status(status: str | None) -> str:
    return T.get(_STATUS_KEYS.get(status or "", ""), T["status_unknown"])


def status_emoji(status: str | None) -> str:
    return format_status(status).split(" ", 1)[0]


def format_utc_local(ts) -> str:
    """SQLite CURRENT_TIMESTAMP UTC'dir: Aşgabat saatine (UTC+5) çevirip göster (eskiden UTC görünüyordu: 5 saat geri)."""
    if not ts:
        return "-"
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TM_TZ).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(ts)


def format_expire(expire) -> str:
    if not expire:
        return T["expire_unlimited"]
    try:
        dt = datetime.fromtimestamp(int(expire), tz=TM_TZ)
    except (ValueError, OSError, OverflowError):
        return T["expire_unlimited"]
    date_str = dt.strftime("%Y-%m-%d %H:%M")
    days_left = (dt - datetime.now(TM_TZ)).days
    if days_left < 0:
        return T["expire_passed"].format(date=date_str)
    return T["expire_days_left"].format(date=date_str, days=days_left)


def format_relative_time(iso_str: str | None) -> str:
    if not iso_str:
        return ""
    try:
        dt = datetime.fromisoformat(iso_str)
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - dt
    minutes = int(delta.total_seconds() // 60)
    if minutes < 1:
        return T["time_just_now"]
    if minutes < 60:
        return T["time_minutes_ago"].format(n=minutes)
    hours = minutes // 60
    if hours < 24:
        return T["time_hours_ago"].format(n=hours)
    return T["time_days_ago"].format(n=hours // 24)


def valid_username(name: str) -> bool:
    return bool(USERNAME_RE.fullmatch(name))


def format_gb_limit(data_limit_bytes) -> str:
    if not data_limit_bytes:
        return T["gb_unlimited_label"]
    gb = data_limit_bytes / (1024 ** 3)
    return f"{gb:.0f} GB" if gb == int(gb) else f"{gb:.1f} GB"


def actor_label(user) -> str:
    return f"@{user.username}" if getattr(user, "username", None) else f"id:{user.id}"


def _is_invalid_grant(err) -> bool:
    return is_auth_error(err) or isinstance(err, RefreshError)


def clear_waiting(context: ContextTypes.DEFAULT_TYPE):
    """Yarım kalmış 'metin bekleniyor' durumlarını temizler; yeni bir akış başlarken
    eski bir akışın yazıyı yanlışlıkla yakalamasını engeller."""
    for k in list(context.user_data.keys()):
        if k.startswith("awaiting_") or k in ("adduser", "gb_target", "days_target", "mz_setup", "cl_add", "x_await", "x_sched", "rb_await"):
            context.user_data.pop(k, None)


def _short(e, n: int = 700) -> str:
    t = str(e).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def classify_error(e) -> str:
    if _is_invalid_grant(e):
        return "gauth"
    if isinstance(e, MarzbanError):
        return "marzban"
    if isinstance(e, HttpError):
        return "gdrive_404" if getattr(e.resp, "status", None) == 404 else "gdrive"
    if isinstance(e, (KeyError, TypeError, ValueError)):
        return "config"
    return "other"


def error_markup(kind: str):
    rows = []
    if kind == "gauth":
        rows.append([InlineKeyboardButton(T["btn_reconnect_gdrive"], callback_data="settings:gdrive")])
    elif kind == "marzban":
        rows.append([InlineKeyboardButton(T["btn_marzban_settings"], callback_data="settings:marzban")])
    elif kind == "gdrive_404":
        rows.append([InlineKeyboardButton(T["btn_repair_drive"], callback_data="settings:repair")])
        rows.append([InlineKeyboardButton(T["btn_reconnect_gdrive"], callback_data="settings:gdrive")])
    elif kind == "gdrive":
        rows.append([InlineKeyboardButton(T["btn_reconnect_gdrive"], callback_data="settings:gdrive")])
        rows.append([InlineKeyboardButton(T["btn_gapi_settings"], callback_data="settings:gapi")])
    elif kind == "config":
        rows.append([InlineKeyboardButton(T["btn_open_settings"], callback_data="menu:settings")])
    return InlineKeyboardMarkup(rows) if rows else None


_HINTS = {"marzban": "hint_marzban", "gdrive_404": "hint_drive_missing",
          "gdrive": "hint_drive_other", "config": "hint_config"}


async def reply_error(message, app: Application, e, header_key: str = "sync_error"):
    """Hatanın TÜRÜNE göre doğru ipucu + doğru düzeltme düğmesiyle cevap verir
    (artık her hata 'Marzban parolasını kontrol et' demez)."""
    kind = classify_error(e)
    if kind == "gauth":
        await notify_reauth_needed(app)
        await message.reply_text(T["gdrive_reauth_needed"], reply_markup=error_markup(kind))
        return
    text = T[header_key].format(error=_short(e)) + T.get(_HINTS.get(kind, ""), "")
    await message.reply_text(text, reply_markup=error_markup(kind), disable_web_page_preview=True)


async def notify_error_once(app: Application, e):
    """Zamanlanmış görevlerde oluşan hatayı (aynı hata için) adminlere BİR KEZ bildirir.
    Hata düzelince (başarılı tur) config.last_error_sig sıfırlanır."""
    kind = classify_error(e)
    if kind == "gauth":
        await notify_reauth_needed(app)
        return
    sig = f"{kind}:{type(e).__name__}:{str(e)[:80]}"
    cfg = config.load()
    if cfg.get("last_error_sig") == sig:
        return
    config.update(last_error_sig=sig)
    text = T["sync_error"].format(error=_short(e)) + T.get(_HINTS.get(kind, ""), "")
    for admin_id in cfg.get("admin_ids") or []:
        try:
            await app.bot.send_message(admin_id, text, reply_markup=error_markup(kind))
        except Exception as ex:
            log.warning("Admin %s'e hata bildirimi gönderilemedi: %s", admin_id, ex)


def format_sync_extra(result: dict) -> str:
    extra = ""
    if result.get("recreated"):
        extra += T["sync_extra_recreated"].format(n=result["recreated"])
    if result.get("refreshed"):
        extra += T["sync_extra_refreshed"].format(n=result["refreshed"])
    if result.get("removal_skipped"):
        extra += T["sync_extra_removal_skipped"].format(n=result["removal_skipped"])
    if result.get("failed"):
        extra += T["sync_extra_failed"].format(n=result["failed"], lines="\n".join(result.get("errors") or []))
    return extra


def format_sync_done(result: dict) -> str:
    extra = format_sync_extra(result) + "".join(
        "\n" + T[key].format(n=result[k]) for k, key in
        (("usage", "sync_usage"), ("repaired", "sync_repaired"), ("recovered", "sync_recovered")) if result.get(k))
    return T["sync_done"].format(extra=extra, **{
        k: result.get(k, 0) for k in ("added", "updated", "removed")})


def fmt_seconds(sec) -> str:
    sec = int(sec or 0)
    if sec % 3600 == 0 and sec >= 3600:
        return f"{sec // 3600} {T['unit_hour']}"
    if sec % 60 == 0 and sec >= 60:
        return f"{sec // 60} {T['unit_min']}"
    return f"{sec} {T['unit_sec']}"


def parse_duration(text: str):
    """'30s' / '5m' / '1h' / '10' (=dakika) -> saniye. Geçersizse None. En az 30 saniye."""
    t = text.strip().lower().replace(",", ".").replace(" ", "")
    mult = 60
    for suffix, m in (("sekunt", 1), ("sek", 1), ("s", 1), ("minut", 60), ("min", 60), ("m", 60),
                      ("sagat", 3600), ("h", 3600)):
        if t.endswith(suffix):
            t, mult = t[: -len(suffix)], m
            break
    try:
        sec = int(float(t) * mult)
    except ValueError:
        return None
    return sec if sec >= 30 else None


async def notify_reauth_needed(app: Application):
    """Google Drive token'ı geçersiz/iptal olduğunda tüm adminlere BİR KEZ
    bildirim gönderir ve gdrive_needs_reauth bayrağını set eder ki
    zamanlanmış görev her turda aynı hatayı tekrar tekrar denemesin/loglamasın."""
    cfg = config.load()
    if cfg.get("gdrive_needs_reauth"):
        return
    config.update(gdrive_needs_reauth=True)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(T["btn_reconnect_gdrive"], callback_data="settings:gdrive")]])
    for admin_id in cfg.get("admin_ids") or []:
        try:
            await app.bot.send_message(admin_id, T["gdrive_reauth_needed"], reply_markup=kb)
        except Exception as e:
            log.warning("Admin %s'e reauth bildirimi gönderilemedi: %s", admin_id, e)


def format_last_sync(cfg: dict) -> str:
    when_iso = cfg.get("last_sync_at")
    if not when_iso:
        return T["never_synced"]
    return T["last_sync_line"].format(
        when=format_relative_time(when_iso),
        added=cfg.get("last_sync_added", 0),
        updated=cfg.get("last_sync_updated", 0),
        removed=cfg.get("last_sync_removed", 0),
    )


def record_sync_result(result: dict):
    config.update(
        last_sync_at=datetime.now(timezone.utc).isoformat(),
        last_sync_added=result.get("added", 0),
        last_sync_updated=result.get("updated", 0),
        last_sync_removed=result.get("removed", 0),
    )


# ================= ONBOARDING =================

def drive_configured(cfg: dict) -> bool:
    return bool(cfg.get("google_api_key") and (cfg.get("gdrive_oauth_refresh_token") or cfg.get("service_account_path")))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(T["not_admin"])
        return ConversationHandler.END

    cfg = config.load()
    actor = rbac.resolve(update.effective_user.id)
    # kurulum sihirbazı yalnızca ana yönetici içindir; panelle birlikte kurulan botta da gerekmez: giriş bilgisini panel verir
    linked = cfg.get("marzban_base_url") and cfg.get("marzban_username") and cfg.get("marzban_password")
    if cfg.get("onboarding_done") or not actor.is_owner or linked:
        await show_menu(update, context)
        if actor.is_owner and not drive_configured(cfg):
            await update.message.reply_text(T["x_drive_missing"])
        return ConversationHandler.END

    await update.message.reply_text(T["welcome"])
    await update.message.reply_text(T["ask_service_account"])
    return SA_JSON


async def recv_service_account(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc or not doc.file_name.endswith(".json"):
        await update.message.reply_text(T["service_account_invalid"])
        return SA_JSON
    file = await doc.get_file()
    dest_dir = os.path.join(os.path.dirname(os.path.abspath(config.CONFIG_PATH)), "secrets")     # kalıcı veri klasörü
    os.makedirs(dest_dir, exist_ok=True)
    dest_path = os.path.join(dest_dir, "service_account.json")
    await file.download_to_drive(dest_path)

    try:
        with open(dest_path, "r", encoding="utf-8") as f:
            json.load(f)
    except Exception:
        await update.message.reply_text(T["service_account_invalid"])
        return SA_JSON

    config.update(service_account_path=dest_path)
    await update.message.reply_text(T["service_account_saved"])
    await update.message.reply_text(T["ask_gapi_key"])
    return GAPI_KEY


async def recv_gapi_key(update: Update, context: ContextTypes.DEFAULT_TYPE):
    config.update(google_api_key=update.message.text.strip())
    await update.message.reply_text(T["gapi_key_saved"])
    await update.message.reply_text(T["ask_marzban_url"])
    return MZ_URL


async def recv_marzban_url(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["mz_url"] = update.message.text.strip()
    await update.message.reply_text(T["ask_marzban_user"])
    return MZ_USER


async def recv_marzban_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["mz_user"] = update.message.text.strip()
    await update.message.reply_text(T["ask_marzban_pass"])
    return MZ_PASS


async def recv_marzban_pass(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["mz_pass"] = update.message.text.strip()

    mz = MarzbanClient(context.user_data["mz_url"], context.user_data["mz_user"], context.user_data["mz_pass"])
    try:
        await mz._login()
    except Exception as e:
        log.warning("Marzban login fail: %s", e)
        await update.message.reply_text(T["marzban_login_fail"])
        return MZ_URL

    config.update(
        marzban_base_url=context.user_data["mz_url"],
        marzban_username=context.user_data["mz_user"],
        marzban_password=context.user_data["mz_pass"],
    )
    await update.message.reply_text(T["ask_interval"])
    return INTERVAL


async def recv_interval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        minutes = int(update.message.text.strip())
        if minutes < 1:
            raise ValueError
    except ValueError:
        await update.message.reply_text(T["interval_invalid"])
        return INTERVAL

    config.update(update_interval_minutes=minutes, onboarding_done=True)
    reschedule(context.application, minutes)
    await update.message.reply_text(T["setup_done"].format(interval=minutes))
    return ConversationHandler.END


# ================= MENÜ =================

def build_menu_kb(user_id: int | None = None):
    actor = rbac.resolve(user_id) if user_id is not None else rbac.current()
    if actor is not None and not actor.is_owner:       # alt yönetici: yalnızca yetkili olduğu düğmeler
        rows = []
        if actor.can("user_view"):
            rows += [[InlineKeyboardButton(T["btn_search"], callback_data="menu:search")]]
        if actor.can("user_add"):
            rows += [[InlineKeyboardButton(T["btn_add_user"], callback_data="menu:adduser")]]
        if actor.can("user_view"):
            rows += [[InlineKeyboardButton(T["btn_expiring"], callback_data="menu:expiring")],
                     [InlineKeyboardButton(T["btn_list"], callback_data="list:0")]]
        if actor.can("groups"):
            rows += [[InlineKeyboardButton(T["x_btn_panel_menu"], callback_data="x:home")]]
        if actor.can("sync"):
            rows += [[InlineKeyboardButton(T["btn_sync_now"], callback_data="menu:sync")]]
        if actor.can("backup"):
            rows += [[InlineKeyboardButton(T["rb_btn_export"], callback_data="rb:export")]]
        rows += [[InlineKeyboardButton(T["rb_btn_me"], callback_data="rb:me")]]
        return InlineKeyboardMarkup(rows)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(T["btn_search"], callback_data="menu:search")],
        [InlineKeyboardButton(T["btn_add_user"], callback_data="menu:adduser")],
        [InlineKeyboardButton(T["btn_custom_codes"], callback_data="cl:home")],
        [InlineKeyboardButton(T["btn_expiring"], callback_data="menu:expiring")],
        [InlineKeyboardButton(T["btn_list"], callback_data="list:0")],
        [InlineKeyboardButton(T["x_btn_panel_menu"], callback_data="x:home")],
        [InlineKeyboardButton(T["btn_sync_now"], callback_data="menu:sync")],
        [InlineKeyboardButton(T["btn_health"], callback_data="menu:health")],
        [InlineKeyboardButton(T["rb_btn_admins"], callback_data="rb:home")],
        [InlineKeyboardButton(T["btn_settings"], callback_data="menu:settings")],
    ])


async def show_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = update.message or update.callback_query.message
    await target.reply_text(T["menu"], reply_markup=build_menu_kb(update.effective_user.id))


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(T["not_admin"])
        return
    await show_menu(update, context)


async def on_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    clear_waiting(context)
    if q.data == "menu:search":
        await q.message.reply_text(T["ask_search_query"])
        context.user_data["awaiting_search"] = True
    elif q.data == "menu:adduser":
        context.user_data["awaiting_new_username"] = True
        await q.message.reply_text(T["ask_new_username"])
    elif q.data == "menu:expiring":
        context.user_data["awaiting_expiring_range"] = True
        await q.message.reply_text(T["ask_expiring_range"], reply_markup=build_expiring_kb())
    elif q.data == "menu:sync":
        if rbac.is_scoped():
            context.application.create_task(do_scoped_sync(q.message, context.application))
        else:
            context.application.create_task(do_manual_sync(q.message, context.application, force=False))
    elif q.data == "menu:health":
        await q.message.reply_text(T["health_checking"])
        cfg = config.load()

        try:
            mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
            await mz._login()
            marzban_status = T["health_ok"]
        except Exception as e:
            marzban_status = T["health_fail"].format(error=str(e))

        try:
            gd = await sync_mod._make_gdrive(cfg)
            email = await asyncio.to_thread(gd.ping)
            gdrive_status = f"{T['health_ok']} ({email})"
            config.update(gdrive_needs_reauth=False)
        except Exception as e:
            if _is_invalid_grant(e):
                gdrive_status = T["health_fail"].format(error="token möhleti gutaran (⚙️ Sazlamalar -> 🔐 Google Drive)")
            else:
                gdrive_status = T["health_fail"].format(error=str(e))

        await q.message.reply_text(T["health_result"].format(
            marzban=marzban_status, gdrive=gdrive_status, last_sync=format_last_sync(cfg),
        ))
        if rbac.resolve(q.from_user.id).is_owner:
            text, kb = bot_health.panel()
            await q.message.reply_text(text, reply_markup=kb)
    elif q.data == "menu:settings":
        text, kb = build_settings()
        await q.message.reply_text(text, reply_markup=kb)
    elif q.data == "menu:back":
        await q.edit_message_text(T["menu"], reply_markup=build_menu_kb(q.from_user.id))



async def do_manual_sync(message, app: Application, force: bool = False):
    """Elle sinhron (menü / mejbury täzele). Arka planda çalışır ki bot donmasın."""
    cfg = config.load()
    if not drive_configured(cfg):
        await message.reply_text(T["x_drive_missing"])
        return
    await message.reply_text(T["force_running"] if force else T["sync_running"])
    try:
        result = await run_sync(cfg, force=force)
    except Exception as e:
        log.error("Manuel sync hatası: %s", e)
        await reply_error(message, app, e)
        return
    if result.get("paused"):
        await message.reply_text(T["x_paused"])
        return
    config.update(gdrive_needs_reauth=False, last_error_sig=None)
    record_sync_result(result)
    await message.reply_text(format_sync_done(result))
    asyncio.create_task(panel_link.heartbeat(config.load(), result, gdrive_ok=True))


async def do_scoped_sync(message, app: Application):
    """Alt yönetici: yalnızca KENDİ kullanıcılarının Drive dosyaları güncellenir (toplu eşitleme ana yöneticiye aittir)."""
    await message.reply_text(T["sync_running"])
    a = rbac.current()
    names = sorted(rbac.owned_usernames(a.tg_id)) if a else []
    if not names:
        await message.reply_text(T["rb_sync_none"])
        return
    try:
        res = await sync_users(config.load(), names)
    except Exception as e:
        await reply_error(message, app, e)
        return
    rbac.audit("sync.own", detail=f"{len(names)} users")
    await message.reply_text(T["rb_sync_done"].format(n=len(names), updated=res.get("updated", 0) + res.get("added", 0),
                                                         failed=res.get("failed", 0)))


async def do_repair(message, app: Application):
    await message.reply_text(T["repair_running"])
    cfg = config.load()
    try:
        r = await repair_drive(cfg)
    except Exception as e:
        log.error("Drive onarım hatası: %s", e)
        await reply_error(message, app, e)
        return
    await message.reply_text(format_repair(r))


def format_repair(r: dict) -> str:
    lines = ("\n" + "\n".join(r.get("errors") or [])) if r.get("errors") else ""
    return T["repair_result"].format(
        checked=r["checked"], missing=r["missing"], recreated=r["recreated"],
        not_in_marzban=r["not_in_marzban"], failed=r["failed"], lines=lines,
        note=T["repair_note"] if r["recreated"] else "",
    )


# ================= SAZLAMALAR =================

def _mask(value) -> str:
    return ("…" + str(value)[-4:]) if value else T["not_set"]


def build_settings():
    cfg = config.load()
    gdrive_mode_key = "gdrive_mode_oauth" if cfg.get("gdrive_auth_mode") == "oauth" else "gdrive_mode_service_account"
    watch = T["watch_on"] if cfg.get("watch_enabled") else T["watch_off"]
    if cfg.get("watch_enabled") and cfg.get("watch_username"):
        watch += f" ({cfg['watch_username']}, {fmt_seconds(cfg.get('watch_interval_seconds'))})"
    mz = cfg.get("marzban_base_url") or T["not_set"]
    if cfg.get("marzban_username"):
        mz += f" ({cfg['marzban_username']})"
    text = T["settings_menu"].format(
        interval=cfg["update_interval_minutes"], gdrive_mode=T[gdrive_mode_key],
        marzban=mz, apikey=_mask(cfg.get("google_api_key")), watch=watch,
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(T["btn_watch"], callback_data="watch:open")],
        [InlineKeyboardButton(T["btn_change_interval"], callback_data="settings:interval")],
        [InlineKeyboardButton(T["btn_set_marzban"], callback_data="settings:marzban")],
        [InlineKeyboardButton(T["btn_gdrive_oauth"], callback_data="settings:gdrive")],
        [InlineKeyboardButton(T["btn_set_gapi"], callback_data="settings:gapi")],
        [InlineKeyboardButton(T["btn_repair"], callback_data="settings:repair")],
        [InlineKeyboardButton(T["btn_force_sync"], callback_data="settings:force")],
        [InlineKeyboardButton(T["btn_back"], callback_data="menu:back")],
    ])
    return text, kb


async def handle_mz_setup(update: Update, context: ContextTypes.DEFAULT_TYPE, st: dict):
    """⚙️ -> 🌐 Marzban baglanyşygy: URL -> ulanyjy -> parol -> giriş synagy -> saklamak.
    '-' ýazsaňyz häzirki baha saklanýar."""
    text = update.message.text.strip()
    cfg = config.load()
    step = st["step"]
    if step == "url":
        url = cfg.get("marzban_base_url") if text == "-" else text
        if url and not re.match(r"^https?://", url):
            url = "http://" + url
        st["url"], st["step"] = url, "user"
        await update.message.reply_text(T["mzset_ask_user"])
    elif step == "user":
        st["user"] = cfg.get("marzban_username") if text == "-" else text
        st["step"] = "pass"
        await update.message.reply_text(T["mzset_ask_pass"])
    elif step == "pass":
        try:
            await update.message.delete()  # parol çatda galmasyn
        except Exception:
            pass
        password = cfg.get("marzban_password") if text == "-" else text
        context.user_data.pop("awaiting_mz_setup", None)
        msg = await update.effective_chat.send_message(T["mzset_testing"])
        try:
            await MarzbanClient(st.get("url"), st.get("user"), password)._login()
        except Exception as e:
            context.user_data["awaiting_mz_setup"] = {"step": "url"}
            await msg.edit_text(T["mzset_fail"].format(error=_short(e, 400)))
            return
        config.update(marzban_base_url=st["url"], marzban_username=st["user"],
                      marzban_password=password, last_error_sig=None)
        await msg.edit_text(T["mzset_ok"])


async def handle_gapi_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    key = update.message.text.strip()
    try:
        await update.message.delete()
    except Exception:
        pass
    if not key or " " in key:
        await update.effective_chat.send_message(T["gapiset_ask"].format(current=_mask(config.load().get("google_api_key"))))
        context.user_data["awaiting_gapi"] = True
        return
    config.update(google_api_key=key, last_error_sig=None)
    # dağıtılmış linkler DEĞİŞTİRİLMEZ: eski anahtar sabit kalır (Google Cloud'da silmeyin)
    db.init()
    n = len(db.all_rows())
    await update.effective_chat.send_message(T["gapiset_locked" if n else "gapiset_ok"].format(n=n))


# ================= ARAMA + ÇOKLU SEÇİM =================

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Onboarding dışında serbest metin girişini yakalar (arama sorgusu, yeni
    ulanyjy ady, GB/gün özel değeri, adyny üýtget vb.)."""
    if await bot_health.handle_text(update, context):
        return
    if await bot_rbac.handle_text(update, context):
        return
    if await bot_ext.handle_text(update, context):
        return
    if await bot_hostip.handle_text(update, context):
        return

    if context.user_data.get("awaiting_cl_codes"):
        await cl_receive(update.message, context, update.message.text)
        return

    if context.user_data.get("awaiting_cl_targets"):
        context.user_data["awaiting_cl_targets"] = False
        await cl_handle_targets_text(update, context)
        return

    if context.user_data.get("awaiting_cl_edit"):
        await cl_handle_edit_text(update, context)
        return

    if context.user_data.get("awaiting_cl_finduser"):
        context.user_data["awaiting_cl_finduser"] = False
        await cl_handle_finduser_text(update, context)
        return

    st = context.user_data.get("awaiting_mz_setup")
    if st:
        await handle_mz_setup(update, context, st)
        return

    if context.user_data.get("awaiting_gapi"):
        context.user_data["awaiting_gapi"] = False
        await handle_gapi_text(update, context)
        return

    if context.user_data.get("awaiting_watch_user"):
        context.user_data["awaiting_watch_user"] = False
        await handle_watch_user_text(update, context)
        return

    if context.user_data.get("awaiting_watch_interval"):
        context.user_data["awaiting_watch_interval"] = False
        sec = parse_duration(update.message.text)
        if sec is None:
            await update.message.reply_text(T["watch_interval_invalid"])
            context.user_data["awaiting_watch_interval"] = True
            return
        await apply_watch_interval(update.message, context.application, sec)
        return

    if context.user_data.get("awaiting_search"):
        context.user_data["awaiting_search"] = False
        await do_search(update, context, update.message.text.strip())
        return

    if context.user_data.get("awaiting_interval"):
        context.user_data["awaiting_interval"] = False
        try:
            minutes = int(update.message.text.strip())
            if minutes < 1:
                raise ValueError
        except ValueError:
            await update.message.reply_text(T["interval_invalid"])
            context.user_data["awaiting_interval"] = True
            return
        config.update(update_interval_minutes=minutes)
        reschedule(context.application, minutes)
        await update.message.reply_text(T["interval_updated"].format(interval=minutes))
        return

    if context.user_data.get("awaiting_expiring_range"):
        context.user_data["awaiting_expiring_range"] = False
        days = parse_days_range(update.message.text)
        if days is None or days < 0:
            await update.message.reply_text(T["expiring_range_invalid"])
            context.user_data["awaiting_expiring_range"] = True
            return
        await show_expiring(update.message, days)
        return

    if context.user_data.get("awaiting_new_username"):
        context.user_data["awaiting_new_username"] = False
        name = update.message.text.strip()
        if not valid_username(name):
            await update.message.reply_text(T["username_invalid"])
            context.user_data["awaiting_new_username"] = True
            return
        cfg = config.load()
        mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
        try:
            with rbac.system():
                existing = await mz.get_user_or_none(name)
        except Exception as e:
            await reply_error(update.message, context.application, e)
            return
        if existing:
            await update.message.reply_text(T["user_already_exists_marzban"])
            context.user_data["awaiting_new_username"] = True
            return
        context.user_data["adduser"] = {"username": name}
        await update.message.reply_text(T["ask_gb_preset"], reply_markup=build_gb_pick_kb())
        return

    if context.user_data.get("awaiting_rename"):
        target = context.user_data.pop("awaiting_rename")
        new_name = update.message.text.strip()
        if not valid_username(new_name):
            await update.message.reply_text(T["username_invalid"])
            context.user_data["awaiting_rename"] = target
            return
        old, page = target["old"], target["page"]
        cfg = config.load()
        mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
        try:
            with rbac.system():
                existing = await mz.get_user_or_none(new_name)
        except Exception as e:
            await reply_error(update.message, context.application, e)
            return
        if existing:
            await update.message.reply_text(T["username_taken"])
            context.user_data["awaiting_rename"] = target
            return
        await update.message.reply_text(T["renaming_user"])
        try:
            # Panelin kendi /rename ucu: kimlik, grup, cihazlar, Happ ayarı ve ABONELİK LİNKİ korunur
            await mz.rename_user(old, new_name)
        except Exception as e:
            log.error("Yeniden adlandırma hatası (%s -> %s): %s", old, new_name, e)
            await update.message.reply_text(T["rename_fail"].format(error=str(e)))
            return
        db.custom_rename_scope(old, new_name)  # ulanyja aýratyn goşmaça kodlar täze ada geçsin
        old_row = db.get(old)
        if old_row:
            # Drive dosyası SİLİNMEZ: sadece satır ve dosya adı taşınır, link aynı kalır
            db.rename_row(old, new_name)
            try:
                gd = await sync_mod._make_gdrive(cfg)
                await asyncio.to_thread(gd.rename_file, old_row["drive_file_id"], f"{new_name}.txt")
            except Exception as e:
                log.warning("Rename: Drive dosya adı güncellenemedi (%s): %s", old, e)
        try:
            await sync_single(cfg, new_name)
        except Exception as e:
            log.warning("Rename sonrası sync hatası: %s", e)
        await update.message.reply_text(T["rename_ok"].format(old=old, new=new_name))
        row = db.get(new_name)
        if row:
            _track_card(await update.message.reply_text(build_user_detail(row), reply_markup=build_user_detail_kb(new_name, page),
                                  disable_web_page_preview=True), new_name, page)
        return

    if context.user_data.get("awaiting_custom_gb_new"):
        context.user_data["awaiting_custom_gb_new"] = False
        try:
            gb = float(update.message.text.strip().replace(",", "."))
            if gb < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(T["gb_invalid"])
            context.user_data["awaiting_custom_gb_new"] = True
            return
        context.user_data.setdefault("adduser", {})["data_limit"] = int(gb * 1024 ** 3)
        await update.message.reply_text(T["ask_days_preset"], reply_markup=build_days_pick_kb())
        return

    if context.user_data.get("awaiting_custom_gb_existing"):
        target = context.user_data.pop("awaiting_custom_gb_existing")
        try:
            gb = float(update.message.text.strip().replace(",", "."))
            if gb < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(T["gb_invalid"])
            context.user_data["awaiting_custom_gb_existing"] = target
            return
        await apply_gb_to_existing(update.message, context, target, int(gb * 1024 ** 3))
        return

    if context.user_data.get("awaiting_custom_days_new"):
        context.user_data["awaiting_custom_days_new"] = False
        try:
            days = int(update.message.text.strip())
            if days < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(T["days_invalid"])
            context.user_data["awaiting_custom_days_new"] = True
            return
        expire = 0 if days == 0 else int(time.time()) + days * 86400
        await finalize_create_user(update.message, context, expire, update.effective_user)
        return

    if context.user_data.get("awaiting_custom_days_existing"):
        target = context.user_data.pop("awaiting_custom_days_existing")
        try:
            days = int(update.message.text.strip())
            if days < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(T["days_invalid"])
            context.user_data["awaiting_custom_days_existing"] = target
            return
        expire = 0 if days == 0 else int(time.time()) + days * 86400
        await apply_days_to_existing(update.message, context, target, expire)
        return


async def do_search(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str):
    """Arama HER ZAMAN Marzban'da yapılır (yerel DB'ye bakmakla yetinmez). Sıralama:
    tam eşleşme -> öneki eşleşen -> içinde geçen. DB'ye yazmaz."""
    await update.message.reply_text(T["search_marzban_running"])
    cfg = config.load()
    res = await live_search(cfg, query)
    results = res["rows"]

    prefix = ""
    if res["source"] == "local":
        prefix = T["search_local_fallback"].format(error=_short(res["error"], 200)) + "\n\n"

    if not results:
        await update.message.reply_text(prefix + T["search_no_results"])
        return

    shown = results[:40]
    kb = []
    for r in shown:
        mark = ("🎯 " if r.get("exact") else "") + ("🆕 " if (res["source"] == "marzban" and not r.get("in_db")) else "")
        kb.append([InlineKeyboardButton(f"{mark}{status_emoji(r['last_seen_status'])} {r['username']}",
                                         callback_data=f"udetail:0:{r['username']}")])
    if len(results) > len(shown):
        kb.append([InlineKeyboardButton(T["btn_search_again"], callback_data="menu:search")])
    kb.append([InlineKeyboardButton(T["btn_back"], callback_data="menu:back")])

    text = prefix + T["search_results_count"].format(count=len(results))
    if len(results) > len(shown):
        text += T["search_more"].format(more=len(results) - len(shown))
    if any(r.get("exact") or not r.get("in_db") for r in shown) and res["source"] == "marzban":
        text += "\n\n" + T["search_legend"]
    await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb))


# ================= TÄZE ULANYJY GOŞMAK / GB & MÖHLET BELLEMEK =================

def build_gb_pick_kb():
    rows, row = [], []
    for gb in GB_PRESETS:
        row.append(InlineKeyboardButton(f"{gb} GB", callback_data=f"gbpick:{gb}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(T["btn_gb_unlimited"], callback_data="gbpick:0")])
    rows.append([InlineKeyboardButton(T["btn_gb_custom"], callback_data="gbpick:custom")])
    return InlineKeyboardMarkup(rows)


def build_days_pick_kb():
    rows, row = [], []
    for d in DAY_PRESETS:
        row.append(InlineKeyboardButton(f"{d} gün", callback_data=f"dayspick:{d}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(T["btn_days_unlimited"], callback_data="dayspick:0")])
    rows.append([InlineKeyboardButton(T["btn_days_custom"], callback_data="dayspick:custom")])
    return InlineKeyboardMarkup(rows)


async def finalize_create_user(message, context, expire: int, tg_user):
    info = context.user_data.pop("adduser", None)
    if not info:
        return
    username = info["username"]
    data_limit = info.get("data_limit", 0)
    cfg = config.load()
    mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
    note = f"Bot: {actor_label(tg_user)}"
    actor = rbac.current()
    reserved = False
    if actor is not None and not actor.is_owner:
        try:
            rbac.require("user_add")
            if not rbac.claim(username, actor.tg_id):          # ad rezerve edilir (kota/aktiflik veritabanında denetlenir)
                await message.reply_text(T["user_already_exists_marzban"])
                return
            reserved = True
        except rbac.Forbidden as e:
            rbac.audit("denied:user_add", username, str(e), result="denied")
            await message.reply_text(T["rb_quota"].format(n=actor.max_users) if "quota" in str(e) else T["rb_denied_perm"].format(perm=T["rb_p_user_add"]))
            return
    await message.reply_text(T["creating_user"])
    try:
        await mz.create_user(username, data_limit=data_limit, expire=expire, note=note)
    except Exception as e:
        if reserved:
            rbac.release(username, actor.tg_id)
        log.error("Kullanıcı oluşturma hatası (%s): %s", username, e)
        await message.reply_text(T["user_create_fail"].format(error=str(e)))
        return
    try:
        await sync_single(cfg, username)
    except Exception as e:
        log.warning("Yeni ulanyjy sync hatası (%s): %s", username, e)
    await message.reply_text(T["user_created_ok"].format(
        username=username, limit=format_gb_limit(data_limit), expire=format_expire(expire),
    ))
    row = db.get(username)
    if row and (actor is None or actor.is_owner or actor.can("user_view")):
        _track_card(await message.reply_text(build_user_detail(row), reply_markup=build_user_detail_kb(username, 0),
                                  disable_web_page_preview=True), username, 0)


async def apply_gb_to_existing(message, context, target: dict, data_limit_bytes: int):
    username, page = target["username"], target["page"]
    cfg = config.load()
    mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
    try:
        await mz.modify_user(username, data_limit=data_limit_bytes)
    except Exception as e:
        log.error("GB belleme hatası (%s): %s", username, e)
        await message.reply_text(T["gb_set_fail"].format(error=str(e)))
        return
    try:
        await sync_single(cfg, username)
    except Exception as e:
        log.warning("GB belleme sonrası sync hatası (%s): %s", username, e)
    await message.reply_text(T["gb_set_ok"].format(username=username, limit=format_gb_limit(data_limit_bytes)))
    row = db.get(username)
    if row:
        _track_card(await message.reply_text(build_user_detail(row), reply_markup=build_user_detail_kb(username, page),
                                  disable_web_page_preview=True), username, page)


async def apply_days_to_existing(message, context, target: dict, expire: int):
    username, page = target["username"], target["page"]
    cfg = config.load()
    mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
    try:
        await mz.modify_user(username, expire=expire)
    except Exception as e:
        log.error("Möhlet belleme hatası (%s): %s", username, e)
        await message.reply_text(T["days_set_fail"].format(error=str(e)))
        return
    try:
        await sync_single(cfg, username)
    except Exception as e:
        log.warning("Möhlet belleme sonrası sync hatası (%s): %s", username, e)
    await message.reply_text(T["days_set_ok"].format(username=username, expire=format_expire(expire)))
    row = db.get(username)
    if row:
        _track_card(await message.reply_text(build_user_detail(row), reply_markup=build_user_detail_kb(username, page),
                                  disable_web_page_preview=True), username, page)


async def on_gbpick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    value = q.data.split(":", 1)[1]

    if "adduser" in context.user_data:
        if value == "custom":
            context.user_data["awaiting_custom_gb_new"] = True
            await q.message.reply_text(T["ask_custom_gb"])
        else:
            context.user_data["adduser"]["data_limit"] = int(value) * 1024 ** 3
            await q.message.reply_text(T["ask_days_preset"], reply_markup=build_days_pick_kb())
        return

    if "gb_target" in context.user_data:
        target = context.user_data.pop("gb_target")
        if value == "custom":
            context.user_data["awaiting_custom_gb_existing"] = target
            await q.message.reply_text(T["ask_custom_gb"])
        else:
            await apply_gb_to_existing(q.message, context, target, int(value) * 1024 ** 3)


async def on_dayspick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    value = q.data.split(":", 1)[1]

    if "adduser" in context.user_data:
        if value == "custom":
            context.user_data["awaiting_custom_days_new"] = True
            await q.message.reply_text(T["ask_custom_days"])
        else:
            days = int(value)
            expire = 0 if days == 0 else int(time.time()) + days * 86400
            await finalize_create_user(q.message, context, expire, q.from_user)
        return

    if "days_target" in context.user_data:
        target = context.user_data.pop("days_target")
        if value == "custom":
            context.user_data["awaiting_custom_days_existing"] = target
            await q.message.reply_text(T["ask_custom_days"])
        else:
            days = int(value)
            expire = 0 if days == 0 else int(time.time()) + days * 86400
            await apply_days_to_existing(q.message, context, target, expire)


async def on_user_edit_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """✏️ Adyny üýtget / 📶 GB belle / ⏳ Möhlet belle düwmeleri (ulanyjy jikme-jik ekranyndan)."""
    q = update.callback_query
    await q.answer()
    action, page_str, username = q.data.split(":", 2)
    page = int(page_str)
    clear_waiting(context)

    if action == "uren":
        context.user_data["awaiting_rename"] = {"old": username, "page": page}
        await q.message.reply_text(T["ask_new_name_for"].format(username=username))
    elif action == "ugb":
        context.user_data["gb_target"] = {"username": username, "page": page}
        await q.message.reply_text(T["ask_gb_preset"], reply_markup=build_gb_pick_kb())
    elif action == "udays":
        context.user_data["days_target"] = {"username": username, "page": page}
        await q.message.reply_text(T["ask_days_preset"], reply_markup=build_days_pick_kb())


EXPIRING_PRESETS = [1, 3, 7, 15, 30, 60, 90]


def parse_days_range(text: str):
    """'30', '45 gün', '2 ay' ýaly ýazgylary gün sanyna öwürýär."""
    t = text.strip().lower().replace(",", ".")
    t = t.replace("gün", "").replace("gun", "").strip()
    if "ay" in t:
        num_part = t.replace("ay", "").strip()
        try:
            months = float(num_part) if num_part else 1
        except ValueError:
            return None
        return int(round(months * 30))
    try:
        return int(float(t))
    except ValueError:
        return None


def build_expiring_kb():
    rows, row = [], []
    for d in EXPIRING_PRESETS:
        label = T["btn_exp_today"] if d == 1 else f"{d} gün"
        row.append(InlineKeyboardButton(label, callback_data=f"expdays:{d}"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(T["btn_custom_range"], callback_data="expdays:custom")])
    return InlineKeyboardMarkup(rows)


async def show_expiring(message, days: int):
    now_dt = datetime.now(TM_TZ)
    threshold = time.time() + days * 86400
    rows = [r for r in rbac.rows_for(rbac.current()) if r.get("last_seen_expire")]
    rows = [r for r in rows if int(r["last_seen_expire"]) <= threshold]
    rows.sort(key=lambda r: int(r["last_seen_expire"]))

    if not rows:
        await message.reply_text(T["expiring_none"], reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton(T["btn_back"], callback_data="menu:back")]]
        ))
        return

    shown = rows[:40]
    lines = []
    kb_rows = []
    for r in shown:
        dt = datetime.fromtimestamp(int(r["last_seen_expire"]), tz=TM_TZ)
        delta_days = (dt - now_dt).days
        date_str = dt.strftime("%d.%m.%Y")
        if delta_days < 0:
            when = T["expire_passed"].format(date=date_str)
            emoji = "🔴"
        else:
            when = f"{date_str} ({delta_days} gün)"
            emoji = "🟠" if delta_days <= 3 else "🟡"
        lines.append(T["expiring_row"].format(emoji=emoji, username=r["username"], when=when))
        kb_rows.append([InlineKeyboardButton(f"{emoji} {r['username']}", callback_data=f"udetail:0:{r['username']}")])

    text = T["expiring_header"].format(days=days, count=len(rows)) + "\n\n" + "\n".join(lines)
    if len(rows) > len(shown):
        text += T["expiring_more"].format(more=len(rows) - len(shown))
    kb_rows.append([InlineKeyboardButton(T["btn_back"], callback_data="menu:back")])
    await message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb_rows), disable_web_page_preview=True)


async def on_expdays_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    value = q.data.split(":", 1)[1]
    if value == "custom":
        context.user_data["awaiting_expiring_range"] = True
        await q.message.reply_text(T["ask_custom_days"])
        return
    context.user_data.pop("awaiting_expiring_range", None)
    await show_expiring(q.message, int(value))


LIST_PAGE_SIZE = 8


def build_list_kb(page: int):
    rows = rbac.rows_for(rbac.current())
    rows.sort(key=lambda r: r["username"].lower())
    total = len(rows)
    start = page * LIST_PAGE_SIZE
    end = start + LIST_PAGE_SIZE
    chunk = rows[start:end]

    cfg = config.load()
    header = T["list_header"].format(start=start + 1 if chunk else 0, end=min(end, total), total=total)
    text = f"{header}\n{format_last_sync(cfg)}"
    text += f"\n\n{T['list_tap_hint']}" if chunk else f"\n\n{T['list_page_empty']}"

    kb = [
        [InlineKeyboardButton(f"{status_emoji(r['last_seen_status'])} {r['username']}",
                               callback_data=f"udetail:{page}:{r['username']}")]
        for r in chunk
    ]

    nav = []
    if start > 0:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"list:{page - 1}"))
    nav.append(InlineKeyboardButton(T["btn_list_search"], callback_data="menu:search"))
    if end < total:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"list:{page + 1}"))
    kb.append(nav)
    kb.append([InlineKeyboardButton(T["btn_back"], callback_data="menu:back")])
    return text, InlineKeyboardMarkup(kb)


async def on_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not rbac.rows_for(rbac.current()):
        await q.edit_message_text(T["list_empty"], reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton(T["btn_back"], callback_data="menu:back")]]
        ))
        return
    page = int(q.data.split(":", 1)[1])
    text, markup = build_list_kb(page)
    await q.edit_message_text(text, reply_markup=markup, disable_web_page_preview=True)


def _can(perm: str) -> bool:
    a = rbac.current()
    return a is None or a.can(perm)


def filter_kb(kb: InlineKeyboardMarkup) -> InlineKeyboardMarkup:
    """Alt yönetici için yetkisi olmayan düğmeleri gizler (asıl koruma kapıda/API'de; bu yalnızca arayüzdür)."""
    a = rbac.current()
    if a is None or a.is_owner:
        return kb
    rows = []
    for row in kb.inline_keyboard:
        keep = [b for b in row if not b.callback_data or rbac.check_callback(a, b.callback_data, {})[0]]
        if keep:
            rows.append(keep)
    return InlineKeyboardMarkup(rows)


# ---- Açık kullanıcı kartlarını (yalnızca bellekte, en çok 60) kullanıcı değişince kendiliğinden tazele ----
_cards: "OrderedDict[tuple, tuple]" = OrderedDict()


def _track_card(msg, username, page):
    """Gönderilen/düzenlenen kullanıcı kartını kaydeder (bellekte küçük bir LRU). Mesaj değilse (True) sessizce geçer."""
    try:
        cid, mid = msg.chat_id, msg.message_id
    except AttributeError:
        return msg
    _cards[(cid, mid)] = (username, page)
    _cards.move_to_end((cid, mid))
    while len(_cards) > 60:
        _cards.popitem(last=False)
    return msg


async def refresh_open_cards(app, usernames):
    """Sinhron sonrası: bu kullanıcıların açık kartlarını yeni içerikle düzenle (değişmediyse Telegram hata verir, yutulur)."""
    names = set(usernames or ())
    if not names:
        return
    for (cid, mid), (uname, page) in list(_cards.items()):
        if uname not in names:
            continue
        row = db.get(uname)
        if not row:
            _cards.pop((cid, mid), None)
            continue
        try:
            await app.bot.edit_message_text(chat_id=cid, message_id=mid, text=build_user_detail(row),
                                            reply_markup=build_user_detail_kb(uname, page), disable_web_page_preview=True)
        except Exception as e:      # "message is not modified" / silinmiş mesaj: önemli değil
            if "not found" in str(e).lower() or "can't be edited" in str(e).lower():
                _cards.pop((cid, mid), None)


def build_user_detail(row: dict) -> str:
    text = T["user_detail"].format(
        username=row["username"],
        status=format_status(row.get("last_seen_status")),
        expire=format_expire(row.get("last_seen_expire")),
        link=(row.get("media_link") or "-") if _can("drive") else T["rb_hidden"],
        updated=format_utc_local(row.get("updated_at")),
    )
    if row.get("group_name"):
        text += T["x_user_group"].format(group=row["group_name"])
    own, glob = db.custom_count(row["username"]), db.custom_count("*")
    if own or glob:
        text += T["user_detail_custom"].format(own=own, glob=glob)
    return text


def build_user_detail_kb(username: str, page: int):
    return filter_kb(InlineKeyboardMarkup([
        [
            InlineKeyboardButton(T["btn_refresh_user"], callback_data=f"uref:{page}:{username}"),
            InlineKeyboardButton(T["btn_rename_user"], callback_data=f"uren:{page}:{username}"),
        ],
        [
            InlineKeyboardButton(T["btn_set_gb"], callback_data=f"ugb:{page}:{username}"),
            InlineKeyboardButton(T["btn_set_days"], callback_data=f"udays:{page}:{username}"),
        ],
        [
            InlineKeyboardButton(T["x_btn_devices"], callback_data=f"x:d:{username}"),
            InlineKeyboardButton(T["x_btn_access"], callback_data=f"x:a:{username}"),
        ],
        [InlineKeyboardButton(T["x_btn_stop"] + " / " + T["x_btn_start"], callback_data=f"x:ut:{username}")],
        [InlineKeyboardButton(T["btn_user_custom"], callback_data=f"cl:u:{username}")],
        [InlineKeyboardButton(T["btn_delete_user"], callback_data=f"udel:{page}:{username}")],
        [InlineKeyboardButton(T["btn_back"], callback_data=f"list:{page}")],
    ]))


async def on_user_detail_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    action, page_str, username = q.data.split(":", 2)
    page = int(page_str)

    if action == "udetail":
        row = db.get(username)
        back_kb = InlineKeyboardMarkup([[InlineKeyboardButton(T["btn_back"], callback_data=f"list:{page}")]])
        if not row:
            # Marzban'da var ama henüz Drive'a yazılmamış olabilir (arama 🆕) -> şimdi oluştur
            await q.edit_message_text(T["user_syncing_new"])
            cfg = config.load()
            try:
                row = await sync_single(cfg, username)
            except MarzbanNotFound:
                await q.edit_message_text(T["user_not_found_anymore"], reply_markup=back_kb)
                return
            except Exception as e:
                log.error("Detay için sync hatası (%s): %s", username, e)
                status = expire = None
                try:
                    d = await MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"),
                                            cfg.get("marzban_password")).get_user(username)
                    status, expire = d.get("status"), d.get("expire")
                except Exception:
                    pass
                await q.edit_message_text(
                    T["user_detail_marzban_only"].format(username=username, status=format_status(status),
                                                          expire=format_expire(expire), error=_short(e, 500)),
                    reply_markup=error_markup(classify_error(e)) or back_kb)
                return
            if not row:
                await q.edit_message_text(T["user_not_found_anymore"], reply_markup=back_kb)
                return
        _track_card(await q.edit_message_text(build_user_detail(row), reply_markup=build_user_detail_kb(username, page),
                                  disable_web_page_preview=True) or q.message, username, page)

    elif action == "uref":
        rbac.require("drive", username)
        await q.answer(T["health_checking"], show_alert=False)
        cfg = config.load()
        try:
            row = await sync_single(cfg, username)
        except Exception as e:
            log.error("Tek kullanıcı yenileme hatası (%s): %s", username, e)
            await reply_error(q.message, context.application, e)
            return
        if not row:
            await q.message.reply_text(T["user_not_found_anymore"])
            return
        await q.message.reply_text(T["user_refreshed_ok"].format(username=username))
        _track_card(await q.edit_message_text(build_user_detail(row), reply_markup=build_user_detail_kb(username, page),
                                  disable_web_page_preview=True) or q.message, username, page)

    elif action == "udel":
        rbac.require("user_delete", username)
        cfg = config.load()
        row = db.get(username)
        mz_error = None
        try:
            mz = MarzbanClient(cfg["marzban_base_url"], cfg["marzban_username"], cfg["marzban_password"])
            await mz.remove_user(username)
        except MarzbanNotFound:
            pass                                    # panelde zaten yok: kalan dosyayı/kaydı temizle
        except Exception as e:
            mz_error = str(e)
            log.warning("Marzban silme hatası (%s): %s", username, e)
        if mz_error:                                # kullanıcı hâlâ duruyor: dosyasına ve sahipliğine dokunma
            await q.message.reply_text(T["user_delete_marzban_fail"].format(username=username, error=mz_error))
            return
        if row:
            try:
                gd = await sync_mod._make_gdrive(cfg)
                await sync_mod._retire(gd, username, row)
            except Exception as e:
                log.warning("Drive silme hatası (%s): %s", username, e)
            db.delete(username)
        db.custom_clear(username)  # kullanıcı gitti, aýratyn kodlary hem gitsin
        await q.edit_message_text(T["user_deleted_ok"].format(username=username), reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton(T["btn_back"], callback_data=f"list:{page}")]]
        ))


async def on_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    clear_waiting(context)
    cfg = config.load()

    if q.data == "settings:home":
        text, kb = build_settings()
        await q.edit_message_text(text, reply_markup=kb)
    elif q.data == "settings:interval":
        context.user_data["awaiting_interval"] = True
        await q.message.reply_text(T["ask_interval"])
    elif q.data == "settings:marzban":
        context.user_data["awaiting_mz_setup"] = {"step": "url"}
        await q.message.reply_text(T["mzset_intro"].format(
            url=cfg.get("marzban_base_url") or T["not_set"], user=cfg.get("marzban_username") or T["not_set"]))
    elif q.data == "settings:gapi":
        context.user_data["awaiting_gapi"] = True
        await q.message.reply_text(T["gapiset_ask"].format(current=_mask(cfg.get("google_api_key"))))
    elif q.data == "settings:gdrive":
        if cfg.get("gdrive_oauth_client_id") and cfg.get("gdrive_oauth_client_secret"):
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(T["btn_gdrive_same"], callback_data="settings:gdrive_same")],
                [InlineKeyboardButton(T["btn_gdrive_newjson"], callback_data="settings:gdrive_json")],
            ])
            await q.message.reply_text(T["gdrive_choose"], reply_markup=kb)
        else:
            context.user_data["awaiting_oauth_json"] = True
            await q.message.reply_text(T["gdrive_ask_json"])
    elif q.data == "settings:gdrive_json":
        context.user_data["awaiting_oauth_json"] = True
        await q.message.reply_text(T["gdrive_ask_json"])
    elif q.data == "settings:gdrive_same":
        await start_device_flow(q.message, context, cfg["gdrive_oauth_client_id"], cfg["gdrive_oauth_client_secret"])
    elif q.data == "settings:repair":
        context.application.create_task(do_repair(q.message, context.application))
    elif q.data == "settings:force":
        context.application.create_task(do_manual_sync(q.message, context.application, force=True))


# ================= GOOGLE DRIVE OAUTH (TELEGRAM ÜSTI BİLEN) =================

def _extract_oauth_client(data: dict):
    for key in ("installed", "web"):
        if isinstance(data.get(key), dict):
            data = data[key]
            break
    client_id = str(data.get("client_id", "")).strip()
    client_secret = str(data.get("client_secret", "")).strip()
    return client_id, client_secret


async def after_gdrive_connected(msg, app: Application):
    """Yeniden bağlanınca: önce Drive'da yitenleri abatla (başka hesap/client ile bağlanıldıysa
    eski dosyalar 404 verir), sonra senkronu hemen çalıştır."""
    await msg.reply_text(T["gdrive_sync_after"])
    cfg = config.load()
    try:
        rep = await repair_drive(cfg)
        if rep["missing"] or rep["failed"]:
            await msg.reply_text(format_repair(rep))
        result = await run_sync(cfg)
    except Exception as e:
        await reply_error(msg, app, e)
        return
    config.update(last_error_sig=None)
    record_sync_result(result)
    await msg.reply_text(format_sync_done(result))


async def poll_gdrive_token(msg, client_id: str, client_secret: str, device_code: str,
                             interval: int, expires_in: int, app: Application | None = None):
    deadline = time.time() + expires_in
    async with httpx.AsyncClient(timeout=20) as client:
        while time.time() < deadline:
            await asyncio.sleep(interval)
            try:
                resp = await client.post(GDRIVE_TOKEN_URL, data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "device_code": device_code,
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                })
                payload = resp.json()
            except Exception as e:
                log.warning("Google OAuth polling hatası: %s", e)
                continue

            if resp.status_code == 200:
                refresh_token = payload.get("refresh_token")
                if not refresh_token:
                    await msg.edit_text(T["gdrive_no_refresh_token"])
                    return
                config.update(
                    gdrive_auth_mode="oauth",
                    gdrive_oauth_client_id=client_id,
                    gdrive_oauth_client_secret=client_secret,
                    gdrive_oauth_refresh_token=refresh_token,
                    gdrive_needs_reauth=False,
                )
                await msg.edit_text(T["gdrive_connected"])
                if app is not None:
                    await after_gdrive_connected(msg, app)
                return

            err = payload.get("error")
            if err == "authorization_pending":
                continue
            elif err == "slow_down":
                interval += 5
                continue
            else:
                await msg.edit_text(T["gdrive_device_code_fail"].format(error=str(payload)))
                return
    await msg.edit_text(T["gdrive_timeout"])


async def start_device_flow(message, context: ContextTypes.DEFAULT_TYPE, client_id: str, client_secret: str):
    """Google device-code akışını başlatır (JSON yüklenince ya da kayıtlı client ile)."""
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(GDRIVE_DEVICE_CODE_URL, data={"client_id": client_id, "scope": GDRIVE_SCOPE})
    except Exception as e:
        await message.reply_text(T["gdrive_device_code_fail"].format(error=str(e)))
        return
    if r.status_code != 200:
        await message.reply_text(T["gdrive_device_code_fail"].format(error=r.text))
        return

    info = r.json()
    verification_url = info.get("verification_url") or info.get("verification_uri")
    msg = await message.reply_text(T["gdrive_waiting"].format(url=verification_url, code=info["user_code"]))
    context.application.create_task(
        poll_gdrive_token(msg, client_id, client_secret, info["device_code"],
                          info.get("interval", 5), info.get("expires_in", 1800), context.application)
    )


async def recv_oauth_json_doc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Onboarding dışında, ⚙️ Sazlamalar -> 🔐 Google Drive birikdirmesi sonrası
    gönderilen OAuth Client JSON dosyasını yakalar. Bekleniyor değilse dokunmaz."""
    if not context.user_data.get("awaiting_oauth_json"):
        return
    context.user_data["awaiting_oauth_json"] = False

    doc = update.message.document
    if not doc or not doc.file_name.endswith(".json"):
        await update.message.reply_text(T["gdrive_json_invalid"])
        return

    file = await doc.get_file()
    buf = io.BytesIO()
    await file.download_to_memory(buf)
    try:
        data = json.loads(buf.getvalue().decode("utf-8"))
    except Exception:
        await update.message.reply_text(T["gdrive_json_invalid"])
        return

    client_id, client_secret = _extract_oauth_client(data)
    if not client_id or not client_secret:
        await update.message.reply_text(T["gdrive_json_invalid"])
        return

    await start_device_flow(update.message, context, client_id, client_secret)


# ================= GÖZEGÇILIK (İZLEME) =================

WATCH_PRESETS = [30, 60, 120, 300, 600, 1800, 3600]


def build_watch_view():
    cfg = config.load()
    enabled = bool(cfg.get("watch_enabled"))
    text = T["watch_menu"].format(
        state=T["watch_on"] if enabled else T["watch_off"],
        user=cfg.get("watch_username") or T["watch_none"],
        interval=fmt_seconds(cfg.get("watch_interval_seconds")),
        notify=T["watch_notify_on_label"] if cfg.get("watch_notify") else T["watch_notify_off_label"],
        last_check=format_relative_time(cfg.get("watch_last_check_at")) or T["watch_never"],
        last_change=format_relative_time(cfg.get("watch_last_change_at")) or T["watch_never"],
    )
    status = cfg.get("watch_last_status")
    if status and status != "ok":
        text += "\n\n⚠️ " + _short(status, 300)
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(T["btn_watch_toggle_off"] if enabled else T["btn_watch_toggle_on"],
                              callback_data="watch:toggle")],
        [InlineKeyboardButton(T["btn_watch_user"], callback_data="watch:user"),
         InlineKeyboardButton(T["btn_watch_interval"], callback_data="watch:interval")],
        [InlineKeyboardButton(T["btn_watch_notify_on"] if cfg.get("watch_notify") else T["btn_watch_notify_off"],
                              callback_data="watch:notify")],
        [InlineKeyboardButton(T["btn_watch_check"], callback_data="watch:check")],
        [InlineKeyboardButton(T["btn_back"], callback_data="settings:home")],
    ])
    return text, kb


def build_watch_interval_kb():
    rows, row = [], []
    for sec in WATCH_PRESETS:
        row.append(InlineKeyboardButton(fmt_seconds(sec), callback_data=f"watchint:{sec}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(T["btn_custom_range"], callback_data="watchint:custom")])
    return InlineKeyboardMarkup(rows)


def reschedule_watch(app: Application):
    """watch_job'u config'e göre kurar/kaldırır (açık + kullanıcı seçili ise çalışır)."""
    scheduler: AsyncIOScheduler = app.bot_data["scheduler"]
    try:
        scheduler.remove_job("watch_job")
    except Exception:
        pass
    cfg = config.load()
    if cfg.get("watch_enabled") and cfg.get("watch_username"):
        scheduler.add_job(scheduled_watch, "interval", seconds=max(30, int(cfg.get("watch_interval_seconds") or 600)),
                          args=[app], id="watch_job", replace_existing=True,
                          max_instances=1, coalesce=True, misfire_grace_time=60)


async def apply_watch_interval(message, app: Application, seconds: int):
    config.update(watch_interval_seconds=seconds)
    reschedule_watch(app)
    await message.reply_text(T["watch_interval_set"].format(interval=fmt_seconds(seconds)))
    text, kb = build_watch_view()
    await message.reply_text(text, reply_markup=kb)


async def apply_watch_user(message, app: Application, name: str):
    """İzlenecek kullanıcıyı kaydeder; imzayı sıfırlayıp hemen başlangıç değeri alır."""
    wid = None
    try:
        wid = {r["username"]: r["id"] for r in await _mzc().users_index()}.get(name)
    except Exception:
        pass
    config.update(watch_username=name, watch_user_id=wid, watch_last_sig=None, watch_last_status=None)
    await message.reply_text(T["watch_user_set"].format(name=name))
    if config.load().get("watch_enabled"):
        reschedule_watch(app)
    await run_watch_check(app, manual=True)  # başlangıç imzasını alır
    text, kb = build_watch_view()
    await message.reply_text(text, reply_markup=kb)


async def handle_watch_user_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    cfg = config.load()
    mz = MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"), cfg.get("marzban_password"))
    try:
        if valid_username(name) and await mz.get_user_or_none(name):
            await apply_watch_user(update.message, context.application, name)
            return
        users = await mz.list_users()
    except Exception as e:
        await reply_error(update.message, context.application, e)
        return

    qn = db.normalize(name)
    cands = sorted(u["username"] for u in users if qn and qn in db.normalize(u["username"]))[:8]
    if not cands:
        await update.message.reply_text(T["watch_user_not_found"].format(name=name))
        context.user_data["awaiting_watch_user"] = True
        return
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(c, callback_data=f"wpick:{c}")] for c in cands])
    await update.message.reply_text(T["watch_user_similar"].format(name=name), reply_markup=kb)


async def run_watch_check(app: Application, manual: bool = False):
    """Tek gözegçilik turu. (kod, metin) döner.
    - İzlenen kullanıcının LINK imzası alınır (1 hafif istek).
    - İlk sefer: başlangıç değeri kaydedilir. Değişmediyse hiçbir şey yapılmaz.
    - Değiştiyse: run_sync(force=True) ile HEPSİ yenilenir; imza sadece sync BAŞARILI olursa
      güncellenir (hata olursa bir sonraki turda tekrar denenir)."""
    cfg = config.load()
    if not manual and (not cfg.get("watch_enabled") or not cfg.get("onboarding_done")):
        return "off", ""
    name = cfg.get("watch_username")
    if not name:
        return "no_user", T["watch_need_user"]

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        sig = await fetch_watch_signature(cfg)
    except Exception as e:
        err = _short(e, 300)
        config.update(watch_last_check_at=now_iso, watch_last_status=err)
        if not manual and cfg.get("watch_notify") and cfg.get("watch_last_status") != err:
            for admin_id in cfg.get("admin_ids") or []:
                try:
                    await app.bot.send_message(admin_id, T["watch_notify_error"].format(name=name, error=err),
                                               reply_markup=error_markup(classify_error(e)))
                except Exception as ex:
                    log.warning("Watch hata bildirimi gönderilemedi: %s", ex)
        return "error", T["watch_res_error"].format(error=err)

    config.update(watch_last_check_at=now_iso, watch_last_status="ok")
    if sig is None:
        return "nolinks", T["watch_res_nolinks"]
    old = cfg.get("watch_last_sig")
    if not old:
        config.update(watch_last_sig=sig)
        return "baseline", T["watch_res_baseline"]
    if sig == old:
        return "unchanged", T["watch_res_unchanged"]

    # ---- içerik değişti: HEPSİNİ yenile ----
    if cfg.get("gdrive_needs_reauth"):
        return "error", T["gdrive_reauth_needed"]  # imza güncellenmez; bağlanınca tekrar tetiklenir
    try:
        result = await run_sync(cfg, force=True)
    except Exception as e:
        log.error("Gözegçilik sync hatası: %s", e)
        if manual:
            return "error", T["watch_res_error"].format(error=_short(e, 300))
        await notify_error_once(app, e)
        return "error", ""

    config.update(watch_last_sig=sig, watch_last_change_at=now_iso, gdrive_needs_reauth=False, last_error_sig=None)
    record_sync_result(result)
    summary = T["watch_summary_line"].format(**{k: result.get(k, 0) for k in
                                                 ("added", "updated", "recreated", "refreshed", "removed")})
    summary += format_sync_extra({k: v for k, v in result.items() if k not in ("recreated", "refreshed")})
    if not manual and cfg.get("watch_notify"):
        for admin_id in cfg.get("admin_ids") or []:
            try:
                await app.bot.send_message(admin_id, T["watch_notify_changed"].format(name=name, summary=summary))
            except Exception as ex:
                log.warning("Watch bildirimi gönderilemedi: %s", ex)
    return "changed", T["watch_res_changed"].format(summary=summary)


async def on_watch_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data
    clear_waiting(context)
    app = context.application

    if data == "watch:open":
        text, kb = build_watch_view()
        await q.edit_message_text(text, reply_markup=kb)

    elif data == "watch:toggle":
        cfg = config.load()
        if cfg.get("watch_enabled"):
            config.update(watch_enabled=False)
            reschedule_watch(app)
            await q.message.reply_text(T["watch_disabled_msg"])
        else:
            if not cfg.get("watch_username"):
                await q.message.reply_text(T["watch_need_user"])
            else:
                config.update(watch_enabled=True, watch_last_sig=None, watch_last_status=None)
                reschedule_watch(app)
                await run_watch_check(app, manual=True)  # başlangıç imzası
                await q.message.reply_text(T["watch_enabled_msg"])
        text, kb = build_watch_view()
        await q.message.reply_text(text, reply_markup=kb)

    elif data == "watch:user":
        context.user_data["awaiting_watch_user"] = True
        await q.message.reply_text(T["watch_ask_user"])

    elif data == "watch:interval":
        context.user_data["awaiting_watch_interval"] = True
        await q.message.reply_text(T["watch_ask_interval"], reply_markup=build_watch_interval_kb())

    elif data == "watch:notify":
        config.update(watch_notify=not config.load().get("watch_notify"))
        text, kb = build_watch_view()
        await q.edit_message_text(text, reply_markup=kb)

    elif data == "watch:check":
        await q.message.reply_text(T["watch_checking"])
        async def _go():
            _, text = await run_watch_check(app, manual=True)
            await q.message.reply_text(text or T["watch_res_unchanged"])
        app.create_task(_go())

    elif data.startswith("watchint:"):
        value = data.split(":", 1)[1]
        if value == "custom":
            context.user_data["awaiting_watch_interval"] = True
            await q.message.reply_text(T["watch_ask_interval"])
        else:
            await apply_watch_interval(q.message, app, int(value))

    elif data.startswith("wpick:"):
        await apply_watch_user(q.message, app, data.split(":", 1)[1])


# ================= GOŞMAÇA KODLAR (özel proxy linkleri) =================

CL_PAGE = 6
CL_MAX_ITEMS = 3000
CL_MODES = ["ask", "append", "replace", "byname"]


def _cl_mode_label(mode: str) -> str:
    return T.get(f"cl_mode_{mode}", T["cl_mode_ask"])


def _targets_label(targets: list) -> str:
    if targets == ["*"]:
        return T["cl_target_all"]
    names = ", ".join(targets[:5]) + ("…" if len(targets) > 5 else "")
    return T["cl_target_users"].format(n=len(targets), names=names)


async def _safe_edit(q, text: str, kb=None, **kw):
    """edit_message_text: 'Message is not modified' hatasını yutar."""
    try:
        await q.edit_message_text(text, reply_markup=kb, **kw)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


def build_cl_home():
    cfg = config.load()
    st = db.custom_stats()
    mode = cfg.get("custom_default_mode", "ask")
    inactive = bool(cfg.get("custom_include_inactive"))
    text = T["cl_home"].format(
        glob=st["global"], own=st["user_links"], users=st["users"], mode=_cl_mode_label(mode),
        inactive=T["cl_inactive_yes"] if inactive else T["cl_inactive_no"],
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(T["btn_cl_add_all"], callback_data="cl:add:*")],
        [InlineKeyboardButton(T["btn_cl_add_sel"], callback_data="cl:add:sel")],
        [InlineKeyboardButton(T["btn_cl_list_all"], callback_data="cl:list:*:0")],
        [InlineKeyboardButton(T["btn_cl_finduser"], callback_data="cl:finduser")],
        [InlineKeyboardButton(T["btn_cl_clear_all"], callback_data="cl:clear:*")],
        [InlineKeyboardButton(T["btn_cl_mode"].format(mode=_cl_mode_label(mode)), callback_data="cl:mode")],
        [InlineKeyboardButton(T["btn_cl_inactive"].format(
            state=T["cl_inactive_yes"] if inactive else T["cl_inactive_no"]), callback_data="cl:inactive")],
        [InlineKeyboardButton(T["btn_back"], callback_data="menu:back")],
    ])
    return text, kb


def build_cl_user_view(username: str):
    text = T["cl_user_view"].format(username=username, own=db.custom_count(username), glob=db.custom_count("*"))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(T["btn_cl_add"], callback_data=f"cl:add:u:{username}"),
         InlineKeyboardButton(T["btn_cl_view"], callback_data=f"cl:list:{username}:0")],
        [InlineKeyboardButton(T["btn_cl_clear_user"], callback_data=f"cl:clear:{username}")],
        [InlineKeyboardButton(T["btn_back"], callback_data=f"udetail:0:{username}")],
    ])
    return text, kb


def build_cl_list(scope: str, page: int):
    rows = db.custom_list(scope)
    total = len(rows)
    pages = max(1, (total + CL_PAGE - 1) // CL_PAGE)
    page = min(max(page, 0), pages - 1)
    chunk = rows[page * CL_PAGE:(page + 1) * CL_PAGE]
    if scope == "*":
        title = T["cl_list_title_all"].format(total=total, page=page + 1, pages=pages)
        add_cb, back_cb = "cl:add:*", "cl:home"
    else:
        title = T["cl_list_title_user"].format(username=scope, total=total, page=page + 1, pages=pages)
        add_cb, back_cb = f"cl:add:u:{scope}", f"cl:u:{scope}"
    if not rows:
        text = title + "\n\n" + T["cl_list_empty"]
    else:
        lines = []
        for r in chunk:
            remark = (r.get("remark") or "-")
            remark = remark if len(remark) <= 40 else remark[:39] + "…"
            lines.append(f"#{r['id']} {r.get('label') or r.get('proto')} — {remark} ({r.get('endpoint')})")
        text = title + "\n\n" + "\n".join(lines) + "\n\n" + T["cl_list_hint"]
    kb = []
    for r in chunk:
        kb.append([
            InlineKeyboardButton(f"#{r['id']} {(r.get('label') or r.get('proto') or '')[:22]}", callback_data=f"cl:show:{r['id']}"),
            InlineKeyboardButton("✏️", callback_data=f"cl:edit:{r['id']}"),
            InlineKeyboardButton("🗑", callback_data=f"cl:del:{r['id']}:{page}"),
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️", callback_data=f"cl:list:{scope}:{page - 1}"))
    nav.append(InlineKeyboardButton(T["btn_cl_add"], callback_data=add_cb))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("▶️", callback_data=f"cl:list:{scope}:{page + 1}"))
    kb.append(nav)
    kb.append([InlineKeyboardButton(T["btn_back"], callback_data=back_cb)])
    return text, InlineKeyboardMarkup(kb)


def cl_progress_kb():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(T["btn_cl_done"], callback_data="cl:done"),
        InlineKeyboardButton(T["btn_cl_cancel"], callback_data="cl:cancel"),
    ]])


async def cl_start_codes(message, context: ContextTypes.DEFAULT_TYPE, targets: list):
    context.user_data["cl_add"] = {"targets": targets, "items": [], "keys": set(), "bad": [], "warn": []}
    context.user_data["awaiting_cl_codes"] = True
    await message.reply_text(T["cl_ask_codes"].format(targets=_targets_label(targets)), reply_markup=cl_progress_kb())


async def cl_receive(message, context: ContextTypes.DEFAULT_TYPE, text: str):
    """Gelen metni/dosyayı ayrıştırıp biriktirir (birçok mesaj gönderilebilir)."""
    st = context.user_data.get("cl_add")
    if not st:
        context.user_data.pop("awaiting_cl_codes", None)
        await message.reply_text(T["cl_session_lost"])
        return
    r = links.parse_many(text)
    ok, dups = 0, r["dups"]
    for p in r["ok"]:
        if p["link"] in st["keys"]:
            dups += 1
            continue
        if len(st["items"]) >= CL_MAX_ITEMS:
            break
        st["keys"].add(p["link"])
        st["items"].append(p)
        ok += 1
        for w in p.get("warn") or []:
            if len(st["warn"]) < 20:
                st["warn"].append(f"{p.get('remark') or p.get('endpoint')}: {w}")
    st["bad"].extend(r["bad"][: max(0, 50 - len(st["bad"]))])
    n_bad = len(r["bad"])
    await message.reply_text(
        T["cl_progress"].format(
            ok=ok, total=len(st["items"]),
            bad=T["cl_progress_bad"].format(n=n_bad) if n_bad else "",
            dups=T["cl_progress_dups"].format(n=dups) if dups else "",
        ),
        reply_markup=cl_progress_kb(),
    )


async def cl_receive_doc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc or (doc.file_size or 0) > 2 * 1024 * 1024:
        await update.message.reply_text(T["cl_doc_bad"])
        return
    try:
        file = await doc.get_file()
        buf = io.BytesIO()
        await file.download_to_memory(buf)
        text = buf.getvalue().decode("utf-8-sig", errors="replace")
    except Exception as e:
        log.warning("Goşmaça kod faýly okalmady: %s", e)
        await update.message.reply_text(T["cl_doc_bad"])
        return
    await cl_receive(update.message, context, text)


async def cl_done(message, context: ContextTypes.DEFAULT_TYPE):
    st = context.user_data.get("cl_add")
    if not st:
        await message.reply_text(T["cl_session_lost"])
        return
    if not st["items"]:
        await message.reply_text(T["cl_nothing"], reply_markup=cl_progress_kb())
        return
    default = config.load().get("custom_default_mode", "ask")
    if default in ("append", "replace", "byname"):
        await cl_apply(message, context, default)
        return
    kinds = Counter(p["label"] for p in st["items"])
    kinds_txt = "\n".join(f"• {k} × {n}" for k, n in kinds.most_common(12))
    warn = T["cl_preview_warn"].format(lines="; ".join(st["warn"][:3])) if st["warn"] else ""
    bad = ""
    if st["bad"]:
        bad = T["cl_preview_bad"].format(lines="\n".join(f"• {raw} — {err}" for raw, err in st["bad"][:5]))
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(_cl_mode_label("append"), callback_data="cl:apply:append")],
        [InlineKeyboardButton(_cl_mode_label("replace"), callback_data="cl:apply:replace")],
        [InlineKeyboardButton(_cl_mode_label("byname"), callback_data="cl:apply:byname")],
        [InlineKeyboardButton(T["btn_cl_cancel"], callback_data="cl:cancel")],
    ])
    await message.reply_text(
        T["cl_preview"].format(total=len(st["items"]), kinds=kinds_txt, warn=warn, bad=bad,
                               targets=_targets_label(st["targets"])),
        reply_markup=kb,
    )


async def cl_apply(message, context: ContextTypes.DEFAULT_TYPE, mode: str):
    st = context.user_data.pop("cl_add", None)
    context.user_data.pop("awaiting_cl_codes", None)
    if not st or not st["items"] or mode not in ("append", "replace", "byname"):
        await message.reply_text(T["cl_session_lost"])
        return
    if mode in ("replace", "byname"):
        await asyncio.to_thread(db.backup, 0, 20, True)  # silmeden önce zorunlu yedek
    res = await asyncio.to_thread(db.custom_add, st["targets"], st["items"], mode)
    text = T["cl_saved"].format(**res)
    if st["bad"]:
        text += "\n" + T["cl_progress_bad"].format(n=len(st["bad"])).strip(" ·")
    await message.reply_text(text)
    context.application.create_task(run_custom_apply(message, context.application, st["targets"]))


async def run_custom_apply(message, app: Application, scopes: list):
    """Kod değişince etkilenen kullanıcıların Drive dosyalarını günceller (arka planda).
    Başarısız olursa değişiklik DB'de kalır; bir sonraki otomatik senkron uygular."""
    await message.reply_text(T["cl_applying"])
    cfg = config.load()
    try:
        res = await apply_custom(cfg, scopes)
    except Exception as e:
        log.error("Goşmaça kod uygulama hatası: %s", e)
        await reply_error(message, app, e)
        return
    extra = format_sync_extra({"failed": res.get("failed", 0), "errors": res.get("errors") or []})
    await message.reply_text(T["cl_applied"].format(
        updated=res.get("updated", 0), added=res.get("added", 0), recreated=res.get("recreated", 0), extra=extra))


async def cl_handle_targets_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    names = [n for n in re.split(r"[\s,;]+", update.message.text.strip()) if n]
    cfg = config.load()
    mz = MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"), cfg.get("marzban_password"))
    try:
        users = await mz.list_users()
    except Exception as e:
        await reply_error(update.message, context.application, e)
        return
    exact = {u["username"]: u["username"] for u in users}
    lower = {u["username"].lower(): u["username"] for u in users}
    found, unknown = [], []
    for n in names:
        real = exact.get(n) or lower.get(n.lower())
        if real:
            if real not in found:
                found.append(real)
        else:
            unknown.append(n)
    if unknown:
        await update.message.reply_text(T["cl_targets_unknown"].format(names=", ".join(unknown[:10])))
    if not found:
        await update.message.reply_text(T["cl_targets_none"])
        context.user_data["awaiting_cl_targets"] = True
        return
    await cl_start_codes(update.message, context, found[:200])


async def cl_handle_edit_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = context.user_data.pop("awaiting_cl_edit")
    r = links.parse_many(update.message.text)
    if len(r["ok"]) != 1 or r["bad"]:
        err = r["bad"][0][1] if r["bad"] else "1 kod gerek"
        await update.message.reply_text(T["cl_edit_invalid"].format(error=err))
        context.user_data["awaiting_cl_edit"] = target
        return
    p = r["ok"][0]
    link_id = target["id"]
    try:
        updated = await asyncio.to_thread(db.custom_update, link_id, p)
    except ValueError:
        await update.message.reply_text(T["cl_edit_dup"])
        context.user_data["awaiting_cl_edit"] = target
        return
    if not updated:
        await update.message.reply_text(T["cl_not_found"])
        return
    row = db.custom_get(link_id)
    await update.message.reply_text(T["cl_edit_ok"].format(id=link_id, label=p["label"]))
    if row:
        context.application.create_task(run_custom_apply(update.message, context.application, [row["scope"]]))


async def cl_handle_finduser_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    name = update.message.text.strip()
    cfg = config.load()
    mz = MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"), cfg.get("marzban_password"))
    try:
        users = await mz.list_users()
    except Exception as e:
        await reply_error(update.message, context.application, e)
        return
    qn = db.normalize(name)
    exact = [u["username"] for u in users if u["username"].lower() == name.lower()]
    cands = exact or sorted(u["username"] for u in users if qn and qn in db.normalize(u["username"]))[:8]
    if not cands:
        await update.message.reply_text(T["cl_user_not_found"].format(name=name))
        context.user_data["awaiting_cl_finduser"] = True
        return
    if len(cands) == 1:
        text, kb = build_cl_user_view(cands[0])
        await update.message.reply_text(text, reply_markup=kb)
        return
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(c, callback_data=f"cl:u:{c}")] for c in cands])
    await update.message.reply_text(T["watch_user_similar"].format(name=name), reply_markup=kb)


async def on_cl_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    parts = q.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    app = context.application

    if action == "home":
        clear_waiting(context)
        text, kb = build_cl_home()
        await _safe_edit(q, text, kb)

    elif action == "add":
        clear_waiting(context)
        kind = parts[2]
        if kind == "*":
            await cl_start_codes(q.message, context, ["*"])
        elif kind == "u" and len(parts) > 3:
            await cl_start_codes(q.message, context, [parts[3]])
        else:  # sel
            context.user_data["awaiting_cl_targets"] = True
            await q.message.reply_text(T["cl_ask_targets"])

    elif action == "list":
        text, kb = build_cl_list(parts[2], int(parts[3]))
        await _safe_edit(q, text, kb)

    elif action == "show":
        row = db.custom_get(int(parts[2]))
        if not row:
            await q.message.reply_text(T["cl_not_found"])
            return
        head = T["cl_show"].format(id=row["id"], label=row.get("label") or row.get("proto"), endpoint=row.get("endpoint"))
        await q.message.reply_text(f"{html.escape(head)}\n\n<code>{html.escape(row['link'])}</code>",
                                   parse_mode="HTML", disable_web_page_preview=True)

    elif action == "del":
        row = db.custom_delete(int(parts[2]))
        if not row:
            await q.message.reply_text(T["cl_not_found"])
            return
        text, kb = build_cl_list(row["scope"], int(parts[3]))
        await _safe_edit(q, text, kb)
        await q.message.reply_text(T["cl_deleted"].format(id=row["id"]))
        app.create_task(run_custom_apply(q.message, app, [row["scope"]]))

    elif action == "edit":
        row = db.custom_get(int(parts[2]))
        if not row:
            await q.message.reply_text(T["cl_not_found"])
            return
        clear_waiting(context)
        context.user_data["awaiting_cl_edit"] = {"id": row["id"]}
        await q.message.reply_text(T["cl_ask_edit"].format(id=row["id"], label=row.get("label") or row.get("proto")))

    elif action == "clear":
        scope = parts[2]
        n = db.custom_count(scope)
        if not n:
            await q.message.reply_text(T["cl_list_empty"])
            return
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(T["btn_cl_confirm_clear"], callback_data=f"cl:clearok:{scope}"),
            InlineKeyboardButton(T["btn_cl_cancel"], callback_data="cl:home"),
        ]])
        await q.message.reply_text(T["cl_confirm_clear"].format(
            scope=T["cl_scope_all"] if scope == "*" else scope, n=n), reply_markup=kb)

    elif action == "clearok":
        scope = parts[2]
        await asyncio.to_thread(db.backup, 0, 20, True)
        n = await asyncio.to_thread(db.custom_clear, scope)
        await _safe_edit(q, T["cl_cleared"].format(n=n))
        app.create_task(run_custom_apply(q.message, app, [scope]))

    elif action == "u":
        clear_waiting(context)
        text, kb = build_cl_user_view(parts[2])
        await _safe_edit(q, text, kb)

    elif action == "finduser":
        clear_waiting(context)
        context.user_data["awaiting_cl_finduser"] = True
        await q.message.reply_text(T["cl_ask_finduser"])

    elif action == "mode":
        cur = config.load().get("custom_default_mode", "ask")
        nxt = CL_MODES[(CL_MODES.index(cur) + 1) % len(CL_MODES)] if cur in CL_MODES else "ask"
        config.update(custom_default_mode=nxt)
        text, kb = build_cl_home()
        await _safe_edit(q, text, kb)

    elif action == "inactive":
        new = not config.load().get("custom_include_inactive")
        config.update(custom_include_inactive=new)
        text, kb = build_cl_home()
        await _safe_edit(q, text, kb)
        await q.message.reply_text(T["cl_inactive_changed"].format(
            state=T["cl_inactive_yes"] if new else T["cl_inactive_no"]))
        app.create_task(run_custom_apply(q.message, app, ["*"]))

    elif action == "done":
        await cl_done(q.message, context)

    elif action == "apply":
        await cl_apply(q.message, context, parts[2])

    elif action == "cancel":
        clear_waiting(context)
        await q.message.reply_text(T["cl_cancelled"])


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Tüm dosya mesajlarının tek girişi: OAuth JSON ya da goşmaça kod .txt faýly."""
    if context.user_data.get("awaiting_oauth_json"):
        await recv_oauth_json_doc(update, context)
    elif context.user_data.get("awaiting_cl_codes"):
        await cl_receive_doc(update, context)


# ================= ZAMANLANMIŞ GÖREV =================

def reschedule(app: Application, minutes: int):
    """Sadece 'sync_job'u yeniden kurar (gözegçilik işine dokunmaz)."""
    scheduler: AsyncIOScheduler = app.bot_data["scheduler"]
    scheduler.add_job(scheduled_sync, "interval", minutes=minutes, args=[app], id="sync_job",
                      replace_existing=True, max_instances=1, coalesce=True)


async def scheduled_sync(app: Application):
    cfg = config.load()
    if not cfg.get("onboarding_done"):
        return
    if cfg.get("gdrive_needs_reauth"):
        # zaten adminlere haber verildi, yeniden bağlanana kadar sessizce bekle
        return
    try:
        result = await run_sync(cfg)
        if result.get("paused"):
            await panel_link.heartbeat(cfg)
            return
        record_sync_result(result)
        await panel_link.heartbeat(config.load(), result, gdrive_ok=True)
        await refresh_open_cards(app, [u for (u, _p) in list(_cards.values())])
        if cfg.get("last_error_sig"):
            config.update(last_error_sig=None)  # sorun düzeldi, sonraki hata yine bildirilsin
        log.info("Otomatik senkron: %s", {k: v for k, v in result.items() if k != "errors"})
        if result.get("failed") or result.get("recreated"):
            log.warning("Senkron uyarıları: recreated=%s failed=%s %s",
                        result.get("recreated"), result.get("failed"), result.get("errors"))
    except Exception as e:
        log.error("Senkron hatası: %s", e)
        await panel_link.heartbeat(config.load(), gdrive_ok=False, gdrive_error=e)
        await notify_error_once(app, e)  # reauth ise reauth bildirimi, değilse hata türüne göre düğmeli mesaj


def _mzc() -> MarzbanClient:
    c = config.load()
    return MarzbanClient(c["marzban_base_url"], c["marzban_username"], c["marzban_password"])


async def notify_admins(app: Application, text: str):
    for aid in config.load().get("admin_ids") or []:
        try:
            await app.bot.send_message(aid, text)
        except Exception as e:
            log.debug("Admin bildirimi gitmedi (%s): %s", aid, e)


_restore_state = {"done": False}
_poll_state = {"boot": "", "seq": 0, "ev": 0, "known": False}


async def relay_events(app: Application):
    """Erişim olayları (süre doldu / saat dışı / geri açıldı) -> admin bildirimi."""
    for ev in await panel_link.fetch_events():
        if not config.load().get("access_notify", True):
            continue
        key = f"x_ev_{ev['type']}"
        if key in T and ev.get("username"):
            await notify_admins(app, T[key].format(user=ev["username"], detail=ev.get("detail") or ""))


async def scheduled_panel(app: Application):
    """Panel ayarlarını eşitle (panelde sürüm değiştiğinde ya da 5 dakikada bir güvenlik turu olarak)."""
    try:
        r = await panel_link.sync_settings()
        cfg = config.load()
        if (not cfg.get("onboarding_done") and cfg.get("google_api_key") and cfg.get("marzban_base_url")
                and (cfg.get("gdrive_oauth_refresh_token") or cfg.get("service_account_path"))):
            cfg = config.update(onboarding_done=True)      # Drive bilgileri panelden girildi: sihirbaz gerekmez
        lang.set_language(cfg.get("bot_language"))
        if not _restore_state["done"] and (cfg.get("onboarding_done") or cfg.get("google_api_key")):
            # açılışta panele ulaşılamadıysa ya da data.db sonradan boş kaldıysa: ayna geri yüklemesi başarana kadar tekrar denenir
            try:
                res = await restore_if_empty(cfg)
                if res is not None or db.db_stats()["subscriptions"] > 0:
                    _restore_state["done"] = True
            except Exception as e:
                log.debug("Ayna geri yükleme tekrar denemesi: %s", e)
        if r.get("token_changed"):
            await notify_admins(app, T["x_token_changed"])
            await asyncio.sleep(2)
            log.warning("Bot belirteci panelden değişti: yeniden başlatılıyor.")
            os.execv(sys.executable, [sys.executable] + sys.argv)
        if r.get("pulled") and r.get("changed"):
            keys = set(r["changed"])
            if keys & {"update_interval_minutes"}:
                reschedule(app, cfg["update_interval_minutes"])
            if keys & {"watch_enabled", "watch_interval_seconds", "watch_username"}:
                reschedule_watch(app)
        cfg = config.load()
        if not drive_configured(cfg):           # senkron yokken de panel botun çalıştığını görsün
            await panel_link.heartbeat(cfg)
        if (r.get("refresh") or cfg.get("refresh_pending")) and cfg.get("onboarding_done") and cfg.get("enabled", True):
            # Happ ayarı vb. panelde değişti -> Drive dosyaları yenilenir (sadece içeriği değişenler yazılır)
            log.info("Panelden yenileme isteği: Drive dosyaları güncelleniyor.")
            # açılıştan sonraki ilk tur Drive içeriğine güvenmez: hepsini yeniden yazar (linkler aynı kalır)
            res = await run_sync(cfg, force=bool(cfg.get("rewrite_pending")))
            if not res.get("paused"):
                record_sync_result(res)
                if not res.get("failed") or not config.load().get("refresh_pending"):
                    config.update(rewrite_pending=False)
    except Exception as e:
        log.warning("Panel eşitleme hatası: %s", e)


async def scheduled_memory(app: Application):
    """Bellek bütçesi bekçisi (30 sn): eşik aşılırsa çöp + allocator arenaları bırakılır."""
    import membudget
    if membudget.pressure():
        freed = await asyncio.to_thread(membudget.relieve)
        log.info("Bellek bütçesi: %.0f MB kullanımda, %.0f MB bırakıldı", membudget.rss_mb(), freed)


async def poll_loop(app: Application):
    """Uzun sorguyu sürekli döndürür: biri bitince hemen yenisi başlar (tek eşzamanlı istek, zamanlayıcı yok)."""
    while True:
        t0 = time.monotonic()
        try:
            await scheduled_poll(app)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("poll döngüsü hatası: %s", e)
        # uzun sorgu ~25 sn sürer; hemen dönen (değişiklik/hata) turlarda araya 4 sn koy: sıkı döngüye girmesin
        await asyncio.sleep(0.5 if time.monotonic() - t0 > 5 else 4)


async def scheduled_poll(app: Application):
    """AKILLI SENKRON: panele 15 sn'de bir tek hafif soru ('ne değişti?'). Panel yanıtı bellekten verir (DB'ye dokunmaz).
    Kullanıcı eklendi/düzenlendi/silindi -> yalnızca o kullanıcının Drive dosyası güncellenir.
    Host / çekirdek ayarı / grup değişti -> hepsi (sadece içeriği değişenler yazılır).
    Ayar sürümü değiştiyse ayarlar çekilir, yeni erişim olayı varsa adminlere bildirilir."""
    st = _poll_state
    cfg = config.load()
    if not (cfg.get("marzban_base_url") and cfg.get("marzban_username") and cfg.get("marzban_password")):
        return
    if time.monotonic() < st.get("skip_until", 0):
        return                                              # panel yanıt vermiyor: üstel bekleme (5 sn → en çok 5 dk)
    try:
        # UZUN SORGU: panel değişiklik olana ya da 25 sn dolana kadar yanıtı tutar → boştayken ~25 sn'de bir istek
        d = await panel_link.mz_client(cfg).poll(rev=cfg.get("panel_revision") or 0, feed=st["seq"], ev=st["ev"], boot=st["boot"], wait=25)
        st["fail"] = 0
    except Exception as e:
        st["fail"] = st.get("fail", 0) + 1
        st["skip_until"] = time.monotonic() + min(300, 5 * 2 ** min(st["fail"], 6))
        if st["fail"] in (1, 5, 20):
            log.warning("poll: panele ulaşılamadı (%d. deneme, sonraki %d sn sonra): %s", st["fail"], min(300, 5 * 2 ** min(st["fail"], 6)), e)
        return
    try:
        if d.get("settings_changed"):
            await scheduled_panel(app)
            cfg = config.load()
        if d.get("events_changed"):
            await relay_events(app)
        if cfg.get("onboarding_done") and cfg.get("enabled", True):
            result = None
            if d.get("reset"):
                if st["known"]:        # panel yeniden başladı: bir tam tur (içeriği aynı olanlara dokunulmaz)
                    log.info("Panel yeniden başlamış: tam tur.")
                    result = await run_sync(cfg)
            elif d.get("all") or d.get("deleted"):
                log.info("Panelde host/çekirdek/grup ya da silme değişikliği: tam tur.")
                result = await run_sync(cfg)
                await refresh_open_cards(app, [u for (u, _p) in list(_cards.values())])
            elif d.get("usernames"):
                log.info("Panelde değişen kullanıcılar: %s", ", ".join(d["usernames"][:10]))
                result = await sync_users(cfg, d["usernames"])
                await refresh_open_cards(app, d["usernames"])
            if result and not result.get("paused"):
                record_sync_result(result)
                await panel_link.heartbeat(config.load(), result, gdrive_ok=True)
        st.update(boot=d.get("boot", ""), seq=d.get("seq", 0), ev=d.get("ev", 0), known=True, bad=0)   # başarıyla işlendi
    except Exception as e:
        st["bad"] = st.get("bad", 0) + 1            # Google/ayar hatası: her 4 sn'de bir aynı isteği yineleme
        wait = min(600, 5 * 2 ** min(st["bad"], 7))
        st["skip_until"] = time.monotonic() + wait
        log.warning("poll işleme hatası (%d sn sonra tekrar denenecek): %s", wait, e)
        if is_auth_error(e):
            await notify_error_once(app, e)


async def scheduled_backup(app: Application):
    cfg = config.load()
    if not cfg.get("backup_enabled", True):
        return
    try:
        await asyncio.to_thread(rbac.audit_prune)          # 365 günden eski denetim kayıtları
        made = await asyncio.to_thread(db.backup, cfg.get("backup_interval_hours", 6), cfg.get("backup_keep", 20))
        if made:   # tam paket (db + config + secrets) yalnızca yeni bir günlük yedek alındığında
            await asyncio.to_thread(db.backup_bundle, 10)
    except Exception as e:
        log.warning("Yedekleme hatası: %s", e)


async def scheduled_watch(app: Application):
    try:
        await run_watch_check(app)
    except Exception as e:
        log.error("Gözegçilik görevi hatası: %s", e)


async def on_startup(app: Application):
    """Event loop çalışmaya başladıktan sonra, polling başlamadan önce çalışır.
    AsyncIOScheduler.start() çalışan bir event loop gerektirdiği için burada olmalı,
    main() içindeki senkron kod akışında değil."""
    scheduler: AsyncIOScheduler = app.bot_data["scheduler"]
    scheduler.start()
    cfg = config.update(refresh_pending=True, refresh_tries=0)   # her açılışta (güncelleme/kurulum sonrası) bir tam tur
    lang.set_language(cfg.get("bot_language"))
    try:   # data.db boşsa panel aynasından geri kur (veri kaybında yeni linkler oluşmasın)
        if cfg.get("onboarding_done") or cfg.get("google_api_key"):
            await restore_if_empty(cfg)
    except Exception as e:
        log.warning("Ayna geri yükleme atlandı: %s", e)
    scheduler.add_job(scheduled_panel, "interval", seconds=300, args=[app], id="panel_job",
                      replace_existing=True, max_instances=1, coalesce=True)
    if not _poll_state.get("loop_started"):          # uzun sorgu kendi döngüsünde: zamanlayıcıda "atlandı" uyarısı üretmez
        _poll_state["loop_started"] = True
        asyncio.create_task(poll_loop(app))
    scheduler.add_job(scheduled_memory, "interval", seconds=30, args=[app], id="mem_job",
                      replace_existing=True, max_instances=1, coalesce=True)
    scheduler.add_job(scheduled_backup, "interval", minutes=30, args=[app], id="backup_job",
                      replace_existing=True, max_instances=1, coalesce=True)
    asyncio.create_task(scheduled_panel(app))
    if cfg.get("onboarding_done"):
        reschedule(app, cfg["update_interval_minutes"])
    reschedule_watch(app)
    bot_health.reschedule(app)


# ================= MAIN =================

def main():
    db.init()
    cfg = config.load()
    if not cfg.get("bot_token"):
        print("Önce 'python3 setup_token.py' çalıştırıp bot token'ını gir.")
        return

    lang.set_language(cfg.get("bot_language"))
    app = (ApplicationBuilder().token(cfg["bot_token"]).post_init(on_startup)
           .request(tg_net.RetryingRequest(connection_pool_size=16, connect_timeout=15.0, read_timeout=30.0,
                                           write_timeout=30.0, pool_timeout=15.0))
           .build())
    app.add_error_handler(tg_net.on_error)

    conv = ConversationHandler(
        entry_points=[CommandHandler("start", start)],
        states={
            SA_JSON: [MessageHandler(filters.Document.ALL, recv_service_account)],
            GAPI_KEY: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_gapi_key)],
            MZ_URL: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_marzban_url)],
            MZ_USER: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_marzban_user)],
            MZ_PASS: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_marzban_pass)],
            INTERVAL: [MessageHandler(filters.TEXT & ~filters.COMMAND, recv_interval)],
        },
        fallbacks=[],
        allow_reentry=True,      # /start always works, also after a setup step was left unfinished
    )

    app.add_handler(TypeHandler(Update, _apply_language), group=-2)    # dil her güncellemede panel ayarından anında uygulanır
    app.add_handler(conv)
    app.add_handler(CommandHandler("menu", menu_command))
    cb = lambda fn, pattern: app.add_handler(CallbackQueryHandler(admin_only(fn), pattern=pattern))
    cb(on_menu_callback, "^menu:")
    cb(on_list_callback, "^list:")
    cb(on_user_detail_callback, "^(udetail:|uref:|udel:)")
    cb(on_user_edit_callback, "^(uren:|ugb:|udays:)")
    cb(on_gbpick_callback, "^gbpick:")
    cb(on_dayspick_callback, "^dayspick:")
    cb(on_expdays_callback, "^expdays:")
    cb(on_settings_callback, "^settings:")
    cb(on_watch_callback, "^(watch:|watchint:|wpick:)")
    cb(on_cl_callback, "^cl:")
    bot_ext.register(app, admin_only)
    bot_rbac.register(app, admin_only)
    bot_hostip.register(app, admin_only)
    bot_health.register(app, admin_only)
    # Dosyalar tek yerden dağıtılır (OAuth JSON / goşmaça kod .txt). conv aktifken (ör. SA_JSON
    # adımında) ondan önce kaydedildiği için conv her zaman öncelikli çalışır, çakışma olmaz.
    app.add_handler(MessageHandler(filters.Document.ALL, admin_only(on_document)))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, admin_only(on_text)))

    scheduler = AsyncIOScheduler()
    app.bot_data["scheduler"] = scheduler

    log.info("Bot başlatıldı.")
    app.run_polling()


if __name__ == "__main__":
    main()
