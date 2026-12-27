"""Groups: CRUD, assignment, bulk protocols, device-limit chain, subscription branding and remark templates."""
import base64
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_device_limit import HW, mk, set_settings, sub  # noqa: E402


@pytest.fixture(autouse=True)
def _trojan_inbound(client, monkeypatch):
    """The default test core only has a Shadowsocks inbound; bulk changes refuse protocols nobody could use."""
    from app import xray
    monkeypatch.setitem(xray.config.inbounds_by_protocol, "trojan", [{"tag": "T", "protocol": "trojan"}])


@pytest.fixture(autouse=True)
def _dl(client, auth):
    from app.device_limit.ratelimit import limiter
    limiter.reset()
    set_settings(client, auth, enabled=True, default_limit=2, allow_unlimited=True, max_limit=50,
                 missing_hwid_policy="allow", registration_policy="auto", count_by="hwid",
                 rate_new_per_ip_per_min=1000, rate_new_per_user_per_hour=1000,
                 trusted_proxies=["127.0.0.0/8"])
    yield
    set_settings(client, auth, enabled=False)
    client.put("/api/groups/branding/global", headers=auth, json={})


def grp(client, auth, name, **kw):
    r = client.post("/api/groups", headers=auth, json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_crud_and_unique_name(client, auth):
    g = grp(client, auth, "gr_crud", description="d", device_limit=3, protocols=["shadowsocks"])
    assert grp_count(client, auth, g["id"]) == 0
    assert client.post("/api/groups", headers=auth, json={"name": "GR_CRUD"}).status_code == 409
    r = client.put(f"/api/groups/{g['id']}", headers=auth, json={"name": "gr_crud2", "device_limit": 5})
    assert r.status_code == 200 and r.json()["device_limit"] == 5 and r.json()["name"] == "gr_crud2"
    assert client.post("/api/groups", headers=auth, json={"name": "x", "protocols": ["nope"]}).status_code == 422
    assert client.delete(f"/api/groups/{g['id']}", headers=auth).json()["deleted"] == g["id"]
    assert client.delete(f"/api/groups/{g['id']}", headers=auth).status_code == 404


def grp_count(client, auth, gid):
    return next(x["members"] for x in client.get("/api/groups", headers=auth).json()["groups"] if x["id"] == gid)


def test_assign_group_limit_applies_and_delete_releases(client, auth):
    g = grp(client, auth, "gr_limit", device_limit=1)
    u = mk(client, auth, "gr_u1")
    r = client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_u1"], "target_group_id": g["id"]})
    assert r.status_code == 200 and r.json()["moved"] == 1
    assert grp_count(client, auth, g["id"]) == 1
    u = client.get("/api/user/gr_u1", headers=auth).json()
    assert u["group_id"] == g["id"] and u["device_limit_effective"] == 1
    assert sub(client, u, HW(1)).status_code == 200
    assert sub(client, u, HW(2)).status_code == 403           # the group limit (1) beats the global default (2)
    # delete releases the member and the default applies again
    assert client.delete(f"/api/groups/{g['id']}", headers=auth).json()["members_released"] == 1
    u = client.get("/api/user/gr_u1", headers=auth).json()
    assert u["group_id"] is None and u["device_limit_effective"] == 2


def test_selection_must_be_explicit(client, auth):
    g = grp(client, auth, "gr_sel")
    assert client.post("/api/groups/assign", headers=auth, json={"target_group_id": g["id"]}).status_code == 422
    assert client.post("/api/groups/assign", headers=auth, json={"usernames": ["a"], "all_users": True,
                                                                  "target_group_id": g["id"]}).status_code == 422


def test_bulk_protocol_add_remove_and_dry_run(client, auth):
    for n in ("gr_p1", "gr_p2"):
        mk(client, auth, n)
    sel = {"usernames": ["gr_p1", "gr_p2"], "action": "add", "protocols": ["trojan"]}
    d = client.post("/api/groups/protocols", headers=auth, json={**sel, "dry_run": True}).json()
    assert d["changed"] == 2 and d["dry_run"]
    assert "trojan" not in client.get("/api/user/gr_p1", headers=auth).json()["proxies"]     # nothing changed
    r = client.post("/api/groups/protocols", headers=auth, json=sel).json()
    assert r["changed"] == 2
    assert "trojan" in client.get("/api/user/gr_p1", headers=auth).json()["proxies"]
    assert client.post("/api/groups/protocols", headers=auth, json=sel).json()["changed"] == 0   # idempotent
    r = client.post("/api/groups/protocols", headers=auth, json={**sel, "action": "remove"}).json()
    assert r["changed"] == 2
    assert "trojan" not in client.get("/api/user/gr_p2", headers=auth).json()["proxies"]
    # removing the only protocol is refused per user, never leaves a user without any
    r = client.post("/api/groups/protocols", headers=auth, json={**sel, "action": "remove", "protocols": ["shadowsocks"]}).json()
    assert r["changed"] == 0 and len(r["errors"]) == 2


def test_bulk_enable_hysteria2_for_existing_users(client, auth):
    mk(client, auth, "gr_h1")
    r = client.post("/api/groups/protocols", headers=auth,
                    json={"usernames": ["gr_h1"], "action": "add", "protocols": ["hysteria2"]})
    assert r.status_code == 200 and r.json()["changed"] == 1, r.text
    px = client.get("/api/user/gr_h1", headers=auth).json()["proxies"]
    assert px["hysteria2"]["password"]


def test_group_protocols_applied_on_assign(client, auth):
    g = grp(client, auth, "gr_proto", protocols=["shadowsocks", "trojan"])
    mk(client, auth, "gr_a1")
    r = client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_a1"], "target_group_id": g["id"]}).json()
    assert r["protocols"]["changed"] == 1
    assert set(client.get("/api/user/gr_a1", headers=auth).json()["proxies"]) == {"shadowsocks", "trojan"}


def test_branding_headers_group_global_env_and_hide(client, auth):
    u = mk(client, auth, "gr_brand")
    base = sub(client, u, HW(1))
    assert base.status_code == 200 and "announce" not in base.headers
    # global
    assert client.put("/api/groups/branding/global", headers=auth,
                      json={"title": "GLOBAL", "announce": "hello", "update_interval": 3}).status_code == 200
    r = sub(client, u, HW(1))
    assert r.headers["profile-update-interval"] == "3"
    assert base64.b64decode(r.headers["announce"].split("base64:")[1]).decode() == "hello"
    # group overrides; "" hides
    g = grp(client, auth, "gr_brand_g", branding={"title": "GRP", "announce": "", "update_interval": 0})
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_brand"], "target_group_id": g["id"]})
    r = sub(client, u, HW(1))
    assert "announce" not in r.headers and "profile-update-interval" not in r.headers
    assert base64.b64decode(r.headers["profile-title"].split("base64:")[1]).decode() == "GRP"
    p = client.get("/api/groups/branding/preview", headers=auth, params={"username": "gr_brand"}).json()
    assert p["title"] == "GRP" and p["group"] == "gr_brand_g"


def test_remark_template_in_links_and_validation(client, auth):
    assert client.put("/api/groups/branding/global", headers=auth, json={"remark_template": "{FOO}"}).status_code == 422
    assert client.put("/api/groups/branding/global", headers=auth, json={"remark_template": "no placeholder"}).status_code == 422
    g = grp(client, auth, "VIP", branding={"remark_template": "{GROUP} | {REMARK} | {USERNAME}"})
    mk(client, auth, "gr_rm")
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_rm"], "target_group_id": g["id"]})
    links = client.get("/api/user/gr_rm", headers=auth).json()["links"]
    assert links, "user has links"
    assert all("VIP" in l and "gr_rm" in l for l in links if l.startswith("ss://"))


def test_remark_template_helper_never_raises():
    from app.subscription import share as service
    assert service.apply_remark_template("x", {"REMARK_TEMPLATE": "{BAD", "USERNAME": "u"}) == "x"   # never raises
    assert service.apply_remark_template("x", {"REMARK_TEMPLATE": "{REMARK}-{USERNAME}", "USERNAME": "u"}) == "x-u"


def test_user_create_and_modify_with_group(client, auth):
    g = grp(client, auth, "gr_mk", device_limit=1, protocols=["shadowsocks", "trojan"])
    assert client.post("/api/user", headers=auth, json={"username": "gr_bad", "proxies": {"shadowsocks": {}},
                                                         "inbounds": {}, "group_id": 99999}).status_code == 422
    u = mk(client, auth, "gr_new", group_id=g["id"])
    assert u["group_id"] == g["id"] and u["group_name"] == "gr_mk"
    assert set(u["proxies"]) == {"shadowsocks", "trojan"}          # the group's protocols were added
    r = client.put("/api/user/gr_new", headers=auth, json={"group_id": None})
    assert r.status_code == 200 and r.json()["group_id"] is None


def test_usage_pruning_keeps_recent_rows():
    from datetime import datetime, timedelta
    from app.db import GetDB
    from app.db.models import NodeUsage
    from app.jobs.db_maintenance import prune_usages
    now = datetime.utcnow().replace(minute=0, second=0, microsecond=0)
    with GetDB() as db:
        db.add_all([NodeUsage(created_at=now - timedelta(days=400, hours=h), node_id=None, uplink=1, downlink=1) for h in range(3)])
        db.add(NodeUsage(created_at=now - timedelta(days=1), node_id=None, uplink=1, downlink=1))
        db.commit()
    assert prune_usages(180)["node_usages"] >= 3
    with GetDB() as db:
        assert db.query(NodeUsage).filter(NodeUsage.created_at >= now - timedelta(days=2)).count() >= 1
        assert db.query(NodeUsage).filter(NodeUsage.created_at < now - timedelta(days=180)).count() == 0
    assert prune_usages(0) == {"node_user_usages": 0, "node_usages": 0}


def test_users_list_filter_by_group(client, auth):
    g = grp(client, auth, "gr_filter")
    mk(client, auth, "gr_f1", group_id=g["id"])
    mk(client, auth, "gr_f2")
    r = client.get("/api/users", headers=auth, params={"group_id": g["id"]}).json()
    assert [u["username"] for u in r["users"]] == ["gr_f1"] and r["total"] == 1
    r = client.get("/api/users", headers=auth, params={"group_id": 0, "search": "gr_f"}).json()
    assert [u["username"] for u in r["users"]] == ["gr_f2"]


def test_assign_can_clear_personal_limits_so_group_limit_applies(client, auth):
    g = grp(client, auth, "gr_clear", device_limit=4)
    u = mk(client, auth, "gr_c1", device_limit=2)
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_c1"], "target_group_id": g["id"]})
    assert client.get("/api/user/gr_c1", headers=auth).json()["device_limit_effective"] == 2       # personal limit wins
    r = client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_c1"], "target_group_id": g["id"],
                                                               "clear_user_limits": True, "dry_run": True}).json()
    assert r["limits_cleared"] == 1 and client.get("/api/user/gr_c1", headers=auth).json()["device_limit"] == 2
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["gr_c1"], "target_group_id": g["id"], "clear_user_limits": True})
    d = client.get("/api/user/gr_c1", headers=auth).json()
    assert d["device_limit"] is None and d["device_limit_effective"] == 4 and d["device_limit_source"] == "group"
