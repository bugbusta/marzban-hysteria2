"""The Happ lines a Google-Drive-hosted subscription file starts with.

A file on Google Drive has no HTTP headers, so everything Happ normally reads from headers is written as ``#`` lines at the top
of the file instead: ``#providerid``, the directives, and (optionally) the title / announcement / support link / update interval
that the Happ dialog and the group settings define. The result is the same look the panel's own subscription gives, computed from
the same settings, so editing the Happ dialog changes the Drive files too.
Nothing here may raise: a failure yields "no lines" and the Drive file stays as it was.
"""
import base64
import logging
import time
from typing import Dict, List

from app.subscription import happ

log = logging.getLogger("uvicorn.error")


def _b64(text: str) -> str:
    return "base64:" + base64.b64encode(text.encode("utf-8")).decode()


def usage_line(used, limit, expire, bucket_mb: int = 100) -> str:
    """The same numbers the panel sends in its ``subscription-userinfo`` header, as a body line (Drive has no headers).
    Usage is rounded DOWN to ``bucket_mb`` so the file only changes when the shown value would visibly change."""
    step = max(1, int(bucket_mb)) * 1024 * 1024
    used = int(used or 0)
    used -= used % step
    return "#subscription-userinfo: upload=0; download=%d; total=%d; expire=%d" % (used, int(limit or 0), int(expire or 0))


def _usage_wanted():
    from app.google_api import settings as gs
    s = gs.get()
    return (s.include_usage_info, s.usage_bucket_mb)


def lines_for_user(dbuser, branding: bool = True, happ_on: bool = True) -> List[str]:
    lines = _look_lines(dbuser, branding) if happ_on else []
    on, bucket = _usage_wanted()
    if on:
        u = usage_line(getattr(dbuser, "used_traffic", 0), getattr(dbuser, "data_limit", 0), getattr(dbuser, "expire", 0), bucket)
        lines = (lines[:1] + [u] + lines[1:]) if lines else [u]       # #providerid first, usage right behind it
    return lines


SMART_TEXT = {
    "tm": {"expired": "⛔ Möhletiňiz gutardy. Dowam etmek üçin administrator bilen habarlaşyň.",
           "limited": "⚠️ Trafik çäginiz doldy. Dowam etmek üçin administrator bilen habarlaşyň.",
           "disabled": "⛔ Hasabyňyz öçürilen. Administrator bilen habarlaşyň.",
           "days": "⏳ Möhletiňiz gutarmaga {n} gün galdy.", "hours": "⏳ Möhletiňiz gutarmaga {n} sagat galdy.",
           "traffic": "📉 Trafigiňiziň {pct}% ulanyldy, {left} galdy."},
    "tr": {"expired": "⛔ Süreniz doldu. Devam etmek için yönetici ile iletişime geçin.",
           "limited": "⚠️ Trafik kotanız doldu. Devam etmek için yönetici ile iletişime geçin.",
           "disabled": "⛔ Hesabınız devre dışı. Yönetici ile iletişime geçin.",
           "days": "⏳ Sürenizin bitmesine {n} gün kaldı.", "hours": "⏳ Sürenizin bitmesine {n} saat kaldı.",
           "traffic": "📉 Trafiğinizin %{pct} kullanıldı, {left} kaldı."},
}


def _gb(n: float) -> str:
    return "%.1f GB" % (n / 1024 ** 3)


def smart_notice(dbuser, now: float = None, lang: str = "tm", days: int = 3, pct: int = 90) -> str:
    """Rule-based per-user notice (no model, no I/O): the most urgent applicable rule wins, "" when nothing applies.
    Pure function of the user's row + the clock, so it is cheap to run for every user and easy to test."""
    import time as _t
    t = SMART_TEXT.get(lang, SMART_TEXT["tm"])
    now = _t.time() if now is None else now
    status = getattr(getattr(dbuser, "status", None), "value", getattr(dbuser, "status", "")) or ""
    if status in ("expired", "limited", "disabled"):
        return t[status]
    exp = int(getattr(dbuser, "expire", 0) or 0)
    if exp:
        if exp <= now:
            return t["expired"]
        left = exp - now
        if left <= days * 86400:
            return t["hours"].format(n=max(1, int(left // 3600))) if left < 86400 else t["days"].format(n=int(left // 86400) + 1)
    limit, used = int(getattr(dbuser, "data_limit", 0) or 0), int(getattr(dbuser, "used_traffic", 0) or 0)
    if limit and used * 100 >= limit * pct:
        return t["traffic"].format(pct=min(100, used * 100 // limit), left=_gb(max(0, limit - used)))
    return ""


def _look_lines(dbuser, branding: bool = True) -> List[str]:
    from app.db.models import UserGroup
    from app.groups import service as groups
    gb = getattr(dbuser, "group_branding", None)
    lines = happ.body_lines(gb)
    if not lines:                                    # Happ not configured: no Happ lines
        return []
    if not branding:
        return lines
    try:
        from app.models.user import UserResponse
        from app.subscription.share import setup_format_variables
        grp = UserGroup(name=dbuser.group_name or "", branding=gb) if (dbuser.group_name or gb) else None
        b = groups.effective_branding(grp, groups.global_branding())
        variables = None

        def person(text: str) -> str:
            nonlocal variables
            if not text or "{" not in text:
                return text
            if variables is None:
                variables = setup_format_variables(UserResponse.model_validate(dbuser).__dict__)
            return happ.personalize(text, variables)

        extra: List[str] = []
        if b["title"]:
            extra.append("#profile-title: " + _b64(person(b["title"])))
        if str(b["update_interval"] or "0") not in ("0", ""):
            try:
                iv = float(b["update_interval"])
                extra.append("#profile-update-interval: " + (str(int(iv)) if iv == int(iv) else f"{iv:.4f}".rstrip("0").rstrip(".")))
            except (TypeError, ValueError):
                pass
        if b["support_url"]:
            extra.append("#support-url: " + str(b["support_url"]))
        if b["web_page_url"]:
            extra.append("#profile-web-page-url: " + str(b["web_page_url"]))
        from app.google_api import settings as gs
        st = gs.get()
        notice = smart_notice(dbuser, lang=st.bot_language, days=st.smart_days, pct=st.smart_traffic_pct) if st.smart_announce else ""
        # Happ penceresinden kullanıcıya özel yazılan duyuru, gün/trafik uyarısından üstündür; süresi/kotası bitmişse uyarı kalır
        ended = getattr(dbuser.status, "value", dbuser.status) in ("expired", "limited", "disabled") or 0 < int(dbuser.expire or 0) <= time.time()
        if (dbuser.sub_branding or {}).get("announce") and not ended:
            notice = ""
        if notice:                                       # an automatic notice outranks the fixed announcement while it applies
            extra.append("#announce: " + _b64(notice))
        elif b["announce"]:
            extra.append("#announce: " + _b64(person(b["announce"])))
        return lines[:1] + extra + lines[1:]        # #providerid first, then the look, then the directives
    except Exception as exc:
        log.warning("google-api: happ branding lines failed for %s: %s", getattr(dbuser, "username", "?"), exc)
        raise


def lines_for_all(db, branding: bool = True, happ_on: bool = True) -> Dict[str, List[str]]:
    from sqlalchemy.orm import selectinload
    from app.db.models import User
    out: Dict[str, List[str]] = {}
    if not (happ_on and happ.active()):              # no Happ look to write: only the usage bar, from a light column query
        on, bucket = _usage_wanted()
        if on:
            for uname, used, limit, expire in db.query(User.username, User.used_traffic, User.data_limit, User.expire).yield_per(1000):
                out[uname] = [usage_line(used, limit, expire, bucket)]
        return out
    q = db.query(User).options(selectinload(User.group))
    for u in q.yield_per(500):
        try:
            ls = lines_for_user(u, branding)
        except Exception:
            ls = None                   # None = "bu kullanıcının dosyasına dokunma"
        if ls or ls is None:
            out[u.username] = ls
    return out
