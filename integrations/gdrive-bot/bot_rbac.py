"""
Alt yönetici (RBAC) menüleri. Yalnızca ana yönetici (admin_ids) yönetir; alt yönetici yalnızca "Hesabım" ve (yetkisi varsa) "Dışa aktar" görür.
Callback'ler "rb:" ile başlar. Metin girişleri context.user_data["rb_await"] ile yönetilir.
Asıl yetki denetimi bot.admin_only (kapı) + rbac.guard_api (API) + veritabanı tetikleyicilerindedir; bu dosya yalnızca arayüzdür.
"""
import csv
import io
import logging
import re
from datetime import datetime, timezone

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, Update
from telegram.ext import ContextTypes, CallbackQueryHandler

import config
import db
import rbac
from lang import T

log = logging.getLogger("bot_rbac")
PAGE = 8


def _plabel(p: str) -> str:
    return T["rb_p_" + p]


async def _edit(q, text, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb, disable_web_page_preview=True)
    except Exception as e:  # noqa: BLE001
        if "not modified" not in str(e).lower():
            await q.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)


def _fmt_limit(v, unit="") -> str:
    return T["x_unlimited"] if not v else f"{v:g}{unit}"


def _who(a: dict) -> str:
    return f"{a['name'] or a['tg_id']} ({a['tg_id']})"


# ---------------------------------------------------------------- liste / görünüm
async def admins_home(q):
    admins = rbac.list_admins()
    rows = []
    for a in admins:
        ic = "🟢" if a["active"] else "⛔️"
        rows.append([B(f"{ic} {a['name'] or a['tg_id']} · {a['users']}", callback_data=f"rb:v:{a['tg_id']}")])
    rows.append([B(T["rb_btn_add"], callback_data="rb:add")])
    rows.append([B(T["rb_btn_log"], callback_data="rb:log:all:0"), B(T["rb_btn_denied"], callback_data="rb:den:0")])
    rows.append([B(T["btn_back"], callback_data="menu:back")])
    await _edit(q, T["rb_home"].format(n=len(admins)) if admins else T["rb_home_empty"], M(rows))


def admin_text(a: dict) -> str:
    perms = a["perms"]
    lines = [T["rb_view"].format(name=a["name"] or "-", id=a["tg_id"],
                                 state=T["x_on"] if a["active"] else T["rb_disabled"],
                                 users=a["users"], quota=_fmt_limit(a["max_users"]),
                                 gb=_fmt_limit(a["max_gb"], " GB"), days=_fmt_limit(a["max_days"], f" {T['rb_days']}"))]
    lines.append(T["rb_perms_head"])
    for p in rbac.PERMS:
        lines.append(("✅ " if p in perms else "⬜️ ") + _plabel(p))
    return "\n".join(lines)


def admin_kb(a: dict) -> M:
    tg = a["tg_id"]
    rows, row = [], []
    for p in rbac.PERMS:
        row.append(B(("✅ " if p in a["perms"] else "⬜️ ") + _plabel(p), callback_data=f"rb:t:{tg}:{p}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([B(T["rb_pre_readonly"], callback_data=f"rb:pre:{tg}:readonly"),
                 B(T["rb_pre_reseller"], callback_data=f"rb:pre:{tg}:reseller"),
                 B(T["rb_pre_manager"], callback_data=f"rb:pre:{tg}:manager")])
    rows.append([B(T["rb_btn_none"], callback_data=f"rb:pre:{tg}:none")])
    rows.append([B(T["rb_btn_quota"], callback_data=f"rb:lim:{tg}:u"), B(T["rb_btn_cap_gb"], callback_data=f"rb:lim:{tg}:g"),
                 B(T["rb_btn_cap_days"], callback_data=f"rb:lim:{tg}:d")])
    rows.append([B(T["rb_btn_disable"] if a["active"] else T["rb_btn_enable"], callback_data=f"rb:act:{tg}"),
                 B(T["x_btn_rename"], callback_data=f"rb:ren:{tg}")])
    rows.append([B(T["rb_btn_users"], callback_data=f"rb:us:{tg}:0"), B(T["rb_btn_give"], callback_data=f"rb:give:{tg}")])
    rows.append([B(T["rb_btn_log"], callback_data=f"rb:log:{tg}:0"), B(T["x_btn_delete"], callback_data=f"rb:del:{tg}")])
    rows.append([B(T["btn_back"], callback_data="rb:home")])
    return M(rows)


async def admin_view(q, tg: int):
    a = rbac.get_admin(tg)
    if not a:
        return await _edit(q, T["rb_gone"], M([[B(T["btn_back"], callback_data="rb:home")]]))
    await _edit(q, admin_text(a), admin_kb(a))


async def users_view(q, tg: int, page: int):
    names = sorted(rbac.owned_usernames(tg), key=str.lower)
    chunk = names[page * PAGE:(page + 1) * PAGE]
    rows = [[B(n, callback_data=f"udetail:0:{n}")] for n in chunk]
    nav = []
    if page > 0:
        nav.append(B("◀️", callback_data=f"rb:us:{tg}:{page - 1}"))
    if (page + 1) * PAGE < len(names):
        nav.append(B("▶️", callback_data=f"rb:us:{tg}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([B(T["btn_back"], callback_data=f"rb:v:{tg}")])
    await _edit(q, T["rb_users_title"].format(n=len(names)) if names else T["rb_users_none"], M(rows))


def _fmt_log(r: dict) -> str:
    icon = "🚫" if r["result"] == "denied" else "•"
    who = r.get("actor_name") or r.get("actor_tg") or "system"
    tgt = f" → {r['target']}" if r.get("target") else ""
    det = f" ({r['detail']})" if r.get("detail") else ""
    return f"{icon} {str(r['ts'])[5:16]} · {who} · {r['action']}{tgt}{det}"


async def log_view(q, who, page: int, denied=False):
    tg = None if who == "all" else int(who)
    rows, total = rbac.audit_list(offset=page * 10, limit=10, actor_tg=tg, only_denied=denied)
    text = T["rb_log_title"].format(total=total) + "\n\n" + ("\n".join(_fmt_log(r) for r in rows) if rows else T["rb_log_empty"])
    base = f"rb:den" if denied else f"rb:log:{who}"
    nav = []
    if page > 0:
        nav.append(B("◀️", callback_data=f"{base}:{page - 1}"))
    if (page + 1) * 10 < total:
        nav.append(B("▶️", callback_data=f"{base}:{page + 1}"))
    kb = ([nav] if nav else []) + [[B(T["btn_back"], callback_data=("rb:home" if who == "all" else f"rb:v:{who}"))]]
    await _edit(q, text[:3900], M(kb))


# ---------------------------------------------------------------- alt yönetici: hesabım / dışa aktar
async def me_view(q):
    a = rbac.current()
    if a is None:
        return
    if a.is_owner:
        return await _edit(q, T["rb_me_owner"], M([[B(T["btn_back"], callback_data="menu:back")]]))
    used = rbac.count_owned(a.tg_id)
    perms = "\n".join("✅ " + _plabel(p) for p in rbac.PERMS if p in a.perms) or T["rb_me_noperms"]
    text = T["rb_me"].format(name=a.name or a.tg_id, used=used, quota=_fmt_limit(a.max_users),
                             gb=_fmt_limit(a.max_gb, " GB"), days=_fmt_limit(a.max_days, f" {T['rb_days']}"), perms=perms)
    await _edit(q, text, M([[B(T["btn_back"], callback_data="menu:back")]]))


async def export_own(q):
    a = rbac.current()
    rows = rbac.rows_for(a)
    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["username", "status", "expire"] + (["link"] if a.can("drive") else [])
    w.writerow(cols)
    for r in sorted(rows, key=lambda r: r["username"].lower()):
        exp = r.get("last_seen_expire")
        exp_s = datetime.fromtimestamp(int(exp), tz=timezone.utc).strftime("%Y-%m-%d") if exp else ""
        w.writerow([r["username"], r.get("last_seen_status") or "", exp_s] + ([r.get("media_link") or ""] if a.can("drive") else []))
    data = io.BytesIO(("﻿" + buf.getvalue()).encode("utf-8"))
    data.name = f"users-{datetime.now(timezone.utc):%Y%m%d-%H%M}.csv"
    rbac.audit("backup.export", detail=f"{len(rows)} users")
    await q.message.reply_document(data, caption=T["rb_export_caption"].format(n=len(rows)))


# ---------------------------------------------------------------- callback dağıtıcı
async def on_rb_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    p = q.data.split(":")
    cmd = p[1] if len(p) > 1 else "home"
    try:
        if cmd == "me":
            return await me_view(q)
        if cmd == "export":
            return await export_own(q)
        rbac.require_owner("rb")                      # bundan sonrası yalnızca ana yönetici (savunma amaçlı yinelenir)
        if cmd == "home":
            context.user_data.pop("rb_await", None)
            return await admins_home(q)
        if cmd == "add":
            context.user_data["rb_await"] = {"kind": "add_id"}
            return await q.message.reply_text(T["rb_ask_id"])
        if cmd == "v":
            return await admin_view(q, int(p[2]))
        if cmd == "t":
            on = rbac.toggle_perm(int(p[2]), p[3])
            rbac.audit("admin.perm", p[2], f"{p[3]}={'on' if on else 'off'}")
            return await admin_view(q, int(p[2]))
        if cmd == "pre":
            perms = () if p[3] == "none" else rbac.PRESETS[p[3]]
            rbac.update_admin(int(p[2]), perms=perms)
            rbac.audit("admin.preset", p[2], p[3])
            return await admin_view(q, int(p[2]))
        if cmd == "act":
            a = rbac.get_admin(int(p[2]))
            rbac.update_admin(int(p[2]), active=not a["active"])
            rbac.audit("admin.disable" if a["active"] else "admin.enable", p[2])
            return await admin_view(q, int(p[2]))
        if cmd == "lim":
            context.user_data["rb_await"] = {"kind": "lim_" + p[3], "id": int(p[2])}
            return await q.message.reply_text(T["rb_ask_lim_" + p[3]])
        if cmd == "ren":
            context.user_data["rb_await"] = {"kind": "ren", "id": int(p[2])}
            return await q.message.reply_text(T["rb_ask_name"])
        if cmd == "give":
            context.user_data["rb_await"] = {"kind": "give", "id": int(p[2])}
            return await q.message.reply_text(T["rb_ask_give"])
        if cmd == "us":
            return await users_view(q, int(p[2]), int(p[3]))
        if cmd == "log":
            return await log_view(q, p[2], int(p[3]))
        if cmd == "den":
            return await log_view(q, "all", int(p[2]), denied=True)
        if cmd == "del":
            return await _edit(q, T["rb_confirm_del"], M([[B(T["x_btn_yes"], callback_data=f"rb:delok:{p[2]}"),
                                                           B(T["x_btn_no"], callback_data=f"rb:v:{p[2]}")]]))
        if cmd == "delok":
            n = rbac.remove_admin(int(p[2]), transfer=True)
            rbac.audit("admin.delete", p[2], f"{n} users returned to owner")
            return await _edit(q, T["rb_deleted"].format(n=n), M([[B(T["btn_back"], callback_data="rb:home")]]))
    except rbac.Forbidden:
        await q.answer(T["rb_denied_owner"], show_alert=True)
    except Exception as e:  # noqa: BLE001
        log.warning("rb: callback hatası (%s): %s", q.data, e)
        await q.message.reply_text(T["x_error"].format(error=" ".join(str(e).split())[:300]))


# ---------------------------------------------------------------- metin girişi (yalnızca ana yönetici)
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    st = context.user_data.get("rb_await")
    if not st:
        return False
    a = rbac.current()
    if a is None or not a.is_owner:                 # alt yönetici bu duruma hiçbir zaman giremez; yine de kapat
        context.user_data.pop("rb_await", None)
        return False
    msg, text, kind = update.message, (update.message.text or "").strip(), st["kind"]
    try:
        if kind == "add_id":
            if not re.fullmatch(r"\d{4,15}", text):
                await msg.reply_text(T["rb_bad_id"])
                return True
            tg = int(text)
            if rbac.resolve(tg) is not None and rbac.resolve(tg).is_owner:
                await msg.reply_text(T["rb_is_owner"])
                return True
            if rbac.get_admin(tg):
                await msg.reply_text(T["rb_exists"])
                return True
            context.user_data["rb_await"] = {"kind": "add_name", "id": tg}
            await msg.reply_text(T["rb_ask_name"])
        elif kind == "add_name":
            context.user_data.pop("rb_await")
            rbac.add_admin(st["id"], text, created_by=a.tg_id)
            rbac.audit("admin.create", str(st["id"]), text)
            adm = rbac.get_admin(st["id"])
            await msg.reply_text(T["rb_created"], reply_markup=None)
            await msg.reply_text(admin_text(adm), reply_markup=admin_kb(adm))
        elif kind == "ren":
            context.user_data.pop("rb_await")
            rbac.update_admin(st["id"], name=text)
            rbac.audit("admin.rename", str(st["id"]), text)
            adm = rbac.get_admin(st["id"])
            await msg.reply_text(admin_text(adm), reply_markup=admin_kb(adm))
        elif kind in ("lim_u", "lim_g", "lim_d"):
            try:
                v = float(text.replace(",", "."))
                if v < 0:
                    raise ValueError
            except ValueError:
                await msg.reply_text(T["x_bad_number"])
                return True
            context.user_data.pop("rb_await")
            field = {"lim_u": "max_users", "lim_g": "max_gb", "lim_d": "max_days"}[kind]
            val = None if v == 0 else (int(v) if field != "max_gb" else v)
            rbac.update_admin(st["id"], **{field: val})
            rbac.audit("admin.limit", str(st["id"]), f"{field}={val}")
            adm = rbac.get_admin(st["id"])
            await msg.reply_text(admin_text(adm), reply_markup=admin_kb(adm))
        elif kind == "give":
            context.user_data.pop("rb_await")
            names = [n for n in re.split(r"[\s,;]+", text) if n]
            ok, bad = [], []
            for n in names:
                try:
                    rbac.transfer_user(n, st["id"])
                    ok.append(n)
                except Exception:  # noqa: BLE001  (kota / pasif yönetici: veritabanı tetikleyicisi reddeder)
                    bad.append(n)
            rbac.audit("admin.give", str(st["id"]), f"ok={len(ok)} bad={len(bad)}")
            await msg.reply_text(T["rb_given"].format(ok=len(ok), bad=", ".join(bad[:10]) or "-"))
        else:
            context.user_data.pop("rb_await", None)
            return False
    except ValueError as e:
        await msg.reply_text(T["rb_exists"] if "exists" in str(e) else T["rb_is_owner"])
    except Exception as e:  # noqa: BLE001
        log.warning("rb_await hatası (%s): %s", kind, e)
        context.user_data.pop("rb_await", None)
        await msg.reply_text(T["x_error"].format(error=" ".join(str(e).split())[:300]))
    return True


def register(app, admin_only):
    app.add_handler(CallbackQueryHandler(admin_only(on_rb_callback), pattern="^rb:"))
