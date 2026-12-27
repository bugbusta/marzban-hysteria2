"""Periodic health check: asks the panel's doctor (GET /api/system/doctor) at the interval the admin chose and writes to the MAIN admins
only when something is wrong. Read-only: it never changes users, hosts or settings of the panel."""
import logging
import re
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler

import config
import lang
import rbac
from marzban_api import MarzbanClient

log = logging.getLogger(__name__)

JOB_ID = "health_job"
PRESETS = (0, 60, 120)     # minutes; 0 = off
DEFAULT_MINUTES = 120
MIN_MINUTES, MAX_MINUTES = 5, 24 * 60

TEXT = {
    "tr": {"title": "⏱ Otomatik kontrol: {state}", "off": "kapalı", "every": "{d} aralıkla", "h": "{n} saat", "m": "{n} dakika", "b_custom": "✏️ Kendim yazayım",
           "ask": "Süreyi yazın. Örnek: 30 (dakika), 45dk, 3sa, 1:30 (1 saat 30 dakika). En az 5 dakika, en çok 24 saat.",
           "wrong": "Anlayamadım. 5 dakika ile 24 saat arasında yazın. Örnek: 45dk, 3sa, 1:30", "b_off": "Kapat",
           "b_now": "Şimdi kontrol et", "ok": "✅ Kontrol tamam, sorun yok.", "bad": "⚠️ Kontrolde sorun var:",
           "down": "❌ Panelden kontrol sonucu alınamadı: {error}"},
    "tm": {"title": "⏱ Awtomatik barlag: {state}", "off": "öçük", "every": "her {d}", "h": "{n} sagat", "m": "{n} minut", "b_custom": "✏️ Özüm ýazaýyn",
           "ask": "Wagty ýazyň. Mysal: 30 (minut), 45min, 3sag, 1:30. Azyndan 5 minut, köpünden 24 sagat.",
           "wrong": "Düşünmedim. 5 minut bilen 24 sagat aralygynda ýazyň. Mysal: 45min, 3sag, 1:30", "b_off": "Öçür",
           "b_now": "Häzir barla", "ok": "✅ Barlag tamam, näsazlyk ýok.", "bad": "⚠️ Barlagda näsazlyk bar:",
           "down": "❌ Panelden barlag netijesi alynmady: {error}"},
}


# what the panel's checks mean for the operator, in the bot's language: check name (prefix) -> plain explanation + what to do.
# The panel's own technical line is still shown under it.
MEANING = {
    "tr": {
        "database": "Veritabanına ulaşılamıyor.", "sqlite_integrity": "Veritabanı dosyası bozuk: son yedeği geri yükleyin.",
        "sqlite_wal": "Veritabanı yavaş modda çalışıyor.", "sqlite_size": "Veritabanı günlüğü çok büyüdü: Panel → Sistem → veritabanını sıkıştır.",
        "migrations": "Veritabanı sürümü panelle uyuşmuyor: sunucuda `marzban restart` çalıştırın.",
        "disk": "Diskte yer azalıyor: eski dosyaları silin.", "memory budget": "Panel çok bellek kullanıyor: Panel → Sistem → belleği boşalt.",
        "memory": "Sunucuda boş bellek az kaldı.", "open files limit": "Açık dosya sınırı düşük: sunucuda `marzban tune` çalıştırın.",
        "tcp congestion control": "Ağ ayarı önerilenden farklı (arıza değil). İsterseniz: `marzban tune`.",
        "udp receive buffer": "Hysteria 2 için ağ tamponu küçük: sunucuda `marzban tune` çalıştırın.", "ipv6": "IPv6 açık (arıza değil). Kapatmak için: `marzban tune`.",
        "xray core": "Xray çalışmıyor: Panel → Çekirdek ayarları.", "hysteria 2 host": "Bu Hysteria 2 adresinin portu dinlenmiyor: Panel → Hysteria 2.",
        "hysteria 2 interruptions": "Hysteria 2 son 24 saatte durdu ve otomatik olarak yeniden başlatıldı. Tekrarlarsa sunucuda `marzban logs` çıktısına bakın.",
        "hysteria 2 login backend": "Hysteria 2 girişleri yavaş: sunucu çok meşgul.", "hysteria 2": "Hysteria 2 çalışmıyor: Panel → Hysteria 2.",
        "device limit": "Cihaz sınırı ayarı okunamadı.", "updates": "Yeni sürüm var."},
    "tm": {
        "database": "Maglumat bazasyna ýetip bolmaýar.", "sqlite_integrity": "Maglumat bazasy zaýalanan: soňky ätiýaçlyk nusgany dikeldiň.",
        "sqlite_wal": "Maglumat bazasy haýal tertipde işleýär.", "sqlite_size": "Baza žurnaly gaty ulaldy: Panel → Sistema bölüminden gysyň.",
        "migrations": "Baza wersiýasy panele gabat gelmeýär: serwerde `marzban restart` işlediň.",
        "disk": "Diskde ýer azalýar: köne faýllary pozuň.", "memory budget": "Panel köp ýat ulanýar: Panel → Sistema bölüminden ýady boşadyň.",
        "memory": "Serwerde boş ýat az galdy.", "open files limit": "Açyk faýl çägi pes: serwerde `marzban tune` işlediň.",
        "tcp congestion control": "Tor sazlamasy maslahat berilýänden tapawutly (näsazlyk däl). Isleseňiz: `marzban tune`.",
        "udp receive buffer": "Hysteria 2 üçin tor buferi kiçi: serwerde `marzban tune` işlediň.", "ipv6": "IPv6 açyk (näsazlyk däl). Öçürmek üçin: `marzban tune`.",
        "xray core": "Xray işlemeýär: Panel → Ýadro sazlamalary.", "hysteria 2 host": "Bu Hysteria 2 salgysynyň porty diňlenmeýär: Panel → Hysteria 2.",
        "hysteria 2 interruptions": "Hysteria 2 soňky 24 sagatda durdy we awtomatik täzeden işe girizildi. Gaýtalansa, serwerde `marzban logs` netijesine serediň.",
        "hysteria 2 login backend": "Hysteria 2 girişleri haýal: serwer gaty meşgul.", "hysteria 2": "Hysteria 2 işlemeýär: Panel → Hysteria 2.",
        "device limit": "Enjam çägi sazlamasy okalmady.", "updates": "Täze wersiýa bar."},
}


def meaning(name: str) -> str:
    table = MEANING.get(lang.get_language(), MEANING["tm"])
    return next((table[k] for k in sorted(table, key=len, reverse=True) if name.startswith(k)), "")


def _t(key: str, **kw) -> str:
    return TEXT.get(lang.get_language(), TEXT["tm"])[key].format(**kw)


def minutes() -> int:
    try:
        m = int(config.load().get("health_check_minutes", DEFAULT_MINUTES))
    except (TypeError, ValueError):
        return DEFAULT_MINUTES
    return m if m == 0 or MIN_MINUTES <= m <= MAX_MINUTES else DEFAULT_MINUTES


def parse_duration(text: str):
    """Minutes from "45", "45dk", "3sa", "1:30", "1 saat 30 dakika"; None when unclear or out of range."""
    t = (text or "").strip().lower()
    clock = re.fullmatch(r"(\d{1,2}):([0-5]\d)", t)
    parts = re.fullmatch(r"(?:(\d{1,2})\s*(?:saat|sagat|sag|sa|h))?\s*(?:(\d{1,4})\s*(?:dakika|dak|dk|minut|min|m))?", t)
    if clock:
        total = int(clock[1]) * 60 + int(clock[2])
    elif re.fullmatch(r"\d{1,4}", t):
        total = int(t)
    elif parts and (parts[1] or parts[2]):
        total = int(parts[1] or 0) * 60 + int(parts[2] or 0)
    else:
        return None
    return total if MIN_MINUTES <= total <= MAX_MINUTES else None


def describe(total: int) -> str:
    h, m = divmod(total, 60)
    return " ".join(([_t("h", n=h)] if h else []) + ([_t("m", n=m)] if m else []))


async def report():
    """(healthy, message)"""
    cfg = config.load()
    try:
        mz = MarzbanClient(cfg.get("marzban_base_url"), cfg.get("marzban_username"), cfg.get("marzban_password"))
        with rbac.system():
            r = await mz._request("GET", "/api/system/doctor", timeout=90)
        data = r if isinstance(r, dict) else r.json()
        bad = [c for c in data["checks"] if c["status"] in ("warn", "fail")]
    except Exception as exc:
        return False, _t("down", error=str(exc)[:300])
    if not bad:
        return True, _t("ok")
    lines = [_t("bad")]
    for c in bad:
        mark, plain = "❌" if c["status"] == "fail" else "⚠️", meaning(c["name"])
        if plain:
            lines.append(f"{mark} {plain}\n   ({c['name']}: {c['detail']})")
        else:
            lines.append(f"{mark} {c['name']}: {c['detail']}" + (f"\n   → {c['fix']}" if c.get("fix") else ""))
    return False, "\n".join(lines)[:3800]


REPEAT_HOURS = 24
_told = {"sig": "", "at": 0.0}


async def scheduled_health(app):
    cfg = config.load()
    if not minutes() or not cfg.get("marzban_username"):
        return
    healthy, message = await report()
    # the same problem is told once a day, not at every check; numbers in the text (MiB, ms) change all the time and do not count
    sig = "" if healthy else re.sub(r"[\d.:]+", "", message)
    if healthy or (sig == _told["sig"] and time.time() - _told["at"] < REPEAT_HOURS * 3600):
        _told["sig"] = sig
        return
    _told.update(sig=sig, at=time.time())
    for admin_id in cfg.get("admin_ids") or []:
        try:
            await app.bot.send_message(admin_id, message)
        except Exception as exc:
            log.warning("health report to %s failed: %s", admin_id, exc)


def reschedule(app):
    scheduler = app.bot_data["scheduler"]
    if scheduler.get_job(JOB_ID):
        scheduler.remove_job(JOB_ID)
    if minutes():
        scheduler.add_job(scheduled_health, "interval", minutes=minutes(), args=[app], id=JOB_ID,
                          max_instances=1, coalesce=True, misfire_grace_time=600)


def panel():
    cur = minutes()
    text = _t("title", state=_t("every", d=describe(cur)) if cur else _t("off"))
    row = [InlineKeyboardButton(("● " if cur == v else "") + (describe(v) if v else _t("b_off")),
                                callback_data=f"hlt:{v}") for v in PRESETS]
    return text, InlineKeyboardMarkup([row, [InlineKeyboardButton(_t("b_custom"), callback_data="hlt:custom")],
                                       [InlineKeyboardButton(_t("b_now"), callback_data="hlt:now")]])


def _set(app, value: int):
    config.update(health_check_minutes=value)
    reschedule(app)


async def handle_text(update, context) -> bool:
    """The typed interval. Returns True when the message was meant for us."""
    if not context.user_data.get("awaiting_health"):
        return False
    actor = rbac.resolve(update.effective_user.id)
    if actor is None or not actor.is_owner:
        return False
    value = parse_duration(update.message.text)
    if value is None:
        await update.message.reply_text(_t("wrong"))
        return True
    context.user_data.pop("awaiting_health", None)
    _set(context.application, value)
    text, kb = panel()
    await update.message.reply_text(text, reply_markup=kb)
    return True


async def on_health_callback(update, context):
    q = update.callback_query
    actor = rbac.resolve(q.from_user.id)
    if actor is None or not actor.is_owner:
        await q.answer()
        return
    await q.answer()
    value = q.data.split(":", 1)[1]
    context.user_data.pop("awaiting_health", None)
    if value == "now":
        _, message = await report()
        await q.message.reply_text(message)
        return
    if value == "custom":
        for key in [k for k in context.user_data if k.startswith("awaiting_")]:
            context.user_data.pop(key)          # no older half-finished question may swallow the answer
        context.user_data["awaiting_health"] = True
        await q.message.reply_text(_t("ask"))
        return
    if value.isdigit() and int(value) in PRESETS:
        _set(context.application, int(value))
        text, kb = panel()
        await q.edit_message_text(text, reply_markup=kb)


def register(app, admin_only):
    app.add_handler(CallbackQueryHandler(admin_only(on_health_callback), pattern="^hlt:"))
