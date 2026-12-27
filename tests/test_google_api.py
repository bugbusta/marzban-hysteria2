"""Google API section + access policy: settings patch semantics, schedule / timer logic, the engine, API permissions."""
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_device_limit import mk  # noqa: E402

from app.google_api import access  # noqa: E402

TOKEN = "123456789:AAFcfzr-tDHUSMLXuOTP5MQL81bPa4pZ4w0"


# ------------------------------------------------------------------ pure logic
def sched(rules, tz="UTC", enabled=True):
    return access.validate_schedule({"enabled": enabled, "tz": tz, "rules": rules})


def at(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi)          # naive = UTC


def test_schedule_daytime_window():
    s = sched([{"days": [0, 1, 2, 3, 4, 5, 6], "start": "08:00", "end": "22:00"}])
    assert access.schedule_allows(s, at(2026, 12, 1, 8, 0))
    assert access.schedule_allows(s, at(2026, 12, 1, 21, 59))
    assert not access.schedule_allows(s, at(2026, 12, 1, 22, 0))
    assert not access.schedule_allows(s, at(2026, 12, 1, 7, 59))


def test_schedule_time_zone_applies():
    s = sched([{"days": [0, 1, 2, 3, 4, 5, 6], "start": "08:00", "end": "22:00"}], tz="Asia/Ashgabat")   # UTC+5
    assert access.schedule_allows(s, at(2026, 12, 1, 3, 0))        # 08:00 local
    assert not access.schedule_allows(s, at(2026, 12, 1, 2, 59))
    assert not access.schedule_allows(s, at(2026, 12, 1, 17, 0))   # 22:00 local
    s2 = sched([{"days": [0], "start": "00:00", "end": "24:00"}], tz="UTC+5")
    assert access.schedule_allows(s2, at(2026, 11, 29, 20, 0))     # Monday 01:00 local (Sun 20:00 UTC)
    assert not access.schedule_allows(s2, at(2026, 11, 30, 20, 0))  # Tuesday 01:00 local


def test_schedule_days_and_overnight():
    mon_fri = sched([{"days": [0, 1, 2, 3, 4], "start": "09:00", "end": "18:00"}])
    assert access.schedule_allows(mon_fri, at(2026, 12, 1, 10))        # Tuesday
    assert not access.schedule_allows(mon_fri, at(2026, 12, 5, 10))    # Saturday
    night = sched([{"days": [4], "start": "22:00", "end": "06:00"}])   # Friday night
    assert access.schedule_allows(night, at(2026, 12, 4, 23))          # Fri 23:00
    assert access.schedule_allows(night, at(2026, 12, 5, 5, 59))       # Sat 05:59 (belongs to Friday's window)
    assert not access.schedule_allows(night, at(2026, 12, 5, 6, 0))
    assert not access.schedule_allows(night, at(2026, 12, 4, 21, 0))
    assert not access.schedule_allows(night, at(2026, 12, 6, 3, 0))    # Sun 03:00: Saturday has no rule


def test_schedule_validation():
    with pytest.raises(ValueError):
        sched([])                                                     # enabled but empty
    with pytest.raises(ValueError):
        sched([{"days": [7], "start": "08:00", "end": "09:00"}])
    with pytest.raises(ValueError):
        sched([{"days": [1], "start": "8am", "end": "09:00"}])
    with pytest.raises(ValueError):
        sched([{"days": [1], "start": "08:00", "end": "09:00"}], tz="Mars/Base")
    assert sched([], enabled=False)["enabled"] is False
    assert access.schedule_allows(None, at(2026, 12, 1, 3))
    assert access.schedule_allows(sched([], enabled=False), at(2026, 12, 1, 3))


def test_next_change():
    s = sched([{"days": [0, 1, 2, 3, 4, 5, 6], "start": "08:00", "end": "22:00"}])
    nxt = access.next_schedule_change(s, at(2026, 12, 1, 9, 30))
    assert nxt.replace(tzinfo=None) == at(2026, 12, 1, 22, 0)
    nxt = access.next_schedule_change(s, at(2026, 12, 1, 23, 0))
    assert nxt.replace(tzinfo=None) == at(2026, 12, 2, 8, 0)


def test_credit_counts_only_activity():
    t0 = at(2026, 12, 1, 10, 0)
    gap, rec = 30, 10
    assert access.credit_seconds(t0 + timedelta(seconds=10), t0, gap, rec) == 10        # continuous use
    assert access.credit_seconds(t0 + timedelta(seconds=20), t0, gap, rec) == 20
    assert access.credit_seconds(t0 + timedelta(minutes=30), t0, gap, rec) == 10        # long pause: not used time
    assert access.credit_seconds(t0, t0, gap, rec) == 0                                  # same stamp is never credited twice
    assert access.credit_seconds(None, t0, gap, rec) == 0
    assert access.credit_seconds(t0, None, gap, rec) == 0


def test_period_ids():
    tz = access.resolve_tz("UTC+5")
    assert access.period_id("none", at(2026, 12, 1, 10), tz) == "all"
    assert access.period_id("daily", at(2026, 12, 1, 18, 59), tz) == "d20261201"
    assert access.period_id("daily", at(2026, 12, 1, 19, 0), tz) == "d20261202"       # local midnight
    assert access.period_id("monthly", at(2026, 12, 31, 20), tz) == "m202701"


def test_effective_policy_precedence():
    from app.db.models import GroupAccessPolicy, UserAccessPolicy
    g = GroupAccessPolicy(group_id=1, timer_limit_seconds=3600, timer_reset="daily", schedule=None)
    assert access.effective_policy(None, g).timer_limit == 3600
    u = UserAccessPolicy(user_id=1, timer_limit_seconds=0)
    e = access.effective_policy(u, g)
    assert e.timer_limit == 0 and e.timer_source == "user"                              # 0 overrides the group: unlimited
    u2 = UserAccessPolicy(user_id=1, timer_limit_seconds=600)
    e2 = access.effective_policy(u2, g)
    assert e2.timer_limit == 600 and e2.timer_reset == "daily"                          # reset period still inherited
    u3 = UserAccessPolicy(user_id=1, schedule={"enabled": False, "tz": "", "rules": []})
    g3 = GroupAccessPolicy(group_id=1, schedule=sched([{"days": [0], "start": "01:00", "end": "02:00"}]))
    assert access.effective_policy(u3, g3).schedule["enabled"] is False


def test_settings_validation():
    from app.google_api.settings import GoogleApiSettings
    with pytest.raises(ValueError):
        GoogleApiSettings(bot_token="not-a-token")
    with pytest.raises(ValueError):
        GoogleApiSettings(admin_ids=["abc"])
    with pytest.raises(ValueError):
        GoogleApiSettings(access_timezone="Mars/Base")
    s = GoogleApiSettings(admin_ids="1, 2;3 3", bot_token=TOKEN)
    assert s.admin_ids == [1, 2, 3]


# ------------------------------------------------------------------ API
def test_settings_api_patch_mask_and_permissions(client, auth):
    assert client.get("/api/google-api/settings").status_code == 401
    r = client.get("/api/google-api/settings", headers=auth)
    assert r.status_code == 200 and "settings" in r.json()
    r = client.put("/api/google-api/settings", headers=auth,
                   json={"bot_token": TOKEN, "admin_ids": [1000000001, 1000000002], "google_api_key": "AIzaSyTESTKEY",
                         "update_interval_minutes": 15})
    assert r.status_code == 200, r.text
    st = r.json()["settings"]
    assert st["bot_token"] == "********" and st["google_api_key"] == "********" and st["admin_ids"] == [1000000001, 1000000002]
    rev = r.json()["revision"]
    full = client.get("/api/google-api/settings?reveal=true", headers=auth).json()["settings"]
    assert full["bot_token"] == TOKEN and full["google_api_key"] == "AIzaSyTESTKEY"
    # patch: untouched keys survive, masked secret placeholder keeps the stored secret
    r = client.put("/api/google-api/settings", headers=auth, json={"enabled": False, "bot_token": "********"})
    assert r.json()["revision"] == rev + 1
    full = client.get("/api/google-api/settings?reveal=true", headers=auth).json()["settings"]
    assert full["enabled"] is False and full["bot_token"] == TOKEN and full["update_interval_minutes"] == 15
    # a no-op write does not bump the revision
    assert client.put("/api/google-api/settings", headers=auth, json={"enabled": False}).json()["revision"] == rev + 1
    # invalid input is refused and changes nothing
    assert client.put("/api/google-api/settings", headers=auth, json={"bot_token": "bad"}).status_code == 422
    assert client.put("/api/google-api/settings", headers=auth, json={"admin_ids": [0]}).status_code == 422
    assert client.get("/api/google-api/revision", headers=auth).json()["revision"] == rev + 1
    client.put("/api/google-api/settings", headers=auth, json={"enabled": True})


def test_status_and_heartbeat(client, auth):
    assert client.post("/api/google-api/heartbeat", headers=auth, json={"version": "2.0", "total_users": 7}).status_code == 200
    s = client.get("/api/google-api/status", headers=auth).json()
    assert s["capabilities"]["access_policy"] == 1 and s["heartbeat"]["total_users"] == 7 and s["bot_online"] is True


def test_users_index_has_ids_and_rename_keeps_id(client, auth):
    mk(client, auth, "ga_idx")
    row = next(u for u in client.get("/api/google-api/users-index", headers=auth).json()["users"] if u["username"] == "ga_idx")
    assert isinstance(row["id"], int)
    r = client.put("/api/user/ga_idx/rename", headers=auth, json={"username": "ga_idx2"})
    assert r.status_code == 200, r.text
    row2 = next(u for u in client.get("/api/google-api/users-index", headers=auth).json()["users"] if u["username"] == "ga_idx2")
    assert row2["id"] == row["id"]
    client.delete("/api/user/ga_idx2", headers=auth)


def test_mirror_roundtrip_and_empty_replace_is_refused(client, auth):
    items = [{"key": "1", "user_id": 1, "data": {"drive_file_id": "AAA"}}, {"key": "2", "user_id": 2, "data": {"drive_file_id": "BBB"}}]
    r = client.put("/api/google-api/mirror/drive_link", headers=auth, json={"items": items, "replace": True})
    assert r.json()["added"] == 2
    r = client.put("/api/google-api/mirror/drive_link", headers=auth, json={"items": [items[0]], "replace": True})
    assert r.json()["removed"] == 1
    r = client.put("/api/google-api/mirror/drive_link", headers=auth, json={"items": [], "replace": True})
    assert r.json()["removed"] == 0                                           # never wipes the mirror
    assert client.get("/api/google-api/mirror/drive_link", headers=auth).json()["total"] == 1
    assert client.get("/api/google-api/mirror/nope", headers=auth).status_code == 404
    client.delete("/api/google-api/mirror/drive_link/1", headers=auth)


def _uid(username):
    from app.db import GetDB
    from app.db.models import User
    with GetDB() as db:
        return db.query(User.id).filter(User.username == username).scalar()


def _status(username):
    from app.db import GetDB
    from app.db.models import User
    with GetDB() as db:
        return db.query(User.status).filter(User.username == username).scalar().value


def _set_online(username, when):
    from app.db import GetDB
    from app.db.models import User
    with GetDB() as db:
        db.query(User).filter(User.username == username).update({"online_at": when})
        db.commit()


def test_timer_counts_only_while_active_then_stops_user(client, auth):
    mk(client, auth, "ga_timer")
    r = client.put("/api/user/ga_timer/access", headers=auth, json={"timer_limit_seconds": 120})
    assert r.status_code == 200 and r.json()["effective"]["timer_limit_seconds"] == 120
    uid = _uid("ga_timer")
    now = datetime.utcnow()
    base = now - timedelta(minutes=10)
    _set_online("ga_timer", base)
    access.run(ids=[uid], now=now)                                   # first sight: no credit for old activity
    used = lambda: client.get("/api/user/ga_timer/access", headers=auth).json()["state"]["timer_used_seconds"]
    assert used() == 0
    t = base
    for _ in range(6):                                              # 6 x 10 s of real use = 60 s
        t += timedelta(seconds=10)
        _set_online("ga_timer", t)
        access.run(ids=[uid], now=now)
    assert used() == 60
    access.run(ids=[uid], now=now)                                   # no new traffic -> counter stands still
    access.run(ids=[uid], now=now)
    assert used() == 60 and _status("ga_timer") == "active"
    t += timedelta(minutes=20)                                       # long pause, then use resumes: only one interval counts
    _set_online("ga_timer", t)
    access.run(ids=[uid], now=now)
    assert 60 < used() <= 80
    for _ in range(8):
        t += timedelta(seconds=10)
        _set_online("ga_timer", t)
        access.run(ids=[uid], now=now)
    assert _status("ga_timer") == "disabled"                         # budget used up -> stopped automatically
    v = client.get("/api/user/ga_timer/access", headers=auth).json()
    assert v["state"]["auto_disabled_reason"] == "timer" and v["state"]["timer_exhausted"] is True
    # extra time restores the user at once
    r = client.post("/api/user/ga_timer/access/timer", headers=auth, json={"action": "add", "seconds": 600})
    assert r.status_code == 200 and _status("ga_timer") == "active"
    r = client.post("/api/user/ga_timer/access/timer", headers=auth, json={"action": "reset"})
    assert r.json()["state"]["timer_used_seconds"] == 0
    ev = client.get("/api/google-api/access/events", headers=auth).json()["events"]
    assert {"timer_stop", "restored"} <= {e["type"] for e in ev}
    client.delete("/api/user/ga_timer", headers=auth)


def test_schedule_stops_and_restores_and_never_touches_manual_disable(client, auth):
    mk(client, auth, "ga_sched")
    mk(client, auth, "ga_manual")
    now = datetime.utcnow()
    hour = now.hour
    outside = {"enabled": True, "tz": "UTC", "rules": [{"days": list(range(7)), "start": f"{(hour + 2) % 24:02d}:00",
                                                         "end": f"{(hour + 3) % 24:02d}:00"}]}
    inside = {"enabled": True, "tz": "UTC", "rules": [{"days": list(range(7)), "start": "00:00", "end": "24:00"}]}
    assert client.put("/api/user/ga_sched/access", headers=auth, json={"schedule": outside}).status_code == 200
    assert _status("ga_sched") == "disabled"                         # outside the allowed hours -> stopped at once
    client.put("/api/user/ga_manual", headers=auth, json={"status": "disabled"})
    assert client.put("/api/user/ga_manual/access", headers=auth, json={"schedule": inside}).status_code == 200
    access.run()
    assert _status("ga_manual") == "disabled"                        # the administrator's own decision is respected
    assert client.put("/api/user/ga_sched/access", headers=auth, json={"schedule": inside}).status_code == 200
    assert _status("ga_sched") == "active"                           # allowed again -> restored
    # an administrator re-enabling by hand while outside the hours is stopped again by the engine
    client.put("/api/user/ga_sched/access", headers=auth, json={"schedule": outside})
    client.put("/api/user/ga_sched", headers=auth, json={"status": "active"})
    access.run()
    assert _status("ga_sched") == "disabled"
    # removing the policy releases the user
    client.delete("/api/user/ga_sched/access", headers=auth)
    assert _status("ga_sched") == "active"
    for u in ("ga_sched", "ga_manual"):
        client.delete(f"/api/user/{u}", headers=auth)


def test_group_policy_applies_and_user_can_override(client, auth):
    g = client.post("/api/groups", headers=auth, json={"name": "ga_grp"}).json()
    mk(client, auth, "ga_g1")
    mk(client, auth, "ga_g2")
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["ga_g1", "ga_g2"], "target_group_id": g["id"]})
    r = client.put(f"/api/groups/{g['id']}/access", headers=auth, json={"timer_limit_seconds": 3600, "timer_reset": "daily"})
    assert r.status_code == 200 and r.json()["policy"]["timer_limit_seconds"] == 3600
    assert client.get("/api/user/ga_g1/access", headers=auth).json()["effective"]["timer_source"] == "group"
    client.put("/api/user/ga_g2/access", headers=auth, json={"timer_limit_seconds": 0})
    assert client.get("/api/user/ga_g2/access", headers=auth).json()["effective"]["timer_limit_seconds"] == 0
    ov = client.get("/api/google-api/access/overview", headers=auth).json()
    assert {u["username"] for u in ov["users"]} >= {"ga_g1", "ga_g2"}
    r = client.post("/api/google-api/access/bulk", headers=auth, json={"group_id": g["id"], "clear": True})
    assert r.json()["updated"] == 2
    for u in ("ga_g1", "ga_g2"):
        client.delete(f"/api/user/{u}", headers=auth)
    client.delete(f"/api/groups/{g['id']}", headers=auth)


def test_policy_validation_errors(client, auth):
    mk(client, auth, "ga_val")
    assert client.put("/api/user/ga_val/access", headers=auth, json={"timer_limit_seconds": -5}).status_code == 422
    assert client.put("/api/user/ga_val/access", headers=auth,
                      json={"schedule": {"enabled": True, "tz": "Mars/Base", "rules": [{"days": [1], "start": "08:00", "end": "09:00"}]}}).status_code == 422
    assert client.put("/api/user/ga_val/access", headers=auth, json={"schedule": {"enabled": True, "rules": []}}).status_code == 422
    assert client.get("/api/user/nobody_here/access", headers=auth).status_code == 404
    client.delete("/api/user/ga_val", headers=auth)


def test_policy_of_deleted_user_does_not_leak_to_a_new_user(client, auth):
    mk(client, auth, "ga_old")
    client.put("/api/user/ga_old/access", headers=auth, json={"timer_limit_seconds": 60})
    client.delete("/api/user/ga_old", headers=auth)
    mk(client, auth, "ga_new")                      # SQLite may hand out the freed id again
    v = client.get("/api/user/ga_new/access", headers=auth).json()
    assert v["policy"]["timer_limit_seconds"] is None
    client.delete("/api/user/ga_new", headers=auth)


def test_happ_lines_for_drive_files(client, auth):
    mk(client, auth, "ga_happ")
    r = client.get("/api/google-api/happ-lines", headers=auth)
    assert r.status_code == 200 and all(len(v) == 1 and v[0].startswith("#subscription-userinfo") for v in r.json()["users"].values())
    client.put("/api/google-api/settings", headers=auth, json={"include_happ_headers": True})   # Happ not configured yet: usage bar only
    client.put("/api/happ", headers=auth, json={"enabled": True, "provider_id": "ABCD1234"})
    client.put("/api/groups/branding/global", headers=auth, json={"title": "Net {USERNAME}", "update_interval": "12",
                                                                   "support_url": "https://t.me/x"})
    lines = client.get("/api/google-api/happ-lines/ga_happ", headers=auth).json()["lines"]
    assert lines[0] == "#providerid ABCD1234" and lines[1].startswith("#subscription-userinfo")
    assert any(l.startswith("#profile-title: base64:") for l in lines)
    assert "#profile-update-interval: 12" in lines and "#support-url: https://t.me/x" in lines
    assert any(l.startswith("#ping-type") for l in lines)
    client.put("/api/google-api/settings", headers=auth, json={"include_happ_branding": False})
    assert not any(l.startswith("#profile-title") for l in client.get("/api/google-api/happ-lines/ga_happ", headers=auth).json()["lines"])
    # a Happ change asks the bot to refresh (only when the Drive files carry Happ lines)
    client.put("/api/google-api/settings", headers=auth, json={"include_happ_headers": True, "include_happ_branding": True})
    rev = client.get("/api/google-api/revision", headers=auth).json()["revision"]
    client.put("/api/happ", headers=auth, json={"enabled": True, "provider_id": "ABCD1234", "directives": "#ping-type: proxy-head"})
    assert client.get("/api/google-api/revision", headers=auth).json()["revision"] > rev
    assert client.get("/api/google-api/settings", headers=auth).json()["settings"]["drive_refresh_at"]
    client.put("/api/happ", headers=auth, json={"enabled": False})
    client.put("/api/groups/branding/global", headers=auth, json={})
    client.put("/api/google-api/settings", headers=auth, json={"include_happ_headers": False})
    client.delete("/api/user/ga_happ", headers=auth)


def test_first_boot_seed(tmp_path, monkeypatch):
    import json
    from app.google_api import seed, settings as gs
    f = tmp_path / "seed.json"
    f.write_text(json.dumps({"bot_language": "tr", "admin_ids": [1]}), encoding="utf-8")
    monkeypatch.setenv("GOOGLE_API_SEED_FILE", str(f))
    got = {}
    monkeypatch.setattr(gs, "load", lambda fresh=False: (gs.GoogleApiSettings(), 1, False))
    monkeypatch.setattr(gs, "save_patch", lambda patch, actor="": got.update(patch=patch, actor=actor) or (None, 2, []))
    assert seed.apply_seed() is True
    assert got["patch"]["bot_language"] == "tr" and got["actor"] == "seed"
    assert not f.exists() and (tmp_path / "seed.json.applied").exists()      # applied once only
    assert seed.apply_seed() is False
    # an already-configured section is never overwritten
    f.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(gs, "load", lambda fresh=False: (gs.GoogleApiSettings(), 3, True))
    assert seed.apply_seed() is False and f.exists()


def test_change_feed_smart_sync(client, auth):
    from app.db import GetDB
    from app.db.models import User
    from app.google_api import feed
    feed.install()
    r = client.get("/api/google-api/poll", headers=auth).json()
    assert r["reset"] is True and r["boot"] == feed.BOOT_ID                    # first call / other boot: one full pass
    boot, seq = r["boot"], r["seq"]

    def poll(since):
        return client.get("/api/google-api/poll", headers=auth, params={"boot": boot, "feed": since}).json()

    assert poll(seq)["usernames"] == [] and not poll(seq)["all"]                # idle: nothing, answered from memory
    mk(client, auth, "ga_feed")
    p = poll(seq)
    assert "ga_feed" in p["usernames"]                                           # a new user is announced
    seq = p["seq"]
    with GetDB() as db:                                                          # traffic counters change every few seconds: ignored
        u = db.query(User).filter(User.username == "ga_feed").first()
        u.used_traffic = (u.used_traffic or 0) + 12345
        db.commit()
    assert poll(seq)["usernames"] == []
    client.put("/api/user/ga_feed", headers=auth, json={"data_limit": 5 * 1024 ** 3})
    p = poll(seq)
    assert p["usernames"] == ["ga_feed"]                                         # an edit that changes the file is announced
    seq = p["seq"]
    with GetDB() as db:                                                          # a rolled-back change is never announced
        u = db.query(User).filter(User.username == "ga_feed").first()
        u.status = "disabled"
        db.flush()
        db.rollback()
    assert poll(seq)["usernames"] == []
    client.put("/api/user/ga_feed/rename", headers=auth, json={"username": "ga_feed2"})
    assert poll(seq)["usernames"] == ["ga_feed2"]
    seq = poll(seq)["seq"]
    client.delete("/api/user/ga_feed2", headers=auth)
    assert poll(seq)["deleted"] is True


def test_usage_line_in_drive_files(client, auth):
    from app.google_api import drive_lines
    line = drive_lines.usage_line(34_800_000_000, 0, 0, 100)
    assert line.startswith("#subscription-userinfo: upload=0; download=")
    assert "total=0; expire=0" in line
    assert drive_lines.usage_line(150 * 1024 * 1024, 1, 2, 100) == drive_lines.usage_line(199 * 1024 * 1024, 1, 2, 100)  # bucketed
    mk(client, auth, "ga_usage")
    r = client.get("/api/google-api/happ-lines/ga_usage", headers=auth).json()
    assert any(l.startswith("#subscription-userinfo:") for l in r["lines"])
    client.put("/api/google-api/settings", headers=auth, json={"include_usage_info": False})
    assert not any(l.startswith("#subscription-userinfo") for l in client.get("/api/google-api/happ-lines/ga_usage", headers=auth).json()["lines"])
    client.put("/api/google-api/settings", headers=auth, json={"include_usage_info": True})
    client.delete("/api/user/ga_usage", headers=auth)


def test_bot_provision(tmp_path, monkeypatch):
    import json
    from app.google_api import bot_link
    monkeypatch.setenv("GOOGLE_BOT_PROVISION", "1")
    monkeypatch.setenv("GOOGLE_BOT_DIR", str(tmp_path / "bot"))
    assert bot_link.provision() is True
    cfg = json.load(open(tmp_path / "bot" / "config.json"))
    assert cfg["marzban_username"] == "google-bot" and len(cfg["marzban_password"]) >= 24
    pw = cfg["marzban_password"]
    assert bot_link.provision() is False            # second start: nothing changes, password kept
    assert json.load(open(tmp_path / "bot" / "config.json"))["marzban_password"] == pw
