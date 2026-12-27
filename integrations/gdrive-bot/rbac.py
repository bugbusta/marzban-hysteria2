"""
Çok yöneticili (RBAC) yetkilendirme.

Roller
  owner  : config.admin_ids içindeki ana yöneticiler (eski davranış aynen sürer, her şeye erişir)
  sub    : bot_admins tablosundaki alt yöneticiler (varsayılan olarak HİÇBİR yetkisi yoktur)
  system : arka plan işleri / panel eşitlemesi (aktör yok) — kısıtlanmaz

Savunma katmanları (hepsi birbirinden bağımsız çalışır)
  1. Telegram kapısı  : bot.py `admin_only` -> authorize_callback / authorize_text (menü gizlemeden bağımsız)
  2. Servis katmanı   : sync.py giriş noktaları require_owner / require_owns çağırır
  3. API katmanı      : marzban_api._request her isteği guard_api() ile denetler (+ liste yanıtlarını süzer);
                        yani bir işleyici unutulsa bile yetkisiz Marzban çağrısı yapılamaz
  4. Veritabanı       : user_owners / bot_admins üzerinde tetikleyiciler (kota, pasif yönetici, yetim kullanıcı),
                        audit_log salt-eklemeli (silinemez/değiştirilemez; 365 günden eskisi temizlenebilir)

Sahiplik: user_owners(username -> owner_tg). Satırı olmayan kullanıcı ana yöneticilere aittir (mevcut tüm kullanıcılar).
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, field

import config
import db

log = logging.getLogger("rbac")

# ---------------------------------------------------------------- yetki kataloğu (hepsi varsayılan KAPALI)
PERMS = (
    "user_view", "user_add", "user_edit", "user_delete", "user_expire", "user_traffic",
    "groups", "device_limit", "access", "happ", "drive", "backup", "sync",
)
# anahtar -> (tr, tm) kısa ad; asıl metinler lang dosyalarında (rb_p_<anahtar>)
PRESETS = {
    "readonly": ("user_view",),
    "reseller": ("user_view", "user_add", "user_expire", "user_traffic", "drive", "sync"),
    "manager": ("user_view", "user_add", "user_edit", "user_delete", "user_expire", "user_traffic", "drive", "sync",
                "groups", "device_limit", "access", "happ", "backup"),
}
USER_PERMS = tuple(p for p in PERMS if p not in ("backup",))


class Forbidden(PermissionError):
    """Yetkisiz işlem. str(e) kullanıcıya gösterilebilir (kısa, sızıntısız)."""


@dataclass(frozen=True)
class Actor:
    tg_id: int
    role: str                        # owner | sub
    name: str = ""
    perms: frozenset = field(default_factory=frozenset)
    max_users: int | None = None
    max_gb: float | None = None
    max_days: int | None = None

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"

    def can(self, perm: str) -> bool:
        return self.is_owner or perm in self.perms


CURRENT: contextvars.ContextVar = contextvars.ContextVar("rbac_actor", default=None)


def current() -> Actor | None:
    return CURRENT.get()


def is_scoped() -> bool:
    a = CURRENT.get()
    return a is not None and not a.is_owner


@contextlib.contextmanager
def acting_as(actor: Actor | None):
    tok = CURRENT.set(actor)
    try:
        yield actor
    finally:
        CURRENT.reset(tok)


@contextlib.contextmanager
def system():
    """Yetkisi zaten doğrulanmış iç işler (Drive eşitleme vb.) için aktörsüz bağlam."""
    tok = CURRENT.set(None)
    try:
        yield
    finally:
        CURRENT.reset(tok)


# ---------------------------------------------------------------- şema (db.init içinden çağrılır)
SCHEMA = """
CREATE TABLE IF NOT EXISTS bot_admins (
    tg_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0,1)),
    perms TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(perms)),
    max_users INTEGER CHECK (max_users IS NULL OR max_users >= 0),
    max_gb REAL CHECK (max_gb IS NULL OR max_gb >= 0),
    max_days INTEGER CHECK (max_days IS NULL OR max_days >= 0),
    created_by INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS user_owners (
    username TEXT PRIMARY KEY,
    owner_tg INTEGER NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_user_owners_owner ON user_owners(owner_tg);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actor_tg INTEGER,
    actor_name TEXT,
    role TEXT,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT,
    result TEXT NOT NULL DEFAULT 'ok'
);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_log(actor_tg, id);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

CREATE TRIGGER IF NOT EXISTS trg_owner_ins BEFORE INSERT ON user_owners
BEGIN
    SELECT RAISE(ABORT, 'rbac: owner is not an active sub-admin')
      WHERE NOT EXISTS (SELECT 1 FROM bot_admins WHERE tg_id = NEW.owner_tg AND active = 1);
    SELECT RAISE(ABORT, 'rbac: quota exceeded')
      WHERE (SELECT max_users FROM bot_admins WHERE tg_id = NEW.owner_tg) IS NOT NULL
        AND (SELECT COUNT(*) FROM user_owners WHERE owner_tg = NEW.owner_tg)
            >= (SELECT max_users FROM bot_admins WHERE tg_id = NEW.owner_tg);
END;
CREATE TRIGGER IF NOT EXISTS trg_owner_upd BEFORE UPDATE OF owner_tg ON user_owners
BEGIN
    SELECT RAISE(ABORT, 'rbac: ownership cannot be reassigned silently');
END;
CREATE TRIGGER IF NOT EXISTS trg_admin_del BEFORE DELETE ON bot_admins
BEGIN
    SELECT RAISE(ABORT, 'rbac: sub-admin still owns users')
      WHERE EXISTS (SELECT 1 FROM user_owners WHERE owner_tg = OLD.tg_id);
END;
CREATE TRIGGER IF NOT EXISTS trg_audit_upd BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'rbac: audit log is append-only');
END;
CREATE TRIGGER IF NOT EXISTS trg_audit_del BEFORE DELETE ON audit_log
WHEN OLD.ts > datetime('now', '-365 days')
BEGIN
    SELECT RAISE(ABORT, 'rbac: audit log is append-only');
END;
"""


def init(conn) -> None:
    """Yalnızca YENİ tablolar/tetikleyiciler; mevcut tablolara ve verilere dokunmaz (güvenli, tekrar çalıştırılabilir)."""
    conn.executescript(SCHEMA)


# ---------------------------------------------------------------- aktör çözümleme (kısa önbellek)
_cache: dict = {}
_cache_lock = threading.Lock()
_TTL = 2.0


def invalidate() -> None:
    with _cache_lock:
        _cache.clear()


def _owner_ids() -> list:
    return [int(x) for x in (config.load().get("admin_ids") or []) if str(x).lstrip("-").isdigit()]


def _row_to_actor(r) -> Actor:
    try:
        perms = frozenset(p for p in json.loads(r["perms"] or "[]") if p in PERMS)
    except Exception:
        perms = frozenset()
    return Actor(tg_id=int(r["tg_id"]), role="sub", name=r["name"] or "", perms=perms,
                 max_users=r["max_users"], max_gb=r["max_gb"], max_days=r["max_days"])


def resolve(tg_id: int | None) -> Actor | None:
    """Telegram kimliği -> Actor (owner / aktif sub) ya da None (yetkisiz / pasif)."""
    if tg_id is None:
        return None
    tg_id = int(tg_id)
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(tg_id)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    actor = None
    if tg_id in _owner_ids():
        actor = Actor(tg_id=tg_id, role="owner", name="owner", perms=frozenset(PERMS))
    else:
        with db._lock, db._session() as c:
            r = c.execute("SELECT * FROM bot_admins WHERE tg_id=? AND active=1", (tg_id,)).fetchone()
        if r:
            actor = _row_to_actor(r)
    with _cache_lock:
        _cache[tg_id] = (now, actor)
    return actor


# ---------------------------------------------------------------- alt yönetici yönetimi (yalnızca owner çağırmalı)
def _need_owner():
    a = CURRENT.get()
    if a is not None and not a.is_owner:
        raise Forbidden("owner only")


def list_admins() -> list:
    with db._lock, db._session() as c:
        rows = c.execute("""SELECT a.*, (SELECT COUNT(*) FROM user_owners o WHERE o.owner_tg=a.tg_id) AS users
                            FROM bot_admins a ORDER BY a.created_at, a.tg_id""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["perms"] = sorted(_row_to_actor(r).perms)
        out.append(d)
    return out


def get_admin(tg_id: int) -> dict | None:
    for a in list_admins():
        if a["tg_id"] == int(tg_id):
            return a
    return None


def add_admin(tg_id: int, name: str, created_by: int | None = None) -> None:
    _need_owner()
    tg_id = int(tg_id)
    if tg_id in _owner_ids():
        raise ValueError("owner")
    with db._lock, db._session() as c:
        if c.execute("SELECT 1 FROM bot_admins WHERE tg_id=?", (tg_id,)).fetchone():
            raise ValueError("exists")
        c.execute("INSERT INTO bot_admins (tg_id, name, active, perms, created_by) VALUES (?,?,1,'[]',?)",
                  (tg_id, (name or "")[:64], created_by))
    invalidate()


def update_admin(tg_id: int, **fields) -> None:
    _need_owner()
    allowed = {"name", "active", "perms", "max_users", "max_gb", "max_days"}
    sets, vals = [], []
    for k, v in fields.items():
        if k not in allowed:
            raise ValueError(k)
        if k == "perms":
            v = json.dumps(sorted(p for p in v if p in PERMS))
        if k == "name":
            v = (v or "")[:64]
        if k == "active":
            v = 1 if v else 0
        sets.append(f"{k}=?")
        vals.append(v)
    if not sets:
        return
    sets.append("updated_at=CURRENT_TIMESTAMP")
    with db._lock, db._session() as c:
        c.execute(f"UPDATE bot_admins SET {', '.join(sets)} WHERE tg_id=?", (*vals, int(tg_id)))
    invalidate()


def toggle_perm(tg_id: int, perm: str) -> bool:
    if perm not in PERMS:
        raise ValueError(perm)
    a = get_admin(tg_id)
    if not a:
        raise ValueError("missing")
    cur = set(a["perms"])
    cur.symmetric_difference_update({perm})
    update_admin(tg_id, perms=cur)
    return perm in cur


def remove_admin(tg_id: int, transfer: bool = True) -> int:
    """Alt yöneticiyi siler. transfer=True: kullanıcıları ana yöneticiye geçer (satırları silinir). Kullanıcılar
    Marzban'dan SİLİNMEZ. Dönen değer: devredilen kullanıcı sayısı."""
    _need_owner()
    n = 0
    with db._lock, db._session() as c:
        if transfer:
            n = c.execute("DELETE FROM user_owners WHERE owner_tg=?", (int(tg_id),)).rowcount
        c.execute("DELETE FROM bot_admins WHERE tg_id=?", (int(tg_id),))
    invalidate()
    return n


# ---------------------------------------------------------------- sahiplik
def owner_of(username: str) -> int | None:
    with db._lock, db._session() as c:
        r = c.execute("SELECT owner_tg FROM user_owners WHERE username=?", (username,)).fetchone()
    return int(r["owner_tg"]) if r else None


def owns(actor: Actor | None, username: str) -> bool:
    if actor is None or actor.is_owner:
        return True
    return owner_of(username) == actor.tg_id


def owned_usernames(tg_id: int) -> set:
    with db._lock, db._session() as c:
        return {r["username"] for r in c.execute("SELECT username FROM user_owners WHERE owner_tg=?", (int(tg_id),))}


def count_owned(tg_id: int) -> int:
    with db._lock, db._session() as c:
        return c.execute("SELECT COUNT(*) FROM user_owners WHERE owner_tg=?", (int(tg_id),)).fetchone()[0]


def claim(username: str, tg_id: int) -> bool:
    """Kullanıcıyı oluşturmadan ÖNCE rezerve eder (iki yönetici aynı adı yarıştıramaz; kota/aktiflik tetikleyicide denetlenir).
    False: ad başka birine ait. Kota aşımı Forbidden('quota')."""
    import sqlite3
    try:
        with db._lock, db._session() as c:
            c.execute("INSERT INTO user_owners (username, owner_tg) VALUES (?,?)", (username, int(tg_id)))
        return True
    except sqlite3.DatabaseError as e:          # RAISE(ABORT) de IntegrityError olarak gelir: iletiye göre ayır
        msg = str(e)
        if "quota" in msg:
            raise Forbidden("quota") from e
        if "rbac:" in msg:
            raise Forbidden("owner") from e
        if "UNIQUE" in msg or "PRIMARY" in msg:
            return False
        raise


def release(username: str, tg_id: int | None = None) -> None:
    with db._lock, db._session() as c:
        if tg_id is None:
            c.execute("DELETE FROM user_owners WHERE username=?", (username,))
        else:
            c.execute("DELETE FROM user_owners WHERE username=? AND owner_tg=?", (username, int(tg_id)))


def rename_owned(old: str, new: str) -> None:
    with db._lock, db._session() as c:
        c.execute("UPDATE OR IGNORE user_owners SET username=? WHERE username=?", (new, old))


def transfer_user(username: str, tg_id: int | None) -> None:
    """Owner: kullanıcıyı başka bir alt yöneticiye (ya da None=ana yönetici) devreder."""
    _need_owner()
    with db._lock, db._session() as c:
        c.execute("DELETE FROM user_owners WHERE username=?", (username,))
        if tg_id is not None:
            c.execute("INSERT INTO user_owners (username, owner_tg) VALUES (?,?)", (username, int(tg_id)))


def rows_for(actor: Actor | None) -> list:
    """Aktörün görebildiği abonelik satırları (SQL JOIN ile süzülür)."""
    if actor is None or actor.is_owner:
        return db.all_rows()
    with db._lock, db._session() as c:
        rows = c.execute("""SELECT s.* FROM subscriptions s JOIN user_owners o ON o.username = s.username
                            WHERE o.owner_tg=?""", (actor.tg_id,)).fetchall()
    return [dict(r) for r in rows]


def filter_rows(rows: list, key: str = "username") -> list:
    a = CURRENT.get()
    if a is None or a.is_owner:
        return rows
    mine = owned_usernames(a.tg_id)
    return [r for r in rows if (r.get(key) if isinstance(r, dict) else r) in mine]


# ---------------------------------------------------------------- denetim kaydı
def audit(action: str, target: str | None = None, detail: str | None = None, result: str = "ok",
          actor: Actor | None = None) -> None:
    """Asla hata fırlatmaz (denetim yüzünden iş durmasın). Aktör verilmezse mevcut bağlam kullanılır."""
    try:
        a = actor or CURRENT.get()
        with db._lock, db._session() as c:
            c.execute("INSERT INTO audit_log (actor_tg, actor_name, role, action, target, detail, result) VALUES (?,?,?,?,?,?,?)",
                      (a.tg_id if a else None, a.name if a else "system", a.role if a else "system", action[:80],
                       (target or "")[:120] or None, (detail or "")[:500] or None, result))
    except Exception as e:  # noqa: BLE001
        log.warning("audit yazılamadı: %s", e)


def audit_list(offset: int = 0, limit: int = 10, actor_tg: int | None = None, only_denied: bool = False) -> tuple:
    where, args = [], []
    if actor_tg is not None:
        where.append("actor_tg=?")
        args.append(int(actor_tg))
    if only_denied:
        where.append("result='denied'")
    w = ("WHERE " + " AND ".join(where)) if where else ""
    with db._lock, db._session() as c:
        total = c.execute(f"SELECT COUNT(*) FROM audit_log {w}", args).fetchone()[0]
        rows = c.execute(f"SELECT * FROM audit_log {w} ORDER BY id DESC LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()
    return [dict(r) for r in rows], total


def audit_prune(days: int = 365) -> int:
    """365 günden eski kayıtları siler (tetikleyici yalnızca bunlara izin verir)."""
    with db._lock, db._session() as c:
        return c.execute("DELETE FROM audit_log WHERE ts <= datetime('now', ?)", (f"-{max(365, int(days))} days",)).rowcount


# ---------------------------------------------------------------- servis katmanı yardımcıları
def require_owner(what: str = "") -> None:
    a = CURRENT.get()
    if a is not None and not a.is_owner:
        audit("denied:owner_only", what, result="denied")
        raise Forbidden("owner only")


def require(perm: str, username: str | None = None) -> None:
    a = CURRENT.get()
    if a is None or a.is_owner:
        return
    if not a.can(perm):
        audit(f"denied:{perm}", username, result="denied")
        raise Forbidden(f"no permission: {perm}")
    if username is not None and not owns(a, username):
        audit(f"denied:not_owner:{perm}", username, result="denied")
        raise Forbidden("not your user")


def require_owns_all(usernames) -> None:
    a = CURRENT.get()
    if a is None or a.is_owner:
        return
    for u in usernames:
        if not owns(a, u):
            audit("denied:not_owner", u, result="denied")
            raise Forbidden("not your user")


# ---------------------------------------------------------------- Telegram kapısı: callback / metin haritası
OWNER = "owner"          # yalnızca ana yönetici
ANY = None               # her yetkili (alt yönetici dahil)

# (önek, [(alt-örüntü | None, gereken)]): ilk eşleşen kazanır. Listede OLMAYAN her callback yalnızca ana yöneticidir.
_USER_ARG_RE = re.compile(r"^(?:udetail|uref|udel|uren|ugb|udays):\d+:(.+)$")


def _cb_user_perm(data: str, state: dict):
    """-> (gereken, kullanıcı_adı|None). gereken: perm adı | OWNER | ANY"""
    p = data.split(":")
    head = p[0]
    if head == "menu":
        sub = p[1] if len(p) > 1 else ""
        return {"back": (ANY, None), "search": ("user_view", None), "adduser": ("user_add", None),
                "expiring": ("user_view", None), "sync": ("sync", None)}.get(sub, (OWNER, None))
    if head == "list":
        return "user_view", None
    if head == "expdays":
        return "user_view", None
    if head in ("udetail", "uref", "udel", "uren", "ugb", "udays"):
        user = data.split(":", 2)[2] if data.count(":") >= 2 else None
        perm = {"udetail": "user_view", "uref": "drive", "udel": "user_delete", "uren": "user_edit",
                "ugb": "user_traffic", "udays": "user_expire"}[head]
        return perm, user
    if head == "gbpick":
        if "adduser" in state:
            return "user_add", None
        return ("user_traffic", None) if "gb_target" in state else (ANY, None)
    if head == "dayspick":
        if "adduser" in state:
            return "user_add", None
        return ("user_expire", None) if "days_target" in state else (ANY, None)
    if head == "cl":
        act = p[1] if len(p) > 1 else ""
        if act in ("home", "mode", "inactive", "finduser"):
            return OWNER, None
        if act in ("done", "apply", "cancel"):
            return "happ", None
        if act == "add":
            if len(p) > 3 and p[2] == "u":
                return "happ", p[3]
            return OWNER, None                      # '*' ve çoklu hedef: yalnızca ana yönetici
        if act in ("u",):
            return "happ", (p[2] if len(p) > 2 else None)
        if act in ("list", "clear", "clearok"):
            scope = p[2] if len(p) > 2 else "*"
            return ("happ", scope) if scope != "*" else (OWNER, None)
        if act in ("show", "del", "edit"):
            return "happ", ("#id:" + p[2]) if len(p) > 2 else None
        return OWNER, None
    if head == "x":
        cmd = p[1] if len(p) > 1 else ""
        if cmd == "home":
            return ANY, None
        if cmd == "g":
            if len(p) == 2:
                return "groups", None
            if len(p) == 3 and p[2] != "new":
                return "groups", None
            if len(p) > 3 and p[3] in ("add", "rem"):
                return "groups", None
            return OWNER, None
        if cmd == "ut":
            return "user_edit", (p[2] if len(p) > 2 else None)
        if cmd in ("d", "dd", "db"):
            return "device_limit", (p[2] if len(p) > 2 else None)
        if cmd == "a":
            return "access", (p[2] if len(p) > 2 else None)
        if cmd in ("ts", "tr"):
            scope, key = (p[2], p[3]) if len(p) > 3 else ("", "")
            return ("access", key) if scope == "u" else (OWNER, None)
        if cmd in ("sd", "ss", "se", "stz", "sok", "sx"):
            d = state.get("x_sched") or {}
            return ("access", d.get("key")) if d.get("scope") == "u" else (OWNER, None)
        return OWNER, None
    if head == "rb":
        act = p[1] if len(p) > 1 else ""
        if act == "me":
            return ANY, None
        if act == "export":
            return "backup", None
        return OWNER, None
    return OWNER, None


def check_callback(actor: Actor, data: str, state: dict):
    """Alt yönetici için callback'i denetler. Döner: (izinli: bool, neden: str)."""
    if actor.is_owner:
        return True, ""
    need, user = _cb_user_perm(data, state)
    if need == OWNER:
        return False, "owner"
    if need is not None and not actor.can(need):
        return False, need
    if data.startswith(("cl:done", "cl:apply")) and not _cl_targets_ok(actor, state):
        return False, "not_owner"
    if user:
        if user.startswith("#id:"):
            try:
                row = db.custom_get(int(user[4:]))
            except Exception:
                row = None
            user = row["scope"] if row else None
            if user is None:
                return False, "not_found"
        if user == "*" or not owns(actor, user):
            return False, "not_owner"
    return True, ""


_TEXT_PERM = {
    "awaiting_search": "user_view", "awaiting_expiring_range": "user_view",
    "awaiting_new_username": "user_add", "awaiting_custom_gb_new": "user_add", "awaiting_custom_days_new": "user_add",
    "awaiting_custom_gb_existing": "user_traffic", "awaiting_custom_days_existing": "user_expire",
    "awaiting_rename": "user_edit",
    "awaiting_cl_codes": "happ", "awaiting_cl_edit": "happ",
}
_X_TEXT_PERM = {"d_add": "device_limit", "d_lim": "device_limit", "t_set": "access", "t_add": "access",
                "sc_s": "access", "sc_e": "access", "sc_tz": "access", "g_add": "groups", "g_rem": "groups"}


def check_text(actor: Actor, state: dict):
    """Alt yöneticinin metin girişi: yalnızca KENDİ yetkisiyle başlatılmış bir bekleme durumu varsa izin verilir.
    Döner: (izinli, neden). Bekleme yoksa (False, 'idle') -> sessizce yok sayılır."""
    if actor.is_owner:
        return True, ""
    waits = [k for k, v in state.items() if k.startswith("awaiting_") and v]
    xw = state.get("x_await")
    if not waits and not xw:
        return False, "idle"
    for k in waits:
        need = _TEXT_PERM.get(k)
        if need is None:
            return False, "owner"
        if not actor.can(need):
            return False, need
    if xw:
        need = _X_TEXT_PERM.get(xw.get("kind"))
        if need is None:
            return False, "owner"
        if not actor.can(need):
            return False, need
        if xw.get("user") and not owns(actor, xw["user"]):
            return False, "not_owner"
    # hedef kullanıcıyı taşıyan bekleme durumları
    for key in ("awaiting_rename",):
        tgt = state.get(key)
        if isinstance(tgt, dict) and not owns(actor, tgt.get("old", "")):
            return False, "not_owner"
    for key in ("awaiting_custom_gb_existing", "awaiting_custom_days_existing"):
        tgt = state.get(key)
        if isinstance(tgt, dict) and not owns(actor, tgt.get("username", "")):
            return False, "not_owner"
    if state.get("awaiting_cl_codes") and not _cl_targets_ok(actor, state):
        return False, "not_owner"
    ed = state.get("awaiting_cl_edit")
    if ed:
        try:
            row = db.custom_get(int(ed.get("id")))
        except Exception:
            row = None
        if not row or row["scope"] == "*" or not owns(actor, row["scope"]):
            return False, "not_owner"
    return True, ""


def _cl_targets_ok(actor: Actor, state: dict) -> bool:
    targets = (state.get("cl_add") or {}).get("targets") or []
    return bool(targets) and all(t != "*" and owns(actor, t) for t in targets)


# ---------------------------------------------------------------- API katmanı: Marzban isteği koruması
_R_USER = re.compile(r"^/api/user/([^/]+)(/.*)?$")
_USER_FIELD_PERM = {
    "status": "user_edit", "note": "user_edit", "proxies": "user_edit", "inbounds": "user_edit",
    "expire": "user_expire", "on_hold_expire_duration": "user_expire", "on_hold_timeout": "user_expire",
    "data_limit": "user_traffic", "data_limit_reset_strategy": "user_traffic", "next_plan": "user_traffic",
    "group_id": "groups", "device_limit": "device_limit",
}


def _check_caps(actor: Actor, body: dict) -> None:
    if "data_limit" in body and actor.max_gb:
        v = body.get("data_limit")
        if v in (None,):
            pass
        elif int(v) == 0 or int(v) > actor.max_gb * 1024 ** 3 + 1024:
            raise Forbidden(f"traffic limit exceeds your cap ({actor.max_gb:g} GB)")
    if "expire" in body and actor.max_days:
        v = body.get("expire")
        if v is None:
            pass
        elif int(v) == 0 or int(v) > time.time() + actor.max_days * 86400 + 3600:
            raise Forbidden(f"duration exceeds your cap ({actor.max_days} days)")


def _deny(actor: Actor, why: str, method: str, path: str) -> None:
    audit("denied:api", f"{method} {path}", why, result="denied", actor=actor)
    raise Forbidden(why)


def guard_api(method: str, path: str, params=None, body=None) -> None:
    """marzban_api._request içinden çağrılır. Aktör yoksa (sistem) ya da ana yöneticiyse geçer."""
    a = CURRENT.get()
    if a is None or a.is_owner:
        return
    method = method.upper()
    m = _R_USER.match(path)
    if m:
        user, tail = m.group(1), m.group(2) or ""
        if method == "POST" and tail == "" and False:
            pass
        if not owns(a, user):
            _deny(a, "not your user", method, path)
        if tail == "":
            if method == "GET":
                if not any(a.can(p) for p in USER_PERMS):
                    _deny(a, "no permission", method, path)
            elif method == "DELETE":
                if not a.can("user_delete"):
                    _deny(a, "no permission: user_delete", method, path)
            elif method == "PUT":
                body = body or {}
                for k in body:
                    need = _USER_FIELD_PERM.get(k, "user_edit")
                    if not a.can(need):
                        _deny(a, f"no permission: {need}", method, path)
                _check_caps(a, body)
            else:
                _deny(a, "method", method, path)
            return
        if tail in ("/rename", "/revoke_sub"):
            need = "user_edit"
        elif tail == "/reset":
            need = "user_traffic"
        elif tail == "/usage":
            need = "user_view"
        elif tail.startswith("/devices"):
            need = "device_limit"
        elif tail.startswith("/access"):
            need = "access"
        else:
            _deny(a, "path", method, path)
            return
        if not a.can(need):
            _deny(a, f"no permission: {need}", method, path)
        return
    if path == "/api/user" and method == "POST":
        name = (body or {}).get("username", "")
        if not a.can("user_add"):
            _deny(a, "no permission: user_add", method, path)
        if owner_of(name) != a.tg_id:                 # önce claim() ile rezerve edilmiş olmalı
            _deny(a, "not reserved", method, path)
        _check_caps(a, body or {})
        return
    if path == "/api/users" and method == "GET":
        if not a.can("user_view"):
            _deny(a, "no permission: user_view", method, path)
        return                                         # yanıt filter_response ile süzülür
    if path == "/api/groups" and method == "GET":
        if not a.can("groups"):
            _deny(a, "no permission: groups", method, path)
        return
    if path == "/api/groups/assign" and method == "POST":
        if not a.can("groups"):
            _deny(a, "no permission: groups", method, path)
        names = (body or {}).get("usernames") or []
        if not names or any(not owns(a, n) for n in names):
            _deny(a, "not your user", method, path)
        return
    _deny(a, "owner only", method, path)


def filter_response(method: str, path: str, data):
    """Liste yanıtlarında yalnızca aktörün kullanıcılarını bırakır; grup üye sayılarını gizler."""
    a = CURRENT.get()
    if a is None or a.is_owner or data is None:
        return data
    if path == "/api/users" and method.upper() == "GET" and isinstance(data, dict):
        mine = owned_usernames(a.tg_id)
        users = [u for u in data.get("users", []) if u.get("username") in mine]
        return {**data, "users": users, "total": len(users)}
    if path == "/api/groups" and method.upper() == "GET" and isinstance(data, dict):
        out = []
        for g in data.get("groups", []):
            g = dict(g)
            for k in ("members", "member_count", "users", "user_count"):
                if k in g:
                    g[k] = None
            out.append(g)
        return {**data, "groups": out, "ungrouped": None}
    return data


# Başarılı değişikliklerin denetim adı
_AUDIT_NAMES = (
    ("POST", re.compile(r"^/api/user$"), "user.create"),
    ("PUT", re.compile(r"^/api/user/[^/]+$"), "user.modify"),
    ("DELETE", re.compile(r"^/api/user/[^/]+$"), "user.delete"),
    ("PUT", re.compile(r"^/api/user/[^/]+/rename$"), "user.rename"),
    ("POST", re.compile(r"^/api/user/[^/]+/reset$"), "user.reset_usage"),
    ("POST", re.compile(r"^/api/user/[^/]+/revoke_sub$"), "user.revoke_sub"),
    ("POST", re.compile(r"^/api/groups/assign$"), "group.assign"),
    ("POST", re.compile(r"^/api/groups$"), "group.create"),
    ("PUT", re.compile(r"^/api/groups/\d+$"), "group.update"),
    ("DELETE", re.compile(r"^/api/groups/\d+$"), "group.delete"),
    ("POST", re.compile(r"^/api/user/[^/]+/devices"), "device.add"),
    ("DELETE", re.compile(r"^/api/user/[^/]+/devices"), "device.delete"),
    ("PUT", re.compile(r"^/api/user/[^/]+/access"), "access.set"),
    ("POST", re.compile(r"^/api/user/[^/]+/access"), "access.timer"),
    ("DELETE", re.compile(r"^/api/user/[^/]+/access"), "access.clear"),
    ("PUT", re.compile(r"^/api/groups/\d+/access"), "access.group"),
    ("PUT", re.compile(r"^/api/google-api/settings"), "panel.settings"),
)


def audit_api(method: str, path: str, body=None) -> None:
    """Yalnızca bir kişinin (aktör bağlamı) yaptığı, başarılı DEĞİŞTİRİCİ çağrılar kaydedilir (sistem işleri gürültü yapmaz)."""
    a = CURRENT.get()
    if a is None or method.upper() == "GET":
        return
    for mth, rx, name in _AUDIT_NAMES:
        if mth == method.upper() and rx.match(path):
            m = _R_USER.match(path)
            target = m.group(1) if m else ((body or {}).get("username") if isinstance(body, dict) else None)
            detail = None
            if isinstance(body, dict):
                keys = [k for k in body if k not in ("proxies", "inbounds")]
                detail = ",".join(f"{k}={body[k]}" for k in keys[:6] if not isinstance(body[k], (dict, list)))
            audit(name, target, detail)
            return


# Arayüz üzerinden yapılan, API'ye gitmeyen değiştirici işlemler (ayar, ek kodlar, eşitleme...) de denetim kaydına yazılır.
_AUDIT_CB = ("settings:", "cl:add", "cl:del", "cl:edit", "cl:clearok", "cl:apply", "cl:done", "cl:mode", "cl:inactive",
             "menu:sync", "watch:", "watchint:", "wpick:", "rb:export")
_AUDIT_WAIT = ("awaiting_mz_setup", "awaiting_gapi", "awaiting_interval", "awaiting_watch_user", "awaiting_watch_interval",
               "awaiting_oauth_json")


def audit_ui(actor: Actor, callback: str | None, state: dict) -> None:
    """Gizli değer ASLA kaydedilmez: yalnızca hangi alanın değiştiği."""
    if callback:
        if callback.startswith(_AUDIT_CB):
            audit("ui:" + callback.split(":")[0] + ":" + (callback.split(":")[1] if ":" in callback else ""), None, None, actor=actor)
    else:
        for k in _AUDIT_WAIT:
            if state.get(k):
                audit("ui:setting", k.replace("awaiting_", ""), None, actor=actor)
                return
