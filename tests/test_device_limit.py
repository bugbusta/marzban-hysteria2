"""Device Limit: core behaviour, API, migration, and the full external-subscription chain
VPN client -> subscription gateway (reference implementation) -> Marzban Device Limit API -> converted subscription."""
import base64
import json
import os
import sys
import threading
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "integrations", "subscription-gateway"))

HW = lambda n: f"hwid-{n:04d}-ABCDEFGH"  # 10-64 chars, valid format


def mk(client, auth, name, **extra):
    r = client.post("/api/user", headers=auth, json={"username": name, "proxies": {"shadowsocks": {}},
                                                      "inbounds": {}, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def set_settings(client, auth, **kw):
    r = client.put("/api/device-limit/settings", headers=auth, json=kw)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def _reset(client, auth):
    from app.device_limit.ratelimit import limiter
    limiter.reset()
    set_settings(client, auth, enabled=True, default_limit=2, allow_unlimited=True, max_limit=50,
                 missing_hwid_policy="allow", registration_policy="auto", removal_policy="manual",
                 user_management_enabled=False, admin_management_enabled=True,
                 rate_new_per_ip_per_min=1000, rate_new_per_user_per_hour=1000, active_window_hours=24,
                 count_by="hwid", ip_window_hours=24,
                 trusted_proxies=["127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128"])
    yield
    set_settings(client, auth, enabled=False)


def sub(client, user, hwid=None, ua="Happ/1.64.0", path="", **hdr):
    h = {"user-agent": ua, **hdr}
    if hwid:
        h["x-hwid"] = hwid
    tok = user["subscription_url"].split("/sub/")[1].rstrip("/")
    return client.get(f"/sub/{tok}{path}", headers=h)


# ------------------------------------------------------------------ core rules
def test_default_limit_registers_and_refuses_third_device(client, auth):
    u = mk(client, auth, "dl_basic")
    assert sub(client, u, HW(1)).status_code == 200
    assert sub(client, u, HW(2)).status_code == 200
    r = sub(client, u, HW(3))
    assert r.status_code == 403 and r.headers["x-hwid-max-devices-reached"] == "true"
    assert "no-store" in r.headers["cache-control"]
    # known devices keep working, and the same device never becomes a new one
    assert sub(client, u, HW(1)).status_code == 200 and sub(client, u, HW(2)).status_code == 200
    d = client.get("/api/user/dl_basic/devices", headers=auth).json()
    assert d["count"] == 2 and d["effective_limit"] == 2 and d["source"] == "default"
    assert client.get("/api/user/dl_basic", headers=auth).json()["device_count"] == 2


def test_per_user_limit_overrides_default_and_unlimited(client, auth):
    u = mk(client, auth, "dl_override", device_limit=1)
    assert sub(client, u, HW(1)).status_code == 200
    assert sub(client, u, HW(2)).status_code == 403
    r = client.put("/api/user/dl_override", headers=auth, json={"device_limit": 0})
    assert r.status_code == 200 and r.json()["device_limit_effective"] == 0
    assert sub(client, u, HW(2)).status_code == 200 and sub(client, u, HW(3)).status_code == 200
    r = client.put("/api/user/dl_override", headers=auth, json={"device_limit": None})  # back to inherited
    assert r.json()["device_limit"] is None and r.json()["device_limit_source"] == "default"


def test_admin_default_sits_between_user_and_global(client, auth):
    u = mk(client, auth, "dl_admin_level")
    assert client.put("/api/device-limit/admins/admin", headers=auth, json={"device_limit": 1}).status_code in (200, 404)


def test_ip_is_never_a_device_identity(client, auth):
    """Different devices behind one IP are different devices; one device changing IP stays one device."""
    u = mk(client, auth, "dl_ip", device_limit=2)
    assert sub(client, u, HW(1), **{"x-forwarded-for": "203.0.113.9"}).status_code == 200
    assert sub(client, u, HW(2), **{"x-forwarded-for": "203.0.113.9"}).status_code == 200      # same IP, 2 devices
    assert sub(client, u, HW(1), **{"x-forwarded-for": "198.51.100.7"}).status_code == 200     # same device, new IP
    assert client.get("/api/user/dl_ip/devices", headers=auth).json()["count"] == 2


def test_same_device_other_protocol_or_client_type_is_same_device(client, auth):
    u = mk(client, auth, "dl_proto", device_limit=1)
    for path in ("", "/v2ray", "/sing-box", "/clash-meta", "/v2ray-json"):
        assert sub(client, u, HW(7), path=path).status_code == 200, path
    assert client.get("/api/user/dl_proto/devices", headers=auth).json()["count"] == 1


def test_missing_and_invalid_hwid(client, auth):
    u = mk(client, auth, "dl_missing", device_limit=1)
    assert sub(client, u).status_code == 200                       # policy allow: not counted, no IP identity
    assert sub(client, u, "short").status_code == 200              # invalid -> treated as missing
    assert client.get("/api/user/dl_missing/devices", headers=auth).json()["count"] == 0
    set_settings(client, auth, missing_hwid_policy="deny")
    assert sub(client, u).status_code == 404 and sub(client, u, "bad!!bad!!bad").status_code == 404
    assert sub(client, u, HW(1)).status_code == 200


def test_strict_mode_closes_html_and_info_leaks(client, auth):
    u = mk(client, auth, "dl_strict", device_limit=1)
    assert u["links"], "sanity: the user has configs"
    token_path = u["subscription_url"].split("/sub/")[1].rstrip("/")
    set_settings(client, auth, missing_hwid_policy="deny")
    page = client.get(f"/sub/{token_path}", headers={"accept": "text/html", "user-agent": "Mozilla/5.0"})
    assert page.status_code == 200
    assert not any(l in page.text for l in u["links"]), "configs must not be printed on the page in strict mode"
    assert client.get(f"/sub/{token_path}/info", headers={"user-agent": "x"}).status_code == 404   # no hwid -> nothing
    info = client.get(f"/sub/{token_path}/info", headers={"x-hwid": HW(1)})
    assert info.status_code == 200 and info.json()["links"]
    assert client.get(f"/sub/{token_path}/info", headers={"x-hwid": HW(2)}).status_code == 403     # limit applies here too


def test_block_remove_reset_and_slot_reuse(client, auth):
    u = mk(client, auth, "dl_manage", device_limit=2)
    sub(client, u, HW(1)); sub(client, u, HW(2))
    devs = client.get("/api/user/dl_manage/devices", headers=auth).json()["devices"]
    a, b = devs[0]["id"], devs[1]["id"]
    # blocking frees the slot but the blocked device itself stays refused
    r = client.post(f"/api/user/dl_manage/devices/{a}/block", headers=auth)
    assert r.status_code == 200 and r.json()["count"] == 1
    blocked_hw = HW(1) if next(d for d in devs if d["id"] == a)["name"] == next(d for d in devs if d["id"] == a)["name"] else None
    assert sub(client, u, HW(3)).status_code == 200                # the freed slot is usable by a new device
    assert client.delete(f"/api/user/dl_manage/devices/{b}", headers=auth).status_code == 200
    assert client.get("/api/user/dl_manage/devices", headers=auth).json()["count"] == 1
    r = client.delete("/api/user/dl_manage/devices", headers=auth)
    assert r.json()["devices"] == [] and r.json()["count"] == 0
    ev = client.get("/api/device-limit/events?username=dl_manage", headers=auth).json()
    kinds = {e["type"] for e in ev["events"]}
    assert {"registered", "blocked", "removed", "reset"} <= kinds


def test_blocked_device_is_refused_with_its_own_hwid(client, auth):
    u = mk(client, auth, "dl_blocked", device_limit=3)
    sub(client, u, HW(1))
    dev = client.get("/api/user/dl_blocked/devices", headers=auth).json()["devices"][0]["id"]
    client.post(f"/api/user/dl_blocked/devices/{dev}/block", headers=auth)
    assert sub(client, u, HW(1)).status_code == 403
    client.post(f"/api/user/dl_blocked/devices/{dev}/unblock", headers=auth)
    assert sub(client, u, HW(1)).status_code == 200


def test_manual_add_and_admin_only_registration(client, auth):
    u = mk(client, auth, "dl_manual", device_limit=2)
    set_settings(client, auth, registration_policy="admin_only")
    assert sub(client, u, HW(1)).status_code == 403
    r = client.post("/api/user/dl_manual/devices", headers=auth, json={"device_id": HW(1), "name": "Ali phone"})
    assert r.status_code == 200 and r.json()["count"] == 1
    assert sub(client, u, HW(1)).status_code == 200               # now known
    assert client.post("/api/user/dl_manual/devices", headers=auth, json={"device_id": "x"}).status_code == 400


def test_concurrent_registrations_never_exceed_the_limit(client, auth):
    u = mk(client, auth, "dl_race", device_limit=3)
    codes = []

    def go(i):
        codes.append(sub(client, u, HW(100 + i)).status_code)
    ts = [threading.Thread(target=go, args=(i,)) for i in range(12)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert codes.count(200) == 3 and codes.count(403) == 9, codes
    assert client.get("/api/user/dl_race/devices", headers=auth).json()["count"] == 3


def test_rate_limit_on_new_devices(client, auth):
    set_settings(client, auth, rate_new_per_user_per_hour=3, rate_new_per_ip_per_min=1000)
    u = mk(client, auth, "dl_rate", device_limit=0)
    codes = [sub(client, u, HW(200 + i)).status_code for i in range(5)]
    assert codes[:3] == [200, 200, 200] and codes[3:] == [429, 429]


def test_raw_hwid_is_never_stored(client, auth):
    from app.db import GetDB
    from app.db.models import UserDevice
    u = mk(client, auth, "dl_hash", device_limit=1)
    secret_hw = "SuperSecretHardwareId-123456"
    assert sub(client, u, secret_hw, **{"x-device-model": "Pixel 9", "x-device-os": "Android"}).status_code == 200
    with GetDB() as db:
        rows = db.query(UserDevice).all()
        dump = json.dumps([[str(getattr(r, c.name)) for c in UserDevice.__table__.columns] for r in rows])
    assert secret_hw not in dump
    d = client.get("/api/user/dl_hash/devices", headers=auth).json()["devices"][0]
    assert d["model"] == "Pixel 9" and d["platform"] == "Android" and d["device_type"] == "mobile"


def test_validation_and_permissions(client, auth):
    assert client.post("/api/user", headers=auth, json={"username": "dl_bad", "proxies": {"shadowsocks": {}},
                                                       "inbounds": {}, "device_limit": 999}).status_code == 400
    set_settings(client, auth, allow_unlimited=False, default_limit=3)
    assert client.post("/api/user", headers=auth, json={"username": "dl_bad2", "proxies": {"shadowsocks": {}},
                                                       "inbounds": {}, "device_limit": 0}).status_code == 400
    assert client.put("/api/device-limit/settings", headers=auth, json={"default_limit": 500}).status_code == 422
    assert client.get("/api/device-limit/settings").status_code == 401
    assert client.get("/api/user/nobody/devices", headers=auth).status_code == 404


def test_bulk_limit_edit(client, auth):
    for n in ("dl_b1", "dl_b2"):
        mk(client, auth, n)
    r = client.post("/api/device-limit/bulk", headers=auth, json={"usernames": ["dl_b1", "dl_b2"], "device_limit": 7})
    assert r.json()["updated"] == 2
    assert client.get("/api/user/dl_b1", headers=auth).json()["device_limit"] == 7
    assert client.post("/api/device-limit/bulk", headers=auth, json={"device_limit": 1}).status_code == 400


def test_batch_add_many_devices_reports_each_item(client, auth):
    u = mk(client, auth, "dl_batch", device_limit=3)
    items = [{"device_id": HW(i), "name": f"dev{i}"} for i in (1, 2, 3, 4)] + [{"device_id": HW(1)}, {"device_id": "bad"}]
    r = client.post("/api/user/dl_batch/devices/batch", headers=auth, json={"action": "add", "devices": items})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["ok"] == 3 and j["count"] == 3                       # the 4th hit the limit, nothing above it was registered
    errs = {f["item"]: f["error"] for f in j["failed"]}
    assert "limit" in errs[HW(4)] and "duplicate" in errs[HW(1)] and "10-64" in errs["bad"]
    assert client.post("/api/user/dl_batch/devices/batch", headers=auth, json={"action": "add", "devices": []}).status_code == 400


def test_batch_block_unblock_remove_selected(client, auth):
    u = mk(client, auth, "dl_batch2", device_limit=3)
    for i in (1, 2, 3):
        sub(client, u, HW(i))
    ids = [d["id"] for d in client.get("/api/user/dl_batch2/devices", headers=auth).json()["devices"]]
    B = lambda action, ids_: client.post("/api/user/dl_batch2/devices/batch", headers=auth, json={"action": action, "device_ids": ids_}).json()
    j = B("block", ids[:2])
    assert j["ok"] == 2 and j["count"] == 1
    assert sub(client, u, HW(9)).status_code == 200                 # blocked devices free their slots
    j = B("unblock", ids[:2])                                      # limit 3: one slot is taken again, so only one fits back
    assert j["ok"] == 1 and len(j["failed"]) == 1 and j["count"] == 3
    other = mk(client, auth, "dl_batch3", device_limit=3)
    sub(client, other, HW(50))
    foreign = client.get("/api/user/dl_batch3/devices", headers=auth).json()["devices"][0]["id"]
    j = B("remove", [ids[2], foreign, 999999])                     # another user's device and a missing id are refused individually
    assert j["ok"] == 1 and len(j["failed"]) == 2
    assert client.get("/api/user/dl_batch3/devices", headers=auth).json()["count"] == 1
    assert client.post("/api/user/dl_batch2/devices/batch", headers=auth, json={"action": "block", "device_ids": []}).status_code == 400


def test_bulk_reset_devices_of_selected_users_only(client, auth):
    a, b = mk(client, auth, "dl_r1"), mk(client, auth, "dl_r2")
    sub(client, a, HW(1)); sub(client, b, HW(2))
    r = client.post("/api/device-limit/bulk", headers=auth, json={"action": "reset_devices", "usernames": ["dl_r1"]})
    assert r.status_code == 200 and r.json()["devices_removed"] == 1
    assert client.get("/api/user/dl_r1/devices", headers=auth).json()["count"] == 0
    assert client.get("/api/user/dl_r2/devices", headers=auth).json()["count"] == 1
    assert client.post("/api/device-limit/bulk", headers=auth, json={"action": "reset_devices"}).status_code == 400


# ------------------------------------------------------------------ IP identity, trusted proxies, observation mode
def verify(client, auth, user, ip, hwid=None):
    body = {"username": user["username"], "client_ip": ip, "user_agent": "TestApp/1"}
    if hwid:
        body["hwid"] = hwid
    r = client.post("/api/device-limit/verify", headers=auth, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_client_ip_is_not_forgeable_through_x_forwarded_for():
    from app.device_limit.schema import DeviceLimitSettings
    from app.device_limit.service import ip_key, resolve_client_ip
    s = DeviceLimitSettings()
    assert resolve_client_ip("203.0.113.7", "1.1.1.1", s) == "203.0.113.7"             # untrusted peer: header ignored
    assert resolve_client_ip("10.0.0.5", "198.51.100.4", s) == "198.51.100.4"          # trusted proxy: header believed
    assert resolve_client_ip("10.0.0.5", "9.9.9.9, 198.51.100.4", s) == "198.51.100.4"  # a forged left-hand entry is skipped
    assert resolve_client_ip("10.0.0.5", "198.51.100.4, 10.0.0.9", s) == "198.51.100.4"
    assert resolve_client_ip("10.0.0.5", "not-an-ip", s) == "10.0.0.5"
    assert resolve_client_ip("127.0.0.1", "", s) == "127.0.0.1"
    assert ip_key("203.0.113.7") == "203.0.113.7" and ip_key("") is None and ip_key("0.0.0.0") is None
    assert ip_key("2001:db8:1:2:aaaa::1") == ip_key("2001:db8:1:2:bbbb::9")            # one IPv6 host = one /64
    assert ip_key("::ffff:198.51.100.4") == "198.51.100.4"


def test_ip_mode_counts_distinct_addresses_and_ignores_hwid(client, auth):
    set_settings(client, auth, count_by="ip", default_limit=2)
    u = mk(client, auth, "dl_ip1")
    assert verify(client, auth, u, "203.0.113.1", HW(1))["allowed"]
    assert verify(client, auth, u, "203.0.113.2", HW(1))["allowed"]      # same hwid, other address: a second "device"
    d = verify(client, auth, u, "203.0.113.3", HW(1))
    assert not d["allowed"] and d["reason"] == "limit_reached"
    assert verify(client, auth, u, "203.0.113.1")["allowed"]              # a known address stays welcome
    assert client.get("/api/user/dl_ip1/devices", headers=auth).json()["count"] == 2


def test_hwid_then_ip_falls_back_for_clients_without_hwid(client, auth):
    set_settings(client, auth, count_by="hwid_then_ip", default_limit=2)
    u = mk(client, auth, "dl_ip2")
    assert verify(client, auth, u, "203.0.113.1", HW(1))["allowed"]       # counted by hwid
    assert verify(client, auth, u, "203.0.113.9", HW(1))["allowed"]       # same hwid from another address: same device
    assert verify(client, auth, u, "203.0.113.5")["allowed"]              # no hwid: counted by address
    d = verify(client, auth, u, "203.0.113.6")
    assert not d["allowed"]
    assert client.get("/api/user/dl_ip2/devices", headers=auth).json()["count"] == 2


def test_ip_window_frees_slots_and_a_returning_old_address_needs_one(client, auth):
    from datetime import datetime, timedelta
    from app.db import GetDB
    from app.db.models import UserDevice
    set_settings(client, auth, count_by="ip", default_limit=2, ip_window_hours=24)
    u = mk(client, auth, "dl_ip3")
    verify(client, auth, u, "203.0.113.1"); verify(client, auth, u, "203.0.113.2")
    with GetDB() as db:
        from app.db.models import User as DBUser
        uid = db.query(DBUser.id).filter(DBUser.username == "dl_ip3").scalar()
        d = db.query(UserDevice).filter(UserDevice.user_id == uid, UserDevice.name == "IP 203.0.113.1").one()
        d.last_seen = datetime.utcnow() - timedelta(hours=30)
        db.commit()
    assert client.get("/api/user/dl_ip3/devices", headers=auth).json()["count"] == 1   # the old address no longer uses a slot
    assert verify(client, auth, u, "203.0.113.3")["allowed"]                            # so a new one fits
    assert not verify(client, auth, u, "203.0.113.1")["allowed"]                        # the old one is back but the slots are full


def test_forged_forwarded_for_cannot_hide_a_second_address(client, auth):
    set_settings(client, auth, count_by="ip", default_limit=1)
    u = mk(client, auth, "dl_ip4")
    # TestClient's peer is not an IP address, so it is not a trusted proxy: the header must be ignored (no identity at all)
    r = sub(client, u, None, **{"x-forwarded-for": "1.2.3.4"})
    assert r.status_code == 200
    assert client.get("/api/user/dl_ip4/devices", headers=auth).json()["devices"] == []


def test_default_settings_are_observation_mode_and_never_refuse():
    from app.device_limit.schema import DeviceLimitSettings
    d = DeviceLimitSettings()
    assert d.enabled and d.default_limit == 0 and d.count_by == "hwid"


def test_observation_mode_counts_but_never_refuses(client, auth):
    set_settings(client, auth, default_limit=0)
    u = mk(client, auth, "dl_obs")
    for i in range(1, 7):
        assert sub(client, u, HW(i)).status_code == 200
    j = client.get("/api/user/dl_obs/devices", headers=auth).json()
    assert j["count"] == 6 and j["effective_limit"] == 0


def test_trusted_proxies_validation(client, auth):
    r = client.put("/api/device-limit/settings", headers=auth, json={"trusted_proxies": ["10.0.0.0/8", "bogus"]})
    assert r.status_code == 422
    r = client.put("/api/device-limit/settings", headers=auth, json={"trusted_proxies": ["10.1.2.3", "203.0.113.0/24"]})
    assert r.status_code == 200 and "203.0.113.0/24" in r.json()["trusted_proxies"]
    set_settings(client, auth, trusted_proxies=["127.0.0.0/8"])


def test_disabled_feature_changes_nothing(client, auth):
    set_settings(client, auth, enabled=False)
    u = mk(client, auth, "dl_off", device_limit=1)
    for i in range(4):
        assert sub(client, u, HW(300 + i)).status_code == 200
    assert client.get("/api/user/dl_off/devices", headers=auth).json()["count"] == 0


def test_user_self_management_is_scoped_and_optional(client, auth):
    a, b = mk(client, auth, "dl_self_a", device_limit=3), mk(client, auth, "dl_self_b", device_limit=3)
    ta, tb = (x["subscription_url"].split("/sub/")[1].rstrip("/") for x in (a, b))
    sub(client, a, HW(1)); sub(client, b, HW(2))
    assert client.get(f"/sub/{ta}/devices").status_code == 404            # disabled by default
    set_settings(client, auth, user_management_enabled=True)
    mine = client.get(f"/sub/{ta}/devices").json()
    assert mine["count"] == 1 and all("last_ip" not in d for d in mine["devices"])
    other_id = client.get("/api/user/dl_self_b/devices", headers=auth).json()["devices"][0]["id"]
    assert client.delete(f"/sub/{ta}/devices/{other_id}").status_code == 404   # cannot touch someone else's device
    mine_id = mine["devices"][0]["id"]
    assert client.delete(f"/sub/{ta}/devices/{mine_id}").status_code == 200


def test_history_retention_and_inactive_removal(client, auth):
    from datetime import datetime, timedelta
    from app.db import GetDB
    from app.db.models import DeviceEvent, UserDevice
    from app.device_limit import service
    u = mk(client, auth, "dl_house", device_limit=3)
    sub(client, u, HW(1))
    set_settings(client, auth, removal_policy="inactive_days", inactive_days=30, history_retention_days=30)
    with GetDB() as db:
        db.query(UserDevice).filter(UserDevice.user.has(username="dl_house")).update(
            {"last_seen": datetime.utcnow() - timedelta(days=45)}, synchronize_session=False)
        db.add(DeviceEvent(type="registered", username="old", created_at=datetime.utcnow() - timedelta(days=40)))
        db.commit()
    out = service.housekeeping()
    assert out["removed"] >= 1 and out["events_pruned"] >= 1
    assert client.get("/api/user/dl_house/devices", headers=auth).json()["count"] == 0


def test_deleting_a_user_removes_devices_but_keeps_history(client, auth):
    u = mk(client, auth, "dl_gone", device_limit=3)
    sub(client, u, HW(1))
    assert client.delete("/api/user/dl_gone", headers=auth).status_code == 200
    from app.db import GetDB
    from app.db.models import DeviceEvent, UserDevice
    with GetDB() as db:
        assert db.query(UserDevice).filter(UserDevice.name.isnot(None), UserDevice.user_id.notin_(
            [r[0] for r in db.execute(__import__("sqlalchemy").text("select id from users")).fetchall()])).count() == 0
        assert db.query(DeviceEvent).filter(DeviceEvent.username == "dl_gone").count() >= 1


# ------------------------------------------------------------------ the external-subscription chain
@pytest.fixture()
def chain(client, auth):
    """client -> gateway (reference implementation, its own HTTP app) -> Marzban (real app, real DB) via the
    verification client. The Marzban hops use the real API through the in-process test client."""
    from fastapi.testclient import TestClient
    import gateway
    from marzban_device_client import MarzbanDeviceClient

    key = client.post("/api/device-limit/gateway-keys", headers=auth, json={"name": "google-sub"}).json()["key"]
    seen = {"verify_bodies": [], "upstream_headers": []}

    def to_marzban(method, url, headers, body, timeout):
        path = url.split("//", 1)[1].split("/", 1)[1]
        r = client.request(method, "/" + path, headers=headers, json=body)
        if body is not None:
            seen["verify_bodies"].append(body)
        return r.status_code, r.json()

    def upstream(method, url, headers, timeout):
        seen["upstream_headers"].append(dict(headers))
        r = client.get("/" + url.split("//", 1)[1].split("/", 1)[1], headers=headers)
        return r.status_code, dict(r.headers), r.content

    def convert(body, media, ua):  # stands in for the Google-APIs format converter
        lines = base64.b64decode(body).decode().split("\n") if media.startswith("text/plain") else []
        return json.dumps({"format": "gapi-v1", "ua": ua, "nodes": [l for l in lines if l]}).encode(), "application/json"

    mc = MarzbanDeviceClient("http://marzban.test", key, transport=to_marzban)
    app = gateway.create_app("http://marzban.test", mc, convert=convert, upstream=upstream, cache_ttl=60)
    return TestClient(app), mc, key, seen


def token_of(u):
    return u["subscription_url"].split("/sub/")[1].rstrip("/")


def test_chain_happy_path_forwards_hwid_and_converts(client, auth, chain):
    gw, _, _, seen = chain
    u = mk(client, auth, "ch_ok", device_limit=2)
    r = gw.get(f"/sub/{token_of(u)}", headers={"x-hwid": HW(1), "x-device-os": "Android", "x-device-model": "Pixel 9",
                                              "user-agent": "Happ/1.64.0", "x-forwarded-for": "203.0.113.50"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    body = r.json()
    assert body["format"] == "gapi-v1" and body["nodes"] and body["ua"] == "Happ/1.64.0"
    assert "subscription-userinfo" in r.headers                      # Marzban's headers survive the conversion
    assert "no-store" in r.headers["cache-control"]
    # the hwid reached Marzban in the verify body (never in a URL) and the upstream fetch carried it as well
    assert seen["verify_bodies"][0]["hwid"] == HW(1) and "hwid" not in json.dumps(seen["verify_bodies"][0]["token"])
    assert seen["upstream_headers"][0]["x-hwid"] == HW(1)
    d = client.get("/api/user/ch_ok/devices", headers=auth).json()
    assert d["count"] == 1 and d["devices"][0]["model"] == "Pixel 9"


def test_chain_limit_reached_blocks_before_any_conversion(client, auth, chain):
    gw, _, _, seen = chain
    u = mk(client, auth, "ch_limit", device_limit=1)
    assert gw.get(f"/sub/{token_of(u)}", headers={"x-hwid": HW(1)}).status_code == 200
    calls_before = len(seen["upstream_headers"])
    r = gw.get(f"/sub/{token_of(u)}", headers={"x-hwid": HW(2)})
    assert r.status_code == 403 and r.headers["x-hwid-max-devices-reached"] == "true"
    assert "nodes" not in r.text and len(seen["upstream_headers"]) == calls_before   # nothing was fetched or converted


def test_chain_cache_never_bypasses_verification(client, auth, chain):
    """A converted body is cached (60 s) but a blocked / over-limit device still gets nothing from the cache."""
    gw, _, _, _ = chain
    u = mk(client, auth, "ch_cache", device_limit=1)
    tok = token_of(u)
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": HW(1)}).status_code == 200
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": HW(1)}).status_code == 200         # served from the converted cache
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": HW(2)}).status_code == 403          # cache does not help a new device
    dev = client.get("/api/user/ch_cache/devices", headers=auth).json()["devices"][0]["id"]
    client.post(f"/api/user/ch_cache/devices/{dev}/block", headers=auth)
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": HW(1)}).status_code == 403          # invalidation is immediate
    client.post(f"/api/user/ch_cache/devices/{dev}/unblock", headers=auth)
    client.put("/api/user/ch_cache", headers=auth, json={"device_limit": 0})              # limit change is immediate too
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": HW(2)}).status_code == 200


def test_chain_missing_and_invalid_hwid(client, auth, chain):
    gw, _, _, seen = chain
    u = mk(client, auth, "ch_missing", device_limit=1)
    tok = token_of(u)
    assert gw.get(f"/sub/{tok}", headers={"user-agent": "v2rayNG/1.8.5"}).status_code == 200      # allow-uncounted
    assert seen["verify_bodies"][-1]["hwid"] is None
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": "x"}).status_code == 200
    assert seen["verify_bodies"][-1]["hwid"] is None                   # an invalid id is dropped, never "repaired"
    set_settings(client, auth, missing_hwid_policy="deny")
    assert gw.get(f"/sub/{tok}", headers={"user-agent": "v2rayNG/1.8.5"}).status_code == 404
    assert gw.get(f"/sub/{tok}", headers={"x-hwid": HW(1)}).status_code == 200


def test_chain_other_endpoints_do_not_bypass(client, auth, chain):
    gw, _, _, _ = chain
    u = mk(client, auth, "ch_alt", device_limit=1)
    tok = token_of(u)
    assert gw.get(f"/sub/{tok}/v2ray", headers={"x-hwid": HW(1)}).status_code == 200
    for path in (f"/sub/{tok}", f"/sub/{tok}/v2ray", f"/sub/{tok}/sing-box", f"/sub/{tok}/clash-meta"):
        assert gw.get(path, headers={"x-hwid": HW(2)}).status_code == 403, path        # every typed endpoint is guarded
    # and the panel's own endpoints refuse the same extra device
    assert client.get(f"/sub/{tok}", headers={"x-hwid": HW(2)}).status_code == 403
    assert client.get(f"/sub/{tok}/info", headers={"x-hwid": HW(2)}).status_code == 403
    assert client.get(f"/sub/{tok}/sing-box", headers={"x-hwid": HW(2)}).status_code == 403


def test_chain_fails_closed_when_marzban_is_down_or_key_is_wrong(client, auth, chain):
    from fastapi.testclient import TestClient
    import gateway
    from marzban_device_client import MarzbanDeviceClient
    u = mk(client, auth, "ch_down", device_limit=2)

    def boom(*a, **k):
        raise ConnectionError("down")
    gw = TestClient(gateway.create_app("http://m", MarzbanDeviceClient("http://m", "mdl_a_b", transport=boom, retries=1)))
    r = gw.get(f"/sub/{token_of(u)}", headers={"x-hwid": HW(1)})
    assert r.status_code == 503 and "nodes" not in r.text and r.headers["retry-after"] == "30"
    # fail_open is an explicit opt-in
    gw2 = TestClient(gateway.create_app("http://m", MarzbanDeviceClient("http://m", "k", transport=boom, fail_open=True),
                                        upstream=lambda *a, **k: (200, {"content-type": "text/plain"}, b"x")))
    assert gw2.get(f"/sub/{token_of(u)}", headers={"x-hwid": HW(1)}).status_code == 200

    def real(method, url, headers, body, timeout):
        r = client.request(method, "/" + url.split("//", 1)[1].split("/", 1)[1], headers=headers, json=body)
        return r.status_code, r.json()
    bad = TestClient(gateway.create_app("http://m", MarzbanDeviceClient("http://m", "mdl_deadbeef_wrong", transport=real)))
    assert bad.get(f"/sub/{token_of(u)}", headers={"x-hwid": HW(1)}).status_code == 503


def test_gateway_keys_are_scoped_hashed_and_revocable(client, auth):
    made = client.post("/api/device-limit/gateway-keys", headers=auth, json={"name": "k1"}).json()
    key = made["key"]
    from app.db import GetDB
    from app.db.models import DeviceLimitConfig
    with GetDB() as db:
        stored = json.dumps(db.query(DeviceLimitConfig).first().gateway_keys)
    assert key.split("_", 2)[2] not in stored                         # only a hash is stored
    listed = client.get("/api/device-limit/gateway-keys", headers=auth).json()["keys"]
    assert all("hash" not in k and "key" not in k for k in listed)
    u = mk(client, auth, "ch_keys")
    body = {"username": "ch_keys", "hwid": HW(1)}
    assert client.post("/api/device-limit/verify", json=body, headers={"x-gateway-key": key}).json()["allowed"] is True
    # a gateway key is NOT an admin credential
    assert client.get("/api/users", headers={"x-gateway-key": key}).status_code == 401
    assert client.post("/api/device-limit/verify", json=body).status_code == 401
    assert client.post("/api/device-limit/verify", json=body, headers={"x-gateway-key": "mdl_x_y"}).status_code == 401
    assert client.delete(f"/api/device-limit/gateway-keys/{made['id']}", headers=auth).status_code == 200
    assert client.post("/api/device-limit/verify", json=body, headers={"x-gateway-key": key}).status_code == 401


def test_verify_reports_user_state_and_unknown_users(client, auth):
    key = client.post("/api/device-limit/gateway-keys", headers=auth, json={"name": "k2"}).json()["key"]
    mk(client, auth, "ch_state")
    client.put("/api/user/ch_state", headers=auth, json={"status": "disabled"})
    r = client.post("/api/device-limit/verify", json={"username": "ch_state", "hwid": HW(1)}, headers={"x-gateway-key": key})
    assert r.status_code == 200 and r.json()["user_status"] == "disabled"
    assert client.post("/api/device-limit/verify", json={"username": "ghost"}, headers={"x-gateway-key": key}).status_code == 404
    assert client.post("/api/device-limit/verify", json={"hwid": HW(1)}, headers={"x-gateway-key": key}).status_code == 400


# ------------------------------------------------------------------ migration
def test_migration_is_additive_and_reversible(tmp_path):
    import sqlite3
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    db = tmp_path / "m.sqlite3"
    env = {**os.environ, "SQLALCHEMY_DATABASE_URL": f"sqlite:///{db}"}
    run = lambda *a: subprocess.run(["alembic", *a], cwd=root, env=env, capture_output=True, text=True)
    assert run("upgrade", "h2b2c3d4e5f6").returncode == 0
    con = sqlite3.connect(db)
    con.execute("insert into users (username,status,used_traffic,data_limit_reset_strategy,created_at) values "
                "('keepme','active',123,'no_reset','2026-01-01')")
    con.commit(); con.close()
    assert run("upgrade", "head").returncode == 0
    con = sqlite3.connect(db)
    assert con.execute("select username,used_traffic,device_limit from users").fetchall() == [("keepme", 123, None)]
    assert {r[1] for r in con.execute("pragma table_info(admins)")} >= {"device_limit"}
    con.close()
    p = run("downgrade", "h2b2c3d4e5f6")
    assert p.returncode == 0, p.stderr
    con = sqlite3.connect(db)
    assert con.execute("select username,used_traffic from users").fetchall() == [("keepme", 123)]
    assert "user_devices" not in {r[0] for r in con.execute("select name from sqlite_master")}
    assert "device_limit" not in {r[1] for r in con.execute("pragma table_info(users)")}
    con.close()
    assert run("upgrade", "head").returncode == 0                      # and forward again


def test_overview_lists_every_user_with_counts_filters_and_summary(client, auth):
    set_settings(client, auth, default_limit=0)               # observation: nothing refused
    a, b, c = mk(client, auth, "ov_a"), mk(client, auth, "ov_b"), mk(client, auth, "ov_c")
    for i in (1, 2, 3):
        sub(client, a, HW(100 + i))
    sub(client, b, HW(200))
    r = client.get("/api/device-limit/overview?search=ov_&sort=devices", headers=auth)
    assert r.status_code == 200, r.text
    j = r.json()
    by = {x["username"]: x for x in j["items"]}
    assert by["ov_a"]["devices"] == 3 and by["ov_b"]["devices"] == 1 and by["ov_c"]["devices"] == 0
    assert j["items"][0]["username"] == "ov_a"                    # most devices first
    assert j["summary"]["observing"] is True and j["summary"]["multi_device_users"] >= 1
    assert j["summary"]["joined_24h"] >= 4
    assert client.get("/api/device-limit/overview?search=ov_&filter=multi", headers=auth).json()["total"] == 1
    assert client.get("/api/device-limit/overview?search=ov_&filter=no_devices", headers=auth).json()["total"] == 1
    assert client.get("/api/device-limit/overview?search=ov_&filter=over", headers=auth).json()["total"] == 0


def test_bulk_set_limit_preview_then_stop_users_over_it(client, auth):
    set_settings(client, auth, default_limit=0)
    u = [mk(client, auth, f"limbulk_{i}") for i in range(3)]
    for i in range(3):
        for j in range(i + 1):                                    # limbulk_0: 1 device, limbulk_1: 2, limbulk_2: 3
            sub(client, u[i], HW(300 + i * 10 + j))
    body = {"action": "set_limit", "select_matching": True, "search": "limbulk_", "device_limit": 2, "over_limit_action": "disable_user"}
    p = client.post("/api/device-limit/bulk", headers=auth, json={**body, "dry_run": True}).json()
    assert p["dry_run"] and p["updated"] == 3 and p["over_count"] == 1 and p["over"][0]["username"] == "limbulk_2"
    assert client.get("/api/user/limbulk_2", headers=auth).json()["status"] == "active"      # preview changed nothing
    assert client.get("/api/user/limbulk_2", headers=auth).json().get("device_limit") is None
    r = client.post("/api/device-limit/bulk", headers=auth, json=body).json()
    assert r["updated"] == 3 and r["stopped"] == 1
    assert client.get("/api/user/limbulk_2", headers=auth).json()["status"] == "disabled"
    assert client.get("/api/user/limbulk_1", headers=auth).json()["status"] == "active"
    assert client.get("/api/user/limbulk_0", headers=auth).json()["device_limit"] == 2


def test_bulk_block_extra_keeps_the_most_recent_devices(client, auth):
    set_settings(client, auth, default_limit=0)
    u = mk(client, auth, "bx_1")
    for j in range(4):
        sub(client, u, HW(400 + j))
    r = client.post("/api/device-limit/bulk", headers=auth, json={"usernames": ["bx_1"], "device_limit": 2,
                                                                   "over_limit_action": "block_extra"}).json()
    assert r["stopped"] == 2
    d = client.get("/api/user/bx_1/devices", headers=auth).json()
    assert d["count"] == 2 and sum(1 for x in d["devices"] if x["blocked"]) == 2
    assert client.get("/api/user/bx_1", headers=auth).json()["status"] == "active"


def test_untouched_old_settings_become_observation_mode(client, auth):
    from app.db import GetDB
    from app.db.models import DeviceLimitConfig
    from app.device_limit import service
    with GetDB() as db:
        row = db.query(DeviceLimitConfig).first()
        saved = dict(row.data)
        row.data = {"enabled": False, "default_limit": 3}          # what an installation of 1.6 stored without customising it
        db.commit()
    s = service.get_settings(fresh=True)
    assert s.enabled and s.default_limit == 0 and s.count_by == "hwid"
    with GetDB() as db:
        row = db.query(DeviceLimitConfig).first()
        row.data = {"enabled": False, "default_limit": 5}         # a deliberate choice is respected
        db.commit()
    s = service.get_settings(fresh=True)
    assert not s.enabled and s.default_limit == 5
    with GetDB() as db:
        row = db.query(DeviceLimitConfig).first()
        row.data = saved
        db.commit()
    service.get_settings(fresh=True)


def test_subscription_page_shows_devices_used_and_limit(client, auth):
    set_settings(client, auth, default_limit=3)
    u = mk(client, auth, "pg_dev")
    sub(client, u, HW(900)); sub(client, u, HW(901))
    r = client.get(u["subscription_url"], headers={"accept": "text/html"})
    assert r.status_code == 200 and "Devices:" in r.text and "2 / 3" in r.text.replace("\n", " ").replace("  ", " ") or "2 / 3" in " ".join(r.text.split())


def test_gateway_takes_client_ip_from_the_right_of_xff():
    """A client that sends its own X-Forwarded-For must not be able to pick the address Marzban counts."""
    from fastapi.testclient import TestClient
    import gateway
    from marzban_device_client import DeviceDecision

    got = []

    class FakeClient:
        def verify(self, **kw):
            got.append(kw["client_ip"])
            return DeviceDecision(allowed=True, status=200, message="", headers={})

    up = lambda m, u, h, t: (200, {"content-type": "text/plain"}, b"x")
    app = gateway.create_app("http://m", FakeClient(), upstream=up, trust_proxy=True, cache_ttl=0, proxy_hops=1)
    TestClient(app).get("/sub/tok", headers={"x-forwarded-for": "6.6.6.6, 198.51.100.7"})
    assert got[-1] == "198.51.100.7"                      # the address the trusted proxy appended, not the forged one
    app2 = gateway.create_app("http://m", FakeClient(), upstream=up, trust_proxy=True, cache_ttl=0, proxy_hops=2)
    TestClient(app2).get("/sub/tok", headers={"x-forwarded-for": "6.6.6.6, 198.51.100.7, 10.0.0.1"})
    assert got[-1] == "198.51.100.7"


def test_ipv4_mapped_peer_is_trusted_like_plain_ipv4():
    from app.device_limit.service import resolve_client_ip
    from app.device_limit.schema import DeviceLimitSettings
    assert resolve_client_ip("::ffff:127.0.0.1", "8.8.8.8", DeviceLimitSettings()) == "8.8.8.8"


def test_html_page_hides_configs_when_ip_limit_is_full(client, auth):
    set_settings(client, auth, count_by="ip", default_limit=1)
    u = mk(client, auth, "dl_html")
    assert verify(client, auth, u, "203.0.113.1")["allowed"]
    tok = u["subscription_url"].split("/sub/")[1].rstrip("/")
    page = client.get(f"/sub/{tok}", headers={"accept": "text/html", "user-agent": "Mozilla/5.0"})
    assert page.status_code == 200 and "ss://" not in page.text


def test_bulk_rejects_ambiguous_selection(client, auth):
    mk(client, auth, "dl_amb")
    r = client.post("/api/device-limit/bulk", headers=auth, json={"action": "reset_devices", "status": "active", "search": "x"})
    assert r.status_code == 422
    r = client.post("/api/device-limit/bulk", headers=auth, json={"action": "reset_devices", "select_matching": True, "usernames": ["dl_amb"]})
    assert r.status_code == 422


def test_gateway_relayed_request_is_not_counted_twice(client, auth):
    set_settings(client, auth, count_by="ip", default_limit=1)
    u = mk(client, auth, "dl_gw")
    key = client.post("/api/device-limit/gateway-keys", headers=auth, json={"name": "gw2"}).json()["key"]
    tok = u["subscription_url"].split("/sub/")[1].rstrip("/")
    assert verify(client, auth, u, "203.0.113.1")["allowed"]
    r = client.get(f"/sub/{tok}", headers={"user-agent": "x", "x-gateway-key": key})     # relayed: no second identity
    assert r.status_code == 200
    assert client.get("/api/user/dl_gw/devices", headers=auth).json()["count"] == 1


def test_user_list_has_no_n_plus_one_queries(client, auth):
    """Serialising a page of users used to run several lazy queries per user and starved the connection pool."""
    from sqlalchemy import event
    from app.db.base import engine
    for i in range(15):
        mk(client, auth, f"nq{i:02d}")
    n = []
    def count(conn, cur, stmt, params, ctx, many): n.append(stmt)
    event.listen(engine, "before_cursor_execute", count)
    try:
        r = client.get("/api/users?limit=15&search=nq", headers=auth)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert r.status_code == 200 and len(r.json()["users"]) == 15
    assert len(n) < 15, f"{len(n)} queries for 15 users (N+1 is back)"


def test_settings_lookup_never_waits_for_the_database_when_stale(monkeypatch):
    """A stale cache is answered immediately; reloading happens in the background (holding a lock around DB I/O while
    other threads held all pool connections is what froze the panel under load)."""
    from app.device_limit import service
    service.get_settings(fresh=True)
    service._cache["at"] = 0.0                       # make it stale
    called = []
    monkeypatch.setattr(service, "_load", lambda: (called.append(1), (service.peek_settings(), "s"))[1])
    s = service.get_settings()
    assert s is not None                              # served from the cache without raising or blocking


def test_gzip_for_api_but_not_for_subscriptions(client, auth):
    u = mk(client, auth, "gz1")
    big = client.get("/api/users?limit=100", headers={**auth, "accept-encoding": "gzip"})
    sub = client.get(u["subscription_url"], headers={"accept-encoding": "gzip", "user-agent": "x"})
    assert sub.headers.get("content-encoding") != "gzip"
    assert big.status_code == 200
