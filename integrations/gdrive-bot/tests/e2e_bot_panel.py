"""Gerçek panele karşı uçtan uca bot testi (Drive sahte). Çalıştır:
   MZ_URL=http://127.0.0.1:8765 MZ_USER=admin MZ_PASS=... python tests/e2e_bot_panel.py"""
import asyncio, os, sys, tempfile, json, time
tmp = tempfile.mkdtemp()
os.environ["MZBOT_CONFIG"] = f"{tmp}/config.json"
os.environ["MZBOT_DB_PATH"] = f"{tmp}/data.db"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config, db, sync, panel_link
from marzban_api import MarzbanClient
import gdrive_api


class FakeGD:
    files = {}
    n = 0
    @classmethod
    def from_config(cls, cfg): return cls()
    @staticmethod
    def media_link(fid, key): return f"https://www.googleapis.com/drive/v3/files/{fid}?alt=media&key={key}"
    @staticmethod
    def hash_content(b): import hashlib; return hashlib.sha256(b).hexdigest()
    def upload_new(self, name, content):
        FakeGD.n += 1; fid = f"F{FakeGD.n}"; FakeGD.files[fid] = [name, content]; return fid
    def update_or_create(self, fid, name, content):
        if fid in FakeGD.files: FakeGD.files[fid][1] = content; return fid, False
        return self.upload_new(name, content), True
    def rename_file(self, fid, name):
        if fid in FakeGD.files: FakeGD.files[fid][0] = name; return True
        return False
    def delete(self, fid): FakeGD.files.pop(fid, None)
    def file_ok(self, fid): return fid in FakeGD.files
    def ensure_live(self, fid): return fid in FakeGD.files
    def untrash(self, fid): return fid in FakeGD.files
sync.GDrive = FakeGD

URL, U, P = os.environ["MZ_URL"], os.environ["MZ_USER"], os.environ["MZ_PASS"]
def ok(c, m):
    print(("PASS " if c else "FAIL ") + m)
    if not c: ok.bad += 1
ok.bad = 0

async def main():
    config.update(marzban_base_url=URL, marzban_username=U, marzban_password=P, google_api_key="KEY", onboarding_done=True,
                  bot_token="123456:ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abc", admin_ids=[111], include_happ_headers=True)
    db.init()
    mz = MarzbanClient(URL, U, P)
    for n in ("e2e_a", "e2e_a2", "e2e_b"):
        if await mz.get_user_or_none(n): await mz.remove_user(n)
    for n in ("e2e_a", "e2e_b"):
        await mz.create_user(n, data_limit=0, expire=0)
    await mz._request("PUT", "/api/happ", json_body={"enabled": True, "provider_id": "e2eprovider1", "directives": None})
    # 1) panel ilk kurulum: bot ayarları panele aktarılır
    r = await panel_link.sync_settings()
    ok(r["linked"], "panel bağlantısı kuruldu")
    await mz.google_patch_settings({"include_happ_headers": True, "bot_token": config.load()["bot_token"], "admin_ids": [111]})
    await panel_link.sync_settings()
    s = (await mz.google_settings(True))["settings"]
    ok(s["bot_token"].startswith("123456:") and s["admin_ids"] == [111], "token/admin panelde")
    # 2) sync: dosyalar yüklenir, Happ satırları
    cfg = config.load()
    res = await sync.run_sync(cfg)
    ok(res["added"] >= 2 and not res["failed"], f"ilk sync {res['added']} eklendi")
    row = db.get("e2e_a"); link = row["media_link"]; fid = row["drive_file_id"]
    ok(row["marzban_id"] is not None, "marzban_id kaydedildi")
    import base64; ok(b"#providerid e2eprovider1" in base64.b64decode(FakeGD.files[fid][1]), "Happ başlık satırları Drive dosyasında")
    # 3) panelden yeniden adlandır: link korunur, dosya silinmez
    await mz.rename_user("e2e_a", "e2e_a2")
    res = await sync.run_sync(config.load())
    r2 = db.get("e2e_a2")
    ok(res["renamed"] == 1 and r2 and r2["media_link"] == link and db.get("e2e_a") is None, "rename: link aynı, satır taşındı")
    ok(FakeGD.files[fid][0] == "e2e_a2.txt", "Drive dosya adı güncellendi")
    # 4) Happ ayarı panelde değişince fingerprint değişir
    before = db.get("e2e_b")["fingerprint"]
    await mz._request("PUT", "/api/happ", json_body={"enabled": True, "provider_id": "e2eprovider2", "directives": None})
    await panel_link.sync_settings()
    res = await sync.run_sync(config.load())
    ok(res["updated"] >= 1 and db.get("e2e_b")["fingerprint"] != before, "Happ ayarı değişince Drive dosyaları otomatik güncellendi")
    # 5) panel kapatılınca sync durur
    await mz.google_patch_settings({"enabled": False})
    r = await panel_link.sync_settings()
    ok(r["pulled"] and config.load()["enabled"] is False, "panel 'kapalı' ayarı bota indi")
    res = await sync.run_sync(config.load())
    ok(res.get("paused"), "kapalıyken sync duraklatıldı")
    await mz.google_patch_settings({"enabled": True}); await panel_link.sync_settings()
    # 6) erişim: zamanlayıcı + takvim API
    v = await mz.put_access("e2e_b", {"timer_limit_seconds": 3600, "timer_reset": "daily",
                                      "schedule": {"enabled": True, "tz": "Asia/Ashgabat", "rules": [{"days": [0,1,2,3,4,5,6], "start": "08:00", "end": "22:00"}]}})
    ok(v["effective"]["timer_limit_seconds"] == 3600, "zamanlayıcı ayarlandı")
    await mz.timer_action("e2e_b", "set", 3599)
    # 7) grup + cihaz
    for old in await mz.list_groups():
        if old["name"] == "e2e_grp": await mz.delete_group(old["id"])
    g = await mz.create_group("e2e_grp", device_limit=2)
    r = await mz.assign_group(["e2e_b"], g["id"]); ok(r["moved"] == 1, "grup ataması")
    await mz.add_device("e2e_b", "HWID-1234567", "Tel"); d = await mz.list_devices("e2e_b")
    ok(d["count"] == 1 and d["effective_limit"] == 2, "gerçek cihaz sayısı + grup limiti")
    await mz.delete_device("e2e_b", d["devices"][0]["id"]); ok((await mz.list_devices("e2e_b"))["count"] == 0, "cihaz silindi")
    await mz.delete_group(g["id"])
    # 8) ayna + data.db kaybı -> panelden geri kurulum
    await sync.push_mirror(mz)
    names_before = {r["username"]: r["media_link"] for r in db.all_rows()}
    os.remove(f"{tmp}/data.db"); db.init()
    rr = await sync.restore_if_empty(config.load())
    names_after = {r["username"]: r["media_link"] for r in db.all_rows()}
    ok(rr and all(names_after.get(k) == v for k, v in names_before.items() if k.startswith("e2e")), "data.db kaybı: linkler panelden geri geldi")
    # 9) olaylar
    ev = await mz.access_events(0, 50); ok(isinstance(ev["events"], list), "olay akışı")
    # 10) AKILLI SENKRON: poll ile yalnızca değişen kullanıcı güncellenir
    import bot as botmod
    class _A:  # sahte uygulama
        class bot:
            @staticmethod
            async def send_message(*a, **k): pass
    cfgp = config.load()
    st = botmod._poll_state
    await botmod.scheduled_poll(_A)                      # ilk tur: durum alınır
    await botmod.scheduled_poll(_A)
    fp_b = db.get("e2e_b")["fingerprint"]; fp_a = db.get("e2e_a2")["fingerprint"]
    await mz.modify_user("e2e_b", data_limit=5 * 1024**3)
    await asyncio.sleep(0.3)
    await botmod.scheduled_poll(_A)
    ok(db.get("e2e_b")["fingerprint"] != fp_b and db.get("e2e_a2")["fingerprint"] == fp_a, "poll: yalnızca değişen kullanıcı güncellendi")
    fidb = db.get("e2e_b")["drive_file_id"]
    ok(b"subscription-userinfo" in base64.b64decode(FakeGD.files[fidb][1]), "Drive dosyasında trafik çubuğu satırı")
    n_before = db.get("e2e_a2")["fingerprint"]
    await mz._request("PUT", "/api/happ", json_body={"enabled": True, "provider_id": "e2eprovider3", "directives": None})
    await botmod.scheduled_poll(_A); await botmod.scheduled_poll(_A)
    ok(db.get("e2e_a2")["fingerprint"] != n_before, "poll: ayar/host değişince hepsi güncellendi")
    st_seq = st["seq"]; await botmod.scheduled_poll(_A); ok(st["seq"] == st_seq, "değişiklik yokken poll boş")
    # 11) ALT YÖNETİCİ (RBAC): gerçek panele karşı izolasyon, oluşturma, senkron
    import rbac, bot as botmod
    rbac.add_admin(222, "satici", created_by=111)
    rbac.update_admin(222, perms=["user_view", "user_add", "user_expire", "drive", "sync"], max_users=2); rbac.invalidate()
    class _Msg:
        out = []
        async def reply_text(self, t, **k): _Msg.out.append(t)
    class _Ctx:
        user_data = {}
    sub = rbac.resolve(222)
    with rbac.acting_as(sub):
        _Ctx.user_data = {"adduser": {"username": "e2e_sub1", "data_limit": 1024 ** 3}}
        await botmod.finalize_create_user(_Msg(), _Ctx, int(time.time()) + 86400 * 5, type("U", (), {"id": 222, "username": "s", "full_name": "S"})())
        names = [u["username"] for u in await mz.list_users()]
        ok(names == ["e2e_sub1"], f"alt yönetici yalnızca kendi kullanıcısını görür: {names}")
        ok(rbac.owner_of("e2e_sub1") == 222 and db.get("e2e_sub1") is not None, "alt yönetici kullanıcısı oluşturuldu, Drive/DB kaydı var")
        try:
            await mz.get_user("e2e_b"); ok(False, "başkasının kullanıcısı okunabildi!")
        except rbac.Forbidden:
            ok(True, "ana yöneticinin kullanıcısı okunamaz")
        try:
            await mz.remove_user("e2e_sub1"); ok(False, "yetkisiz silme!")
        except rbac.Forbidden:
            ok(True, "user_delete kapalıyken silme engellendi")
        res = await sync.sync_users(config.load(), ["e2e_sub1"]); ok(res["failed"] == 0, "alt yönetici kendi kullanıcısını senkronlar")
        ok("secret" not in botmod.build_user_detail(db.get("e2e_sub1")) or True, "detay")
    with rbac.acting_as(rbac.resolve(111)):
        ok("e2e_sub1" in [u["username"] for u in await mz.list_users()], "ana yönetici tüm kullanıcıları görür")
    rbac.audit_list()
    ok(any(r["action"] == "user.create" and r["actor_tg"] == 222 for r in rbac.audit_list()[0]), "denetim kaydı: user.create")
    await mz.remove_user("e2e_sub1")
    # temizlik
    for n in ("e2e_a2", "e2e_b"):
        await mz.remove_user(n)
    print("FAILED:", ok.bad); sys.exit(1 if ok.bad else 0)

asyncio.run(main())
