"""Accounts that can never authenticate (empty / missing password or id) are repaired once and then stay stable."""
import json

from app.db import GetDB
from app.db.heal import fix_settings, heal_proxy_credentials
from app.db.models import Proxy, User
from app.models.proxy import ProxyTypes


def test_fix_settings_only_touches_broken_entries():
    ok = {"password": "abcDEF123", "flow": ""}
    assert fix_settings(ProxyTypes.Trojan, ok) == (ok, False)
    for bad in ({}, {"password": ""}, {"password": "  "}, {"password": None}, {"flow": ""}):
        new, changed = fix_settings(ProxyTypes.Trojan, bad)
        assert changed and new["password"].strip()
    good_id = "dadf4331-7ce1-4cef-9666-8c46e17885bd"
    assert fix_settings(ProxyTypes.VLESS, {"id": good_id, "flow": ""}) == ({"id": good_id, "flow": ""}, False)
    new, changed = fix_settings(ProxyTypes.VMess, {"id": "nope"})
    assert changed and len(new["id"]) == 36
    new, changed = fix_settings(ProxyTypes.Shadowsocks, {"password": "x"})
    assert changed and new["method"] == "chacha20-ietf-poly1305"
    assert fix_settings(ProxyTypes.Shadowsocks, {"password": "x", "method": "aes-128-gcm"})[1] is False


def test_heal_persists_a_stable_password(client, auth):
    r = client.post("/api/user", headers=auth, json={"username": "heal_t", "proxies": {"shadowsocks": {}}, "inbounds": {}})
    assert r.status_code == 200
    with GetDB() as db:
        u = db.query(User).filter(User.username == "heal_t").one()
        db.add(Proxy(user_id=u.id, type=ProxyTypes.Trojan, settings={"password": ""}))
        db.commit()
    with GetDB() as db:
        assert heal_proxy_credentials(db) >= 1
        row = db.query(Proxy).filter(Proxy.type == ProxyTypes.Trojan, Proxy.settings["password"].isnot(None)).all()
        pw = [r.settings["password"] for r in row if r.settings.get("password")]
        assert pw and all(p.strip() for p in pw)
        assert heal_proxy_credentials(db) == 0                       # idempotent: nothing left to fix
    a = client.get("/api/user/heal_t", headers=auth).json()["proxies"]["trojan"]["password"]
    b = client.get("/api/user/heal_t", headers=auth).json()["proxies"]["trojan"]["password"]
    assert a == b and a.strip()                                      # the same value on every read (upstream gave a new one each time)


def test_empty_password_on_create_is_replaced(client, auth):
    from app.models.proxy import TrojanSettings
    assert TrojanSettings.model_validate({"password": ""}).password.strip()


def test_json_string_settings_are_decoded_not_overwritten():
    good_id = "dadf4331-7ce1-4cef-9666-8c46e17885bd"
    new, changed = fix_settings(ProxyTypes.VLESS, json.dumps({"id": good_id, "flow": ""}))
    assert not changed and new["id"] == good_id
    new, changed = fix_settings(ProxyTypes.Trojan, "not json")
    assert changed and new["password"]
