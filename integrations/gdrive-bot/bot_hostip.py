"""Bota IP göndermek = hostların adresini güncellemek (yalnızca ana yönetici).

* Mesajda geçerli bir genel IP varsa: kayıtlı seçim + otomatik açıksa hemen uygulanır; yoksa host seçim ekranı açılır.
* Seçim tekil ya da toplu (Hepsi / Hiç biri); "Uygula ve kaydet" seçimi saklar, sonraki her IP otomatik uygulanır.
* Asıl iş panelde yapılır (POST /api/google-api/hosts/address): yalnızca adres değişir, Xray + Hysteria 2 birlikte yenilenir.
Callback'ler "ip:" ile başlar. Bellek: küçük bir sözlük (bekleyen IP + seçim), kalıcı olan config.json'da.
"""
import ipaddress
import logging
import re

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

import config
import rbac
from lang import T
from marzban_api import MarzbanClient

log = logging.getLogger("bot_hostip")
PAGE = 8
_V4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_V6 = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])")


def mz() -> MarzbanClient:
    c = config.load()
    return MarzbanClient(c["marzban_base_url"], c["marzban_username"], c["marzban_password"])


def find_ip(text: str):
    """Metindeki ilk geçerli IP (IPv4/IPv6) ya da None. Sürüm numaraları (1.2.3) eşleşmez: 4 parça şart."""
    for rx in (_V4, _V6):
        for m in rx.finditer(text or ""):
            try:
                return ipaddress.ip_address(m.group(0))
            except ValueError:
                continue
    return None


def usable(ip) -> bool:
    return not (ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_link_local or ip.is_reserved)


def saved_keys() -> set:
    return set(config.load().get("hostip_keys") or [])


def auto_on() -> bool:
    return bool(config.load().get("hostip_auto", True))


def _owner() -> bool:
    a = rbac.current()
    return a is None or a.is_owner


def _busy(context) -> bool:
    """Başka bir metin girişi bekleniyorsa IP'yi o akışa bırak."""
    ud = context.user_data
    return any(v for k, v in ud.items() if k.startswith(("awaiting", "x_await", "rb_await", "cl_")))


def _mark(on: bool) -> str:
    return "✅" if on else "⬜️"


def _sel_kb(hosts, sel: set, page: int):
    pages = max(1, (len(hosts) + PAGE - 1) // PAGE)
    page = max(0, min(page, pages - 1))
    rows = []
    for h in hosts[page * PAGE:(page + 1) * PAGE]:
        tag = "H2" if h["kind"] == "hysteria2" else (h.get("tag") or "")[:10]
        label = f'{_mark(h["key"] in sel)} {h["remark"][:28]} · {h["address"][:22]}' + (f" [{tag}]" if tag else "")
        rows.append([B(label, callback_data=f'ip:t:{h["key"]}:{page}')])
    nav = []
    if page > 0:
        nav.append(B("◀️", callback_data=f"ip:p:{page - 1}"))
    if page < pages - 1:
        nav.append(B("▶️", callback_data=f"ip:p:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([B(T["hi_btn_all"], callback_data="ip:all"), B(T["hi_btn_none"], callback_data="ip:none")])
    rows.append([B(T["hi_btn_apply_save"], callback_data="ip:go:1"), B(T["hi_btn_apply_once"], callback_data="ip:go:0")])
    rows.append([B(T["hi_btn_cancel"], callback_data="ip:x")])
    return M(rows), page, pages


async def _show_select(target, context, edit=False, page=0):
    st = context.user_data.get("ip_state") or {}
    hosts = st.get("hosts") or []
    sel = st.get("sel", set())
    kb, page, pages = _sel_kb(hosts, sel, page)
    head = T["hi_detect"].format(ip=st["ip"]) if st.get("ip") else T["hi_home"].format(
        auto=T["x_on"] if auto_on() else T["x_off"], n=len(sel))
    text = head + "\n\n" + T["hi_title_sel"].format(n=len(sel), total=len(hosts), page=page + 1, pages=pages)
    if edit:
        try:
            await target.edit_message_text(text, reply_markup=kb)
        except Exception as e:
            if "not modified" not in str(e).lower():
                raise
    else:
        await target.reply_text(text, reply_markup=kb)


def _summary(ip, res, hosts_by_key) -> str:
    """Yalnızca dolu bölümleri göster; hiçbir şey değişmediyse bunu açıkça söyle (hata değil)."""
    def names(keys):
        return ", ".join(hosts_by_key.get(k, {}).get("remark", k)[:24] for k in keys)
    parts = [f"🌐 {ip}"]
    if res.get("changed"):
        parts.append(T["hi_sec_changed"].format(v=names(res["changed"])))
    if res.get("same"):
        parts.append(T["hi_sec_same"].format(v=names(res["same"])))
    if res.get("failed"):
        parts.append(T["hi_sec_failed"].format(v="\n".join(
            T["hi_failed_line"].format(key=hosts_by_key.get(f["key"], {}).get("remark", f["key"])[:24], error=str(f.get("error"))[:120])
            for f in res["failed"])))
    if not res.get("changed") and not res.get("failed"):
        parts.append(T["hi_nochange"])
    return "\n\n".join(parts)


async def _apply(msg, context, ip, keys, hosts):
    by_key = {h["key"]: h for h in hosts}
    try:
        res = await mz().hosts_set_address(sorted(keys), str(ip))
    except Exception as e:
        await msg.reply_text(T["hi_panel_err"].format(error=str(e)[:200]))
        return None
    await msg.reply_text(_summary(ip, res, by_key))
    return res


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """on_text'in başında çağrılır; IP içeren mesajı işlediyse True."""
    msg = update.message
    if msg is None or not msg.text or _busy(context):
        return False
    ip = find_ip(msg.text)
    if ip is None:
        return False
    if not _owner():
        return False
    if not usable(ip):
        await msg.reply_text(T["hi_bad_ip"].format(ip=ip))
        return True
    try:
        hosts = await mz().hosts_list()
    except Exception as e:
        await msg.reply_text(T["hi_panel_err"].format(error=str(e)[:200]))
        return True
    if not hosts:
        await msg.reply_text(T["hi_no_hosts"])
        return True
    valid = {h["key"] for h in hosts}
    keys = saved_keys() & valid
    if keys and auto_on():
        await msg.reply_text(T["hi_auto_applied"].format(ip=ip))
        await _apply(msg, context, ip, keys, hosts)
        return True
    context.user_data["ip_state"] = {"ip": str(ip), "hosts": hosts, "sel": set(keys)}
    await _show_select(msg, context)
    return True


async def cmd_hostip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _owner():
        return await update.message.reply_text(T["hi_owner_only"])
    await _open_home(update.message, context, edit=False)


async def _open_home(target, context, edit):
    try:
        hosts = await mz().hosts_list()
    except Exception as e:
        return await target.reply_text(T["hi_panel_err"].format(error=str(e)[:200]))
    sel = saved_keys() & {h["key"] for h in hosts}
    context.user_data["ip_state"] = {"ip": None, "hosts": hosts, "sel": set(sel)}
    kb, _, _ = _sel_kb(hosts, sel, 0)
    # ana ekranda "Otomatik" anahtarı ek satır olarak
    rows = [list(r) for r in kb.inline_keyboard]
    rows.insert(-1, [B(T["hi_btn_auto_on"] if auto_on() else T["hi_btn_auto_off"], callback_data="ip:auto")])
    st = context.user_data["ip_state"]
    st["extra_auto"] = True
    text = T["hi_home"].format(auto=T["x_on"] if auto_on() else T["x_off"], n=len(sel)) if hosts else T["hi_no_hosts"]
    if edit:
        try:
            await target.edit_message_text(text, reply_markup=M(rows))
        except Exception as e:
            if "not modified" not in str(e).lower():
                raise
    else:
        await target.reply_text(text, reply_markup=M(rows))


async def on_ip_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    if not _owner():
        return await q.answer(T["hi_owner_only"], show_alert=True)
    p = q.data.split(":")
    cmd = p[1]
    if cmd == "home":
        return await _open_home(q, context, edit=True)
    st = context.user_data.get("ip_state")
    if cmd == "x":
        context.user_data.pop("ip_state", None)
        return await q.message.delete()
    if not st:
        return await q.edit_message_text(T["hi_expired"])
    sel = st["sel"]
    keys = [h["key"] for h in st["hosts"]]
    if cmd == "t":
        k = ":".join(p[2:4])                       # "x:12" / "h:ab12"
        sel.symmetric_difference_update({k})
        return await _refresh(q, context, int(p[4]) if len(p) > 4 else 0)
    if cmd == "p":
        return await _refresh(q, context, int(p[2]))
    if cmd == "all":
        sel.update(keys)
        return await _refresh(q, context, 0)
    if cmd == "none":
        sel.clear()
        return await _refresh(q, context, 0)
    if cmd == "auto":
        config.update(hostip_auto=not auto_on())
        return await _refresh(q, context, 0)
    if cmd == "go":
        if not sel:
            return await q.answer(T["hi_none_selected"], show_alert=True)
        if p[2] == "1":
            config.update(hostip_keys=sorted(sel), hostip_auto=True)
            await q.message.reply_text(T["hi_saved"])
        ip = st.get("ip")
        context.user_data.pop("ip_state", None)
        if ip:
            await _apply(q.message, context, ipaddress.ip_address(ip), set(sel), st["hosts"])
        return await q.message.delete()


async def _refresh(q, context, page):
    st = context.user_data["ip_state"]
    if st.get("ip"):
        return await _show_select(q, context, edit=True, page=page)
    sel = st["sel"]
    kb, _, _ = _sel_kb(st["hosts"], sel, page)
    rows = [list(r) for r in kb.inline_keyboard]
    rows.insert(-1, [B(T["hi_btn_auto_on"] if auto_on() else T["hi_btn_auto_off"], callback_data="ip:auto")])
    try:
        await q.edit_message_text(T["hi_home"].format(auto=T["x_on"] if auto_on() else T["x_off"], n=len(sel)),
                                  reply_markup=M(rows))
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


def register(app, admin_only):
    app.add_handler(CallbackQueryHandler(admin_only(on_ip_callback), pattern="^ip:"))
    app.add_handler(CommandHandler("hostip", admin_only(cmd_hostip)))
