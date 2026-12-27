"""
Panel entegrasyonu menüleri (mevcut bot.py'ye dokunmadan eklenir): Gruplar, Cihazlar (Device Limit),
Etkin kullanım sayacı, Saat/gün takvimi, ulanyjyny durdur/başlat, panel durumu.
Tüm işlemler panelin kendi API'sine gider; böylece panel ve bot HER ZAMAN aynı veriyi görür.
Callback'ler "x:" ile başlar. Metin girişleri context.user_data["x_await"] ile yönetilir.
"""
import logging
import re
from datetime import datetime, timezone

from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as M, Update
from telegram.ext import ContextTypes, CallbackQueryHandler

import config
import db
import rbac
from lang import T
from marzban_api import MarzbanClient, MarzbanError, MarzbanNotFound

log = logging.getLogger("bot_ext")
DAYS_TR = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"]
DAYS_TM = ["Duş", "Siş", "Çar", "Pen", "Ann", "Şen", "Ýek"]
PAGE = 8


def mz() -> MarzbanClient:
    c = config.load()
    return MarzbanClient(c["marzban_base_url"], c["marzban_username"], c["marzban_password"])


def day_names():
    return DAYS_TR if config.load().get("bot_language", "tm") == "tr" else DAYS_TM


def fmt_dur(sec) -> str:
    if sec is None:
        return T["x_unlimited"]
    sec = int(sec)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h} sa {m} dk" if m else f"{h} sa"
    if m:
        return f"{m} dk" + (f" {s} sn" if s and m < 5 else "")
    return f"{s} sn"


def parse_duration_s(text: str):
    """'60' = 60 dakika · '90m' · '2h' · '1h30m' · '45s' · '1d'. 0 = sınırsız. Hatalıysa None."""
    t = text.strip().lower().replace(" ", "")
    if re.fullmatch(r"\d+", t):
        return int(t) * 60
    total, found = 0, False
    for n, u in re.findall(r"(\d+)([dhms])", t):
        total += int(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u]
        found = True
    if not found or re.sub(r"\d+[dhms]", "", t):
        return None
    return total


def parse_hhmm(text: str):
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*", text)
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    if (h, mi) == (24, 0):
        return "24:00"
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def _err(e) -> str:
    return T["x_error"].format(error=" ".join(str(e).split())[:300])


async def _edit(q, text, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb, disable_web_page_preview=True)
    except Exception as e:
        if "not modified" not in str(e).lower():
            await q.message.reply_text(text, reply_markup=kb, disable_web_page_preview=True)


def back_row(data, key="btn_back"):
    return [B(T[key], callback_data=data)]


# ============================================================ panel durumu / ana menü

def home_kb():
    if rbac.is_scoped():                       # alt yönetici: yalnızca yetkili olduğu bölümler
        a = rbac.current()
        rows = [[B(T["x_btn_groups"], callback_data="x:g")]] if a.can("groups") else []
        return M(rows + [back_row("menu:back")])
    return M([
        [B(T["x_btn_groups"], callback_data="x:g")],
        [B(T["x_btn_access_overview"], callback_data="x:ov:0")],
        [B(T["x_btn_panel_status"], callback_data="x:panel")],
        [B(T["hi_btn"], callback_data="ip:home")],
        back_row("menu:back"),
    ])


async def show_home(msg_or_q, edit=False):
    text, kb = T["x_home"], home_kb()
    if edit:
        await _edit(msg_or_q, text, kb)
    else:
        await msg_or_q.reply_text(text, reply_markup=kb)


async def panel_status(q):
    cfg = config.load()
    try:
        st = await mz().google_status()
    except Exception as e:
        return await _edit(q, T["x_panel_unreachable"].format(error=str(e)[:200]), M([back_row("x:home")]))
    hb = st.get("heartbeat") or {}
    acc = st.get("access") or {}
    text = T["x_panel_status"].format(
        enabled=T["x_on"] if st.get("enabled") else T["x_off"],
        rev=st.get("revision"), linked=T["x_on"] if cfg.get("panel_linked") else T["x_off"],
        bot=T["x_on"] if st.get("bot_online") else T["x_off"],
        users=hb.get("total_users", "-"), dbusers=hb.get("db_users", "-"),
        pol=acc.get("users_with_policy", 0), stopped=acc.get("stopped_by_engine", 0),
        mirror=", ".join(f"{k}:{v}" for k, v in (st.get("mirror") or {}).items()) or "-",
        engine=T["x_on"] if cfg.get("access_engine_enabled", True) else T["x_off"],
        lang=cfg.get("bot_language", "tm"))
    kb = M([[B(T["x_btn_toggle_enabled"], callback_data="x:panel:toggle")], back_row("x:home")])
    await _edit(q, text, kb)


# ============================================================ gruplar

async def groups_list(q):
    try:
        gs = await mz().list_groups()
    except Exception as e:
        return await _edit(q, _err(e), M([back_row("x:home")]))
    scoped = rbac.is_scoped()
    rows = [[B(f"👥 {g['name']}" + ("" if scoped else f" ({g.get('members', 0)})"), callback_data=f"x:g:{g['id']}")] for g in gs]
    if not scoped:
        rows.append([B(T["x_btn_group_new"], callback_data="x:g:new")])
    rows.append(back_row("x:home"))
    await _edit(q, T["x_groups_title"] if gs else T["x_groups_empty"], M(rows))


async def group_view(q, gid: int):
    try:
        gs = {g["id"]: g for g in await mz().list_groups()}
        g = gs.get(gid)
        if not g:
            return await _edit(q, T["x_group_gone"], M([back_row("x:g")]))
        if rbac.is_scoped():             # alt yönetici: yalnızca kendi üyelerini ekler/çıkarır; grup ayarlarını görmez
            mine = await group_members(gid)
            return await _edit(q, T["rb_group_view"].format(name=g["name"], members=len(mine)), M([
                [B(T["x_btn_group_add"], callback_data=f"x:g:{gid}:add"), B(T["x_btn_group_remove"], callback_data=f"x:g:{gid}:rem")],
                back_row("x:g")]))
        acc = await mz().get_group_access(gid)
    except Exception as e:
        return await _edit(q, _err(e), M([back_row("x:g")]))
    lim = g.get("device_limit")
    text = T["x_group_view"].format(
        name=g["name"], members=g.get("members", 0),
        limit=T["x_unlimited"] if lim == 0 else (T["x_inherit"] if lim is None else lim),
        timer=policy_line_timer(acc.get("policy") or acc), sched=policy_line_sched(acc.get("policy") or acc))
    kb = M([
        [B(T["x_btn_rename"], callback_data=f"x:g:{gid}:ren"), B(T["x_btn_devlimit"], callback_data=f"x:g:{gid}:lim")],
        [B(T["x_btn_timer"], callback_data=f"x:ga:{gid}:t"), B(T["x_btn_schedule"], callback_data=f"x:ga:{gid}:s")],
        [B(T["x_btn_group_add"], callback_data=f"x:g:{gid}:add"), B(T["x_btn_group_remove"], callback_data=f"x:g:{gid}:rem")],
        [B(T["x_btn_group_stop"], callback_data=f"x:g:{gid}:stop"), B(T["x_btn_group_start"], callback_data=f"x:g:{gid}:start")],
        [B(T["x_btn_delete"], callback_data=f"x:g:{gid}:del")],
        back_row("x:g"),
    ])
    await _edit(q, text, kb)


def policy_line_timer(p: dict) -> str:
    if not p:
        return T["x_inherit"]
    v = p.get("timer_limit_seconds")
    if v is None:
        return T["x_inherit"]
    if v == 0:
        return T["x_unlimited"]
    return f"{fmt_dur(v)} / {T['x_reset_' + (p.get('timer_reset') or 'none')]}"


def policy_line_sched(p: dict) -> str:
    s = (p or {}).get("schedule")
    if not s or not s.get("enabled", True) or not s.get("rules"):
        return T["x_inherit"] if not s else T["x_off"]
    dn = day_names()
    parts = []
    for r in s["rules"]:
        days = r.get("days") or []
        d = T["x_everyday"] if len(days) == 7 else ",".join(dn[i] for i in days)
        parts.append(f"{d} {r['start']}–{r['end']}")
    return "; ".join(parts) + f" ({s.get('tz') or T['x_panel_tz']})"


async def group_members(group_id: int):
    """Grup üyeleri: panel /api/user listesi group filtresi desteklemese de güvenli: tüm kullanıcıları çekip süz."""
    users = await mz().list_users()
    return [u["username"] for u in users if (u.get("group_id") == group_id or (u.get("group") or {}).get("id") == group_id)]


async def group_action(q, context, gid: int, act: str):
    c = mz()
    if act in ("ren", "lim", "add", "rem"):
        context.user_data["x_await"] = {"kind": f"g_{act}", "gid": gid}
        return await q.message.reply_text(T[f"x_ask_g_{act}"])
    if act == "del":
        return await _edit(q, T["x_confirm_group_del"], M([[B(T["x_btn_yes"], callback_data=f"x:g:{gid}:delok"),
                                                             B(T["x_btn_no"], callback_data=f"x:g:{gid}")]]))
    if act == "delok":
        try:
            r = await c.delete_group(gid)
            return await _edit(q, T["x_group_deleted"].format(n=r.get("members_released", 0)), M([back_row("x:g")]))
        except Exception as e:
            return await _edit(q, _err(e), M([back_row("x:g")]))
    if act in ("stop", "start"):
        try:
            names = await group_members(gid)
            n = 0
            for u in names:
                await c.set_status(u, "disabled" if act == "stop" else "active")
                n += 1
            return await _edit(q, T["x_group_bulk_status"].format(n=n, act=T["x_act_" + act]), M([back_row(f"x:g:{gid}")]))
        except Exception as e:
            return await _edit(q, _err(e), M([back_row(f"x:g:{gid}")]))


# ============================================================ kullanıcı: durdur/başlat

async def toggle_user(q, username: str, page: str = "0"):
    c = mz()
    try:
        u = await c.get_user(username)
        new = "disabled" if u.get("status") == "active" else "active"
        await c.set_status(username, new)
        await q.answer(T["x_user_status_set"].format(user=username, st=T["x_st_" + new]), show_alert=True)
    except Exception as e:
        await q.answer(str(e)[:190], show_alert=True)


# ============================================================ cihazlar (Device Limit)

async def devices_view(q, username: str):
    try:
        d = await mz().list_devices(username)
    except Exception as e:
        return await _edit(q, _err(e), M([back_row(f"udetail:0:{username}")]))
    lim = d.get("effective_limit")
    own = d.get("device_limit")
    src = {"user": T["x_src_user"], "group": T["x_src_group"], "admin": T["x_src_admin"], "default": T["x_src_default"]}.get(
        d.get("source"), d.get("source") or "-")
    lines = [T["x_dev_head"].format(user=username, count=d.get("count", 0),
                                    limit=T["x_unlimited"] if not lim else lim, src=src,
                                    enabled=T["x_on"] if d.get("enabled") else T["x_off"])]
    rows = []
    for dev in d.get("devices", [])[:20]:
        ic = {"active": "🟢", "idle": "⚪️", "blocked": "⛔️"}.get(dev["state"], "⚪️")
        nm = dev.get("name") or dev.get("model") or dev.get("platform") or f"#{dev['id']}"
        lines.append(f"{ic} {nm} · {dev.get('platform') or '-'} {dev.get('os_version') or ''} · {str(dev.get('last_seen'))[:16].replace('T', ' ')}")
        blocked = dev["state"] == "blocked"
        rows.append([B(f"🗑 {nm[:18]}", callback_data=f"x:dd:{username}:{dev['id']}"),
                     B(T["x_btn_unblock"] if blocked else T["x_btn_block"],
                       callback_data=f"x:db:{username}:{dev['id']}:{0 if blocked else 1}")])
    if not d.get("devices"):
        lines.append(T["x_dev_none"])
    rows += [
        [B(T["x_btn_dev_add"], callback_data=f"x:d:{username}:add"), B(T["x_btn_devlimit"], callback_data=f"x:d:{username}:lim")],
        [B(T["x_btn_dev_reset"], callback_data=f"x:d:{username}:rst")],
        back_row(f"udetail:0:{username}"),
    ]
    await _edit(q, "\n".join(lines), M(rows))


# ============================================================ etkin kullanım sayacı + saat/gün

async def access_view(q, scope: str, key):
    """scope: 'u' (ulanyjy, key=ad) ya da 'g' (grup, key=id)"""
    c = mz()
    try:
        if scope == "u":
            v = await c.get_access(key)
        else:
            v = await c.get_group_access(int(key))
    except Exception as e:
        return await _edit(q, _err(e), M([back_row(f"udetail:0:{key}" if scope == "u" else f"x:g:{key}")]))
    if scope == "g":
        pol = v.get("policy") or {}
        text = T["x_acc_group"].format(timer=policy_line_timer(pol), sched=policy_line_sched(pol))
        kb = M([[B(T["x_btn_timer"], callback_data=f"x:ga:{key}:t"), B(T["x_btn_schedule"], callback_data=f"x:ga:{key}:s")],
                back_row(f"x:g:{key}")])
        return await _edit(q, text, kb)
    eff, st, own = v.get("effective") or {}, v.get("state") or {}, v.get("policy") or {}
    reason = st.get("auto_disabled_reason")
    sched_ok = st.get("schedule_allowed_now")
    nxt = st.get("next_schedule_change")
    text = T["x_acc_user"].format(
        user=key,
        timer=(f"{fmt_dur(st.get('timer_used_seconds'))} / {fmt_dur(eff.get('timer_limit_seconds'))} "
               f"({T['x_remaining']}: {fmt_dur(st.get('timer_remaining_seconds'))})") if eff.get("timer_limit_seconds") else T["x_unlimited"],
        reset=T["x_reset_" + (eff.get("timer_reset") or "none")],
        sched=policy_line_sched({"schedule": eff.get("schedule")}),
        now=(T["x_allowed"] if sched_ok else T["x_blocked"]) if eff.get("schedule") else "-",
        nxt=(nxt[:16].replace("T", " ") + " UTC") if nxt else "-",
        state=T["x_reason_" + reason] if reason else T["x_reason_none"],
        src=T["x_src_" + {"user": "user", "group": "group"}.get(eff.get("timer_source"), "default")])
    kb = M([
        [B(T["x_btn_timer"], callback_data=f"x:a:{key}:t"), B(T["x_btn_schedule"], callback_data=f"x:a:{key}:s")],
        [B(T["x_btn_timer_reset"], callback_data=f"x:a:{key}:ta:reset"), B(T["x_btn_timer_add"], callback_data=f"x:a:{key}:tadd")],
        [B(T["x_btn_acc_clear"], callback_data=f"x:a:{key}:clr")],
        back_row(f"udetail:0:{key}"),
    ])
    await _edit(q, text, kb)


def _pol_back(scope, key):
    return f"x:a:{key}" if scope == "u" else f"x:ga:{key}"


async def put_policy(scope, key, body):
    c = mz()
    return await (c.put_access(key, body) if scope == "u" else c.put_group_access(int(key), body))


async def timer_menu(q, context, scope, key):
    rows = [[B("30 dk", callback_data=f"x:ts:{scope}:{key}:1800"), B("60 dk", callback_data=f"x:ts:{scope}:{key}:3600"),
             B("2 sa", callback_data=f"x:ts:{scope}:{key}:7200")],
            [B("3 sa", callback_data=f"x:ts:{scope}:{key}:10800"), B("6 sa", callback_data=f"x:ts:{scope}:{key}:21600"),
             B(T["x_unlimited"], callback_data=f"x:ts:{scope}:{key}:0")],
            [B(T["x_btn_custom"], callback_data=f"x:ts:{scope}:{key}:ask"),
             B(T["x_inherit"], callback_data=f"x:ts:{scope}:{key}:inh")],
            [B(T["x_reset_none"], callback_data=f"x:tr:{scope}:{key}:none"), B(T["x_reset_daily"], callback_data=f"x:tr:{scope}:{key}:daily")],
            [B(T["x_reset_weekly"], callback_data=f"x:tr:{scope}:{key}:weekly"), B(T["x_reset_monthly"], callback_data=f"x:tr:{scope}:{key}:monthly")],
            back_row(_pol_back(scope, key))]
    await _edit(q, T["x_timer_menu"], M(rows))


# ---- takvim taslağı (kullanıcı adım adım düzenler, "Kaydet" ile panele yazılır)

def _draft(context):
    return context.user_data.get("x_sched")


def sched_kb(d):
    dn = day_names()
    days = d["days"]
    drow1 = [B(("✅" if i in days else "⬜️") + dn[i], callback_data=f"x:sd:{i}") for i in range(4)]
    drow2 = [B(("✅" if i in days else "⬜️") + dn[i], callback_data=f"x:sd:{i}") for i in range(4, 7)]
    return M([drow1, drow2,
              [B(T["x_btn_sc_start"].format(v=d["start"]), callback_data="x:ss"), B(T["x_btn_sc_end"].format(v=d["end"]), callback_data="x:se")],
              [B(T["x_btn_tz"].format(v=d["tz"] or T["x_panel_tz"]), callback_data="x:stz")],
              [B(T["x_btn_save"], callback_data="x:sok"), B(T["x_btn_sched_clear"], callback_data="x:sx")],
              back_row(_pol_back(d["scope"], d["key"]))])


def sched_text(d):
    dn = day_names()
    days = ", ".join(dn[i] for i in sorted(d["days"])) or "-"
    return T["x_sched_edit"].format(days=days, start=d["start"], end=d["end"], tz=d["tz"] or T["x_panel_tz"])


async def sched_open(q, context, scope, key):
    d = {"scope": scope, "key": key, "days": set(range(7)), "start": "08:00", "end": "22:00", "tz": ""}
    try:
        v = await (mz().get_access(key) if scope == "u" else mz().get_group_access(int(key)))
        pol = (v.get("policy") or {}) if scope == "u" else (v.get("policy") or {})
        s = pol.get("schedule")
        if s and s.get("rules"):
            r = s["rules"][0]
            d.update(days=set(r.get("days") or range(7)), start=r["start"], end=r["end"], tz=s.get("tz") or "")
    except Exception:
        pass
    context.user_data["x_sched"] = d
    await _edit(q, sched_text(d), sched_kb(d))


# ============================================================ genel bakış

async def overview(q, offset: int):
    try:
        d = await mz().access_overview(offset=offset, limit=PAGE)
    except Exception as e:
        return await _edit(q, _err(e), M([back_row("x:home")]))
    rows, lines = [], [T["x_ov_title"].format(total=d.get("total", 0))]
    for u in d.get("users", []):
        flag = {"timer": "⏱", "schedule": "🕒"}.get(u.get("auto_disabled_reason"), "✅" if u.get("status") == "active" else "🚫")
        rem = u.get("timer_remaining_seconds")
        extra = f" · {fmt_dur(rem)}" if rem is not None else ""
        lines.append(f"{flag} {u['username']}{extra}")
        rows.append([B(f"{flag} {u['username']}", callback_data=f"x:a:{u['username']}")])
    nav = []
    if offset > 0:
        nav.append(B("◀️", callback_data=f"x:ov:{max(0, offset - PAGE)}"))
    if offset + PAGE < d.get("total", 0):
        nav.append(B("▶️", callback_data=f"x:ov:{offset + PAGE}"))
    if nav:
        rows.append(nav)
    rows.append(back_row("x:home"))
    await _edit(q, "\n".join(lines), M(rows))


# ============================================================ callback dağıtıcı

async def on_x_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    p = q.data.split(":")
    cmd = p[1]
    c = mz()
    try:
        if cmd == "home":
            context.user_data.pop("x_await", None)
            return await show_home(q, edit=True)
        if cmd == "panel":
            if len(p) > 2 and p[2] == "toggle":
                cfg = config.load()
                await c.google_patch_settings({"enabled": not cfg.get("enabled", True)})
                config.update(enabled=not cfg.get("enabled", True))
            return await panel_status(q)
        if cmd == "ov":
            return await overview(q, int(p[2]))
        if cmd == "g":
            if len(p) == 2:
                return await groups_list(q)
            if p[2] == "new":
                context.user_data["x_await"] = {"kind": "g_new"}
                return await q.message.reply_text(T["x_ask_g_new"])
            if len(p) == 3:
                return await group_view(q, int(p[2]))
            return await group_action(q, context, int(p[2]), p[3])
        if cmd == "ut":
            await toggle_user(q, p[2])
            return await _refresh_detail(q, p[2])
        if cmd == "d":
            u = p[2]
            if len(p) == 3:
                return await devices_view(q, u)
            if p[3] in ("add", "lim"):
                context.user_data["x_await"] = {"kind": f"d_{p[3]}", "user": u}
                return await q.message.reply_text(T[f"x_ask_d_{p[3]}"])
            if p[3] == "rst":
                return await _edit(q, T["x_confirm_dev_reset"], M([[B(T["x_btn_yes"], callback_data=f"x:d:{u}:rstok"),
                                                                     B(T["x_btn_no"], callback_data=f"x:d:{u}")]]))
            if p[3] == "rstok":
                await c.reset_devices(u)
                return await devices_view(q, u)
        if cmd == "dd":
            await c.delete_device(p[2], int(p[3]))
            return await devices_view(q, p[2])
        if cmd == "db":
            await c.block_device(p[2], int(p[3]), block=p[4] == "1")
            return await devices_view(q, p[2])
        if cmd in ("a", "ga"):
            scope, key = ("u", p[2]) if cmd == "a" else ("g", p[2])
            if len(p) == 3:
                return await access_view(q, scope, key)
            act = p[3]
            if act == "t":
                return await timer_menu(q, context, scope, key)
            if act == "s":
                return await sched_open(q, context, scope, key)
            if act == "ta":
                await c.timer_action(key, p[4])
                return await access_view(q, scope, key)
            if act == "tadd":
                context.user_data["x_await"] = {"kind": "t_add", "user": key}
                return await q.message.reply_text(T["x_ask_t_add"])
            if act == "clr":
                await c.delete_access(key)
                return await access_view(q, scope, key)
        if cmd == "ts":                      # x:ts:scope:key:value
            scope, key, val = p[2], p[3], p[4]
            if val == "ask":
                context.user_data["x_await"] = {"kind": "t_set", "scope": scope, "key": key}
                return await q.message.reply_text(T["x_ask_t_set"])
            await put_policy(scope, key, {"timer_limit_seconds": None if val == "inh" else int(val)})
            return await access_view(q, scope, key)
        if cmd == "tr":
            await put_policy(p[2], p[3], {"timer_reset": p[4]})
            return await access_view(q, p[2], p[3])
        if cmd in ("sd", "ss", "se", "stz", "sok", "sx"):
            d = _draft(context)
            if not d:
                return await _edit(q, T["x_sched_expired"], M([back_row("x:home")]))
            if cmd == "sd":
                i = int(p[2])
                d["days"].symmetric_difference_update({i})
                return await _edit(q, sched_text(d), sched_kb(d))
            if cmd in ("ss", "se", "stz"):
                context.user_data["x_await"] = {"kind": "sc_" + cmd[1:]}
                return await q.message.reply_text(T["x_ask_sc_" + cmd[1:]])
            if cmd == "sx":
                await put_policy(d["scope"], d["key"], {"schedule": None})
                context.user_data.pop("x_sched", None)
                return await access_view(q, d["scope"], d["key"])
            if cmd == "sok":
                if not d["days"]:
                    return await q.answer(T["x_sched_no_days"], show_alert=True)
                body = {"schedule": {"enabled": True, "tz": d["tz"], "rules": [
                    {"days": sorted(d["days"]), "start": d["start"], "end": d["end"]}]}}
                await put_policy(d["scope"], d["key"], body)
                context.user_data.pop("x_sched", None)
                return await access_view(q, d["scope"], d["key"])
    except (MarzbanError, MarzbanNotFound, Exception) as e:   # noqa: B014
        log.warning("x: callback hatası (%s): %s", q.data, e)
        await q.message.reply_text(_err(e))


async def _refresh_detail(q, username):
    import bot as botmod
    row = db.get(username)
    if row:
        await _edit(q, botmod.build_user_detail(row), botmod.build_user_detail_kb(username, 0))


# ============================================================ metin girişi

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    st = context.user_data.get("x_await")
    if not st:
        return False
    msg = update.message
    text = (msg.text or "").strip()
    kind, c = st["kind"], mz()
    try:
        if kind == "g_new":
            context.user_data.pop("x_await")
            g = await c.create_group(text[:64])
            await msg.reply_text(T["x_group_created"].format(name=g["name"]), reply_markup=M([back_row(f"x:g:{g['id']}", "x_btn_open")]))
        elif kind == "g_ren":
            context.user_data.pop("x_await")
            gs = {g["id"]: g for g in await c.list_groups()}
            g = gs[st["gid"]]
            await c.update_group(st["gid"], {"name": text[:64], "description": g.get("description"),
                                             "device_limit": g.get("device_limit"), "protocols": g.get("protocols"),
                                             "branding": g.get("branding")})
            await msg.reply_text(T["x_done"], reply_markup=M([back_row(f"x:g:{st['gid']}")]))
        elif kind == "g_lim":
            context.user_data.pop("x_await")
            val = None if text.lower() in ("-", "mirasla", "miras", "inherit") else int(text)
            gs = {g["id"]: g for g in await c.list_groups()}
            g = gs[st["gid"]]
            await c.update_group(st["gid"], {"name": g["name"], "description": g.get("description"), "device_limit": val,
                                             "protocols": g.get("protocols"), "branding": g.get("branding")})
            await msg.reply_text(T["x_done"], reply_markup=M([back_row(f"x:g:{st['gid']}")]))
        elif kind in ("g_add", "g_rem"):
            context.user_data.pop("x_await")
            names = [n for n in re.split(r"[\s,;]+", text) if n]
            r = await c.assign_group(names, st["gid"] if kind == "g_add" else None)
            await msg.reply_text(T["x_assigned"].format(n=r.get("moved", 0), sel=r.get("selected", len(names))),
                                 reply_markup=M([back_row(f"x:g:{st['gid']}")]))
        elif kind == "d_add":
            context.user_data.pop("x_await")
            parts = text.split(None, 1)
            await c.add_device(st["user"], parts[0], parts[1] if len(parts) > 1 else None)
            await msg.reply_text(T["x_done"], reply_markup=M([back_row(f"x:d:{st['user']}")]))
        elif kind == "d_lim":
            context.user_data.pop("x_await")
            val = None if text in ("-",) else int(text)
            if val is not None and not 0 <= val <= 1000:
                raise ValueError(T["x_bad_number"])
            await c.modify_user(st["user"], device_limit=val)
            await msg.reply_text(T["x_done"], reply_markup=M([back_row(f"x:d:{st['user']}")]))
        elif kind == "t_set":
            sec = parse_duration_s(text)
            if sec is None:
                return await _reply_retry(msg, "x_bad_duration")
            context.user_data.pop("x_await")
            await put_policy(st["scope"], st["key"], {"timer_limit_seconds": sec})
            await msg.reply_text(T["x_done"], reply_markup=M([back_row(_pol_back(st["scope"], st["key"]))]))
        elif kind == "t_add":
            sec = parse_duration_s(text)
            if not sec:
                return await _reply_retry(msg, "x_bad_duration")
            context.user_data.pop("x_await")
            await c.timer_action(st["user"], "add", sec)
            await msg.reply_text(T["x_done"], reply_markup=M([back_row(f"x:a:{st['user']}")]))
        elif kind in ("sc_s", "sc_e"):
            v = parse_hhmm(text)
            d = _draft(context)
            if not v or not d:
                return await _reply_retry(msg, "x_bad_time")
            context.user_data.pop("x_await")
            d["start" if kind == "sc_s" else "end"] = v
            await msg.reply_text(sched_text(d), reply_markup=sched_kb(d))
        elif kind == "sc_tz":
            d = _draft(context)
            context.user_data.pop("x_await")
            if d:
                d["tz"] = "" if text == "-" else text
                await msg.reply_text(sched_text(d), reply_markup=sched_kb(d))
        else:
            context.user_data.pop("x_await", None)
            return False
    except ValueError:
        await _reply_retry(msg, "x_bad_number")
    except Exception as e:
        log.warning("x_await hatası (%s): %s", kind, e)
        await msg.reply_text(_err(e))
    return True


async def _reply_retry(msg, key):
    await msg.reply_text(T[key])
    return True


def register(app, admin_only):
    app.add_handler(CallbackQueryHandler(admin_only(on_x_callback), pattern="^x:"))
