"""RBAC testleri (gerçek panel gerekmez: Marzban sahte httpx taşıyıcısıyla simüle edilir). Çalıştır: python -m pytest tests/test_rbac.py -q"""
import asyncio
import json
import os
import sqlite3
import sys
import tempfile
import time

_tmp = tempfile.mkdtemp()
os.environ["MZBOT_CONFIG"] = f"{_tmp}/config.json"
os.environ["MZBOT_DB_PATH"] = f"{_tmp}/data.db"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx
import pytest

import config
import db
import rbac
import sync
from marzban_api import MarzbanClient

OWNER, SUB, SUB2 = 111, 222, 333
STATE = {"users": {}, "groups": [{"id": 1, "name": "G1", "members": 5}], "calls": []}


def handler(request: httpx.Request) -> httpx.Response:
    m, path = request.method, request.url.path
    body = json.loads(request.content) if request.content else {}
    STATE["calls"].append((m, path))
    U = STATE["users"]
    if path == "/api/users":
        return httpx.Response(200, json={"users": list(U.values()), "total": len(U)})
    if path == "/api/inbounds":
        return httpx.Response(200, json={"vless": [{"tag": "in1"}]})
    if path == "/api/groups" and m == "GET":
        return httpx.Response(200, json={"groups": STATE["groups"], "ungrouped": 9})
    if path == "/api/groups/assign":
        return httpx.Response(200, json={"moved": len(body.get("usernames", [])), "selected": len(body.get("usernames", []))})
    if path == "/api/user" and m == "POST":
        if body["username"] in U:
            return httpx.Response(409, json={"detail": "exists"})
        U[body["username"]] = {"username": body["username"], "status": "active", "expire": body.get("expire", 0),
                               "data_limit": body.get("data_limit", 0)}
        return httpx.Response(200, json=U[body["username"]])
    if path.endswith("/rename") and m == "PUT":
        old = path.split("/")[3]
        U[body["username"]] = {**U.pop(old), "username": body["username"]}
        return httpx.Response(200, json=U[body["username"]])
    if path.startswith("/api/user/") and path.count("/") == 3:
        name = path.split("/")[3]
        if name not in U:
            return httpx.Response(404, json={"detail": "User not found"})
        if m == "GET":
            return httpx.Response(200, json=U[name])
        if m == "PUT":
            U[name].update(body)
            return httpx.Response(200, json=U[name])
        if m == "DELETE":
            U.pop(name)
            return httpx.Response(200, json={})
    return httpx.Response(200, json={"ok": True})


@pytest.fixture(autouse=True)
def env(monkeypatch):
    STATE["users"].clear()
    STATE["calls"].clear()
    with sqlite3.connect(os.environ["MZBOT_DB_PATH"]) as c:
        pass
    config.update(admin_ids=[OWNER], marzban_base_url="http://panel", marzban_username="a", marzban_password="b")
    db.init()
    with db._lock, db._session() as c:
        for t in ("user_owners", "bot_admins", "subscriptions"):
            c.execute(f"DELETE FROM {t}")
    rbac.invalidate()

    async def fake_headers(self):
        return {}

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(MarzbanClient, "_headers", fake_headers)
    monkeypatch.setattr(MarzbanClient, "_http", lambda self: client)
    yield
    rbac.invalidate()


def mz():
    return MarzbanClient("http://panel", "a", "b")


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def as_(tg):
    return rbac.acting_as(rbac.resolve(tg))


def mk_sub(tg=SUB, perms=(), **kw):
    rbac.add_admin(tg, f"sub{tg}")
    rbac.update_admin(tg, perms=perms, **kw)
    rbac.invalidate()


def test_migration_keeps_old_data_and_is_idempotent():
    p = f"{tempfile.mkdtemp()}/old.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE subscriptions (username TEXT PRIMARY KEY, drive_file_id TEXT NOT NULL, content_hash TEXT, media_link TEXT,"
              " last_seen_expire INTEGER, last_seen_status TEXT, updated_at TEXT)")
    c.execute("INSERT INTO subscriptions (username, drive_file_id) VALUES ('old_user','F1')")
    c.commit()
    rbac.init(c); rbac.init(c)                       # tekrar çalıştırılabilir
    assert c.execute("SELECT username FROM subscriptions").fetchall() == [("old_user",)]
    assert c.execute("SELECT COUNT(*) FROM sqlite_master WHERE name IN ('bot_admins','user_owners','audit_log')").fetchone()[0] == 3


def test_roles_and_defaults_closed():
    assert rbac.resolve(OWNER).is_owner
    assert rbac.resolve(999) is None
    mk_sub()
    a = rbac.resolve(SUB)
    assert a.role == "sub" and not a.perms                    # yeni hesap: hiçbir yetki yok
    rbac.update_admin(SUB, active=False); rbac.invalidate()
    assert rbac.resolve(SUB) is None                           # devre dışı -> bot kullanılamaz
    with pytest.raises(ValueError):
        rbac.add_admin(OWNER, "x")                             # ana yönetici alt yönetici yapılamaz


def test_callback_gate_matrix():
    mk_sub(perms=("user_view", "user_add"))
    a = rbac.resolve(SUB)
    rbac.claim("mine", SUB)
    ok = lambda d, st=None: rbac.check_callback(a, d, st or {})[0]
    assert ok("menu:search") and ok("list:0") and ok("udetail:0:mine") and ok("menu:back")
    assert not ok("udetail:0:other")                           # başkasının kullanıcısı
    assert not ok("udel:0:mine")                               # yetki kapalı
    assert not ok("uren:0:mine") and not ok("ugb:0:mine") and not ok("udays:0:mine")
    assert not ok("menu:settings") and not ok("menu:health") and not ok("settings:gdrive")
    assert not ok("cl:home") and not ok("x:panel") and not ok("x:ov:0") and not ok("rb:home") and not ok("rb:add")
    assert not ok("menu:sync") and not ok("watch:toggle") and not ok("unknown:thing")
    assert ok("menu:adduser") and ok("gbpick:5", {"adduser": {}}) and not ok("gbpick:5", {"gb_target": {}})
    assert ok("rb:me") and not ok("rb:export")
    rbac.update_admin(SUB, perms=rbac.PERMS); rbac.invalidate(); a = rbac.resolve(SUB)
    assert ok("udel:0:mine") and not ok("udel:0:other") and ok("x:d:mine") and not ok("x:d:other")
    assert not ok("x:g:1:del") and not ok("x:g:new") and not ok("x:ga:1:t") and ok("x:g:1:add")
    assert not ok("cl:add:*") and not ok("cl:list:*:0") and ok("cl:u:mine") and not ok("cl:u:other")


def test_text_gate():
    mk_sub(perms=("user_add",))
    a = rbac.resolve(SUB)
    assert rbac.check_text(a, {}) == (False, "idle")
    assert rbac.check_text(a, {"awaiting_new_username": True})[0]
    assert rbac.check_text(a, {"awaiting_search": True}) == (False, "user_view")
    assert rbac.check_text(a, {"awaiting_mz_setup": True}) == (False, "owner")
    assert rbac.check_text(a, {"awaiting_gapi": True}) == (False, "owner")
    rbac.claim("mine", SUB)
    rbac.update_admin(SUB, perms=("user_edit",)); rbac.invalidate(); a = rbac.resolve(SUB)
    assert rbac.check_text(a, {"awaiting_rename": {"old": "mine", "page": 0}})[0]
    assert rbac.check_text(a, {"awaiting_rename": {"old": "other", "page": 0}}) == (False, "not_owner")


def test_api_layer_isolation_and_create_flow():
    mk_sub(perms=("user_view", "user_add", "user_edit", "user_delete"))
    STATE["users"]["boss_user"] = {"username": "boss_user", "status": "active"}
    # 1) rezervasyon olmadan oluşturma engellenir (işleyici unutulsa bile)
    with as_(SUB), pytest.raises(rbac.Forbidden):
        run(mz().create_user("ghost"))
    assert "ghost" not in STATE["users"]
    # 2) claim + create
    with as_(SUB):
        assert rbac.claim("sub_u1", SUB)
        run(mz().create_user("sub_u1"))
    assert "sub_u1" in STATE["users"] and rbac.owner_of("sub_u1") == SUB
    # 3) ana yöneticinin kullanıcısına dokunamaz (okuma/yazma/silme/yeniden adlandırma/cihaz)
    with as_(SUB):
        for fn in (lambda: mz().get_user("boss_user"), lambda: mz().modify_user("boss_user", status="disabled"),
                   lambda: mz().remove_user("boss_user"), lambda: mz().rename_user("boss_user", "x"),
                   lambda: mz().list_devices("boss_user"), lambda: mz().get_access("boss_user")):
            with pytest.raises(rbac.Forbidden):
                run(fn())
    assert STATE["users"]["boss_user"]["status"] == "active"
    # 4) liste yalnızca kendi kullanıcıları
    with as_(SUB):
        names = [u["username"] for u in run(mz().list_users())]
    assert names == ["sub_u1"]
    # 5) kendi kullanıcısı üzerinde izinli işlemler + sahiplik takibi
    with as_(SUB):
        run(mz().modify_user("sub_u1", status="disabled"))
        run(mz().rename_user("sub_u1", "sub_u1b"))
    assert rbac.owner_of("sub_u1b") == SUB and rbac.owner_of("sub_u1") is None
    with as_(SUB):
        run(mz().remove_user("sub_u1b"))
    assert rbac.owner_of("sub_u1b") is None                    # silinince sahiplik/kota serbest
    # 6) yetki kapalı alanlar (varsayılan kapalı): trafik / süre / grup / cihaz
    with as_(SUB):
        rbac.claim("sub_u2", SUB); run(mz().create_user("sub_u2"))
        for fields in ({"data_limit": 1}, {"expire": 1}, {"group_id": 1}, {"device_limit": 2}):
            with pytest.raises(rbac.Forbidden):
                run(mz().modify_user("sub_u2", **fields))
        with pytest.raises(rbac.Forbidden):
            run(mz().list_groups())
        with pytest.raises(rbac.Forbidden):
            run(mz()._request("GET", "/api/system"))           # listede olmayan her uç: yalnızca ana yönetici
        with pytest.raises(rbac.Forbidden):
            run(mz()._request("PUT", "/api/google-api/settings", json_body={}))
    # 7) sistem bağlamı ve ana yönetici kısıtlanmaz
    with rbac.system():
        assert run(mz().get_user("boss_user"))["username"] == "boss_user"
    with as_(OWNER):
        assert len(run(mz().list_users())) == 2


def test_caps_quota_and_db_triggers():
    mk_sub(perms=("user_add", "user_traffic", "user_expire"), max_users=2, max_gb=10, max_days=30)
    with as_(SUB):
        for n in ("q1", "q2"):
            assert rbac.claim(n, SUB); run(mz().create_user(n, data_limit=5 * 1024 ** 3, expire=int(time.time()) + 86400))
        with pytest.raises(rbac.Forbidden, match="quota"):
            rbac.claim("q3", SUB)                              # kota: veritabanı tetikleyicisi
        with pytest.raises(rbac.Forbidden):
            run(mz().modify_user("q1", data_limit=0))          # sınırsız trafik, GB sınırını aşar
        with pytest.raises(rbac.Forbidden):
            run(mz().modify_user("q1", data_limit=11 * 1024 ** 3))
        run(mz().modify_user("q1", data_limit=10 * 1024 ** 3))
        with pytest.raises(rbac.Forbidden):
            run(mz().modify_user("q1", expire=0))
        with pytest.raises(rbac.Forbidden):
            run(mz().modify_user("q1", expire=int(time.time()) + 90 * 86400))
        run(mz().modify_user("q1", expire=int(time.time()) + 29 * 86400))
    # veritabanı: ad başkasında, pasif yönetici, yetim kullanıcı, yeniden atama
    mk_sub(SUB2)
    assert not rbac.claim("q1", SUB2)
    with pytest.raises(sqlite3.DatabaseError):
        with db._lock, db._session() as c:
            c.execute("INSERT INTO user_owners (username, owner_tg) VALUES ('x', 99999)")   # olmayan yönetici
    with pytest.raises(sqlite3.DatabaseError):
        with db._lock, db._session() as c:
            c.execute("UPDATE user_owners SET owner_tg=? WHERE username='q1'", (SUB2,))
    with pytest.raises(sqlite3.DatabaseError):
        with db._lock, db._session() as c:
            c.execute("DELETE FROM bot_admins WHERE tg_id=?", (SUB,))                   # kullanıcısı olan yönetici silinemez
    rbac.update_admin(SUB2, active=False)
    with pytest.raises(rbac.Forbidden):
        rbac.claim("z", SUB2)                                                           # pasif yönetici sahiplenemez


def test_audit_log_append_only_and_recorded():
    mk_sub(perms=("user_add",))
    with as_(SUB):
        rbac.claim("a1", SUB); run(mz().create_user("a1"))
        with pytest.raises(rbac.Forbidden):
            run(mz().remove_user("a1"))
    rows, total = rbac.audit_list()
    acts = [r["action"] for r in rows]
    assert "user.create" in acts and "denied:api" in acts
    assert any(r["result"] == "denied" and r["actor_tg"] == SUB for r in rows)
    with pytest.raises(sqlite3.DatabaseError):
        with db._lock, db._session() as c:
            c.execute("UPDATE audit_log SET action='x'")
    with pytest.raises(sqlite3.DatabaseError):
        with db._lock, db._session() as c:
            c.execute("DELETE FROM audit_log")
    only, _ = rbac.audit_list(actor_tg=SUB, only_denied=True)
    assert only and all(r["result"] == "denied" for r in only)


def test_service_layer_blocks_bulk_for_sub():
    mk_sub(perms=rbac.PERMS)
    rbac.claim("mine", SUB)
    cfg = config.load()
    with as_(SUB):
        for coro in (lambda: sync.run_sync(cfg), lambda: sync.repair_drive(cfg), lambda: sync.apply_custom(cfg, ["*"]),
                     lambda: sync.sync_users(cfg, ["mine", "not_mine"]), lambda: sync.sync_single(cfg, "not_mine")):
            with pytest.raises(rbac.Forbidden):
                run(coro())


def test_groups_assign_and_counts_hidden():
    mk_sub(perms=("groups",))
    rbac.claim("mine", SUB)
    with as_(SUB):
        g = run(mz().list_groups())
        assert all(not x.get("members") for x in g)            # diğer yöneticilerin üye sayıları gizli
        run(mz().assign_group(["mine"], 1))
        with pytest.raises(rbac.Forbidden):
            run(mz().assign_group(["mine", "boss_user"], 1))
        with pytest.raises(rbac.Forbidden):
            run(mz().create_group("evil"))
        with pytest.raises(rbac.Forbidden):
            run(mz().delete_group(1))


def test_remove_admin_returns_users_to_owner():
    mk_sub()
    rbac.claim("r1", SUB); rbac.claim("r2", SUB)
    assert rbac.remove_admin(SUB) == 2
    assert rbac.owner_of("r1") is None and rbac.get_admin(SUB) is None
    with as_(SUB if False else OWNER):
        assert rbac.rows_for(rbac.current()) == []


def test_rows_scoped_and_search_filtered():
    mk_sub(perms=("user_view",)); mk_sub(SUB2, perms=("user_view",))
    for n, o in (("aa", SUB), ("ab", SUB2), ("boss", None)):
        db.upsert(n, f"F{n}", "h", "link", 0, "active", "fp")
        if o:
            rbac.claim(n, o)
    with as_(SUB):
        assert [r["username"] for r in rbac.rows_for(rbac.current())] == ["aa"]
        assert [r["username"] for r in db.search("a")] == ["aa"]
    with as_(SUB2):
        assert [r["username"] for r in rbac.rows_for(rbac.current())] == ["ab"]
    with as_(OWNER):
        assert len(rbac.rows_for(rbac.current())) == 3


def test_admin_only_wrapper_end_to_end():
    """Telegram kapısı: sahte Update ile — yetkisiz callback işleyiciye ULAŞMAZ ve denetime yazılır."""
    import bot
    mk_sub(perms=("user_view",))
    called = []

    async def handler_fn(update, context):
        called.append(rbac.current().tg_id)

    class Q:
        def __init__(self, data): self.data, self.answers = data, []
        async def answer(self, text=None, show_alert=False): self.answers.append(text)

    class U:
        def __init__(self, uid, data):
            self.effective_user = type("X", (), {"id": uid})()
            self.callback_query = Q(data); self.message = None

    class C:
        user_data = {}
        application = type("A", (), {})()

    wrapped = bot.admin_only(handler_fn)
    u = U(SUB, "menu:settings"); run(wrapped(u, C()))
    assert called == [] and u.callback_query.answers and u.callback_query.answers[-1]
    u = U(SUB, "list:0"); run(wrapped(u, C()))
    assert called == [SUB]
    u = U(OWNER, "menu:settings"); run(wrapped(u, C()))
    assert called == [SUB, OWNER]
    u = U(444, "list:0"); run(wrapped(u, C()))                 # tanınmayan kişi
    assert called == [SUB, OWNER]
    rows, _ = rbac.audit_list(only_denied=True)
    assert any(r["action"].startswith("denied:menu") for r in rows)


def test_detail_keyboard_hides_forbidden_buttons():
    import bot
    mk_sub(perms=("user_view", "user_traffic"))
    rbac.claim("mine", SUB)
    with as_(SUB):
        kb = bot.build_user_detail_kb("mine", 0)
        datas = [b.callback_data for r in kb.inline_keyboard for b in r]
        assert any(d.startswith("ugb:") for d in datas)
        assert not any(d.startswith(("udel:", "uren:", "udays:", "x:d:", "cl:u:")) for d in datas)
        txt = bot.build_user_detail({"username": "mine", "media_link": "https://secret", "last_seen_status": "active"})
        assert "https://secret" not in txt                     # drive yetkisi yok -> link gizli
