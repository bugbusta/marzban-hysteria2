"""Regression tests: every case here was broken in 1.12.11.4 (or guards a change made to fix it)."""
import asyncio
import os
import sys
import threading
import time
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_device_limit import mk  # noqa: E402
from test_hysteria2 import (HY_BIN, base_settings, fetch, mk_user, origin, port, running, start_client,  # noqa: E402,F401
                            free_port, wait_for)


def bulk(client, auth, **body):
    return client.post("/api/groups/protocols", headers=auth, json=body)


# ------------------------------------------------------------------ bulk protocols
def test_bulk_change_adds_and_removes_in_one_step(client, auth):
    for n in ("bk1", "bk2"):
        mk(client, auth, n)
    sel = {"usernames": ["bk1", "bk2"]}
    s = client.post("/api/groups/protocols/summary", headers=auth, json=sel).json()
    by = {p["name"]: p for p in s["protocols"]}
    assert s["selected"] == 2 and by["shadowsocks"]["users"] == 2 and by["hysteria2"]["users"] == 0
    assert by["hysteria2"]["available"] and not by["vmess"]["available"]
    plan = bulk(client, auth, **sel, action="change", add=["hysteria2"], remove=["shadowsocks"], dry_run=True).json()
    assert plan["changed"] == 2 and "shadowsocks" in client.get("/api/user/bk1", headers=auth).json()["proxies"]
    assert bulk(client, auth, **sel, action="change", add=["hysteria2"], remove=["shadowsocks"]).json()["changed"] == 2
    assert set(client.get("/api/user/bk1", headers=auth).json()["proxies"]) == {"hysteria2"}


def test_bulk_change_refuses_nonsense(client, auth):
    mk(client, auth, "bk3")
    sel = {"usernames": ["bk3"]}
    assert bulk(client, auth, **sel, action="add", protocols=["vmess"]).status_code == 422        # no inbound: a dead protocol
    assert bulk(client, auth, **sel, action="change").status_code == 422
    assert bulk(client, auth, **sel, action="change", add=["hysteria2"], remove=["hysteria2"]).status_code == 422
    r = bulk(client, auth, **sel, action="change", remove=["shadowsocks"]).json()
    assert r["changed"] == 0 and r["failed"] == 1


def test_bulk_change_is_fast_for_many_users(client, auth):
    from app.db import GetDB
    from app.db.models import Proxy, User
    from app.models.proxy import ProxyTypes, ShadowsocksSettings
    with GetDB() as db:
        for i in range(1500):
            db.add(User(username=f"many{i:04d}", status="active", proxies=[
                Proxy(type=ProxyTypes.Shadowsocks, settings=ShadowsocksSettings().dict(no_obj=True))]))
        db.commit()
    t = time.time()
    r = bulk(client, auth, select_matching=True, search="many", action="add", protocols=["hysteria2"])
    took = time.time() - t
    assert r.status_code == 200 and r.json()["changed"] == 1500, r.text
    print(f"1500 users: {took:.1f}s")
    assert took < 30


# ------------------------------------------------------------------ users stay off
def test_lanes_keep_order_and_survive_errors():
    from app.utils.lanes import Lanes
    lanes, seen, done = Lanes(3), [], threading.Event()
    for i in range(200):
        lanes.submit("same@user", (lambda i: 1 / 0) if i == 50 else seen.append, i)
    lanes.submit("same@user", done.set)
    assert done.wait(5) and seen == [i for i in range(200) if i != 50]


def test_disabled_user_is_never_added_to_the_core(monkeypatch):
    from app.models.user import UserStatus
    from app.xray import operations as ops
    calls = []
    monkeypatch.setattr(ops, "remove_user", lambda u: calls.append("remove"))
    monkeypatch.setattr(ops, "_submit", lambda *a, **k: calls.append("submit"))
    user = SimpleNamespace(id=1, username="x", status=UserStatus.disabled, proxies=[], inbounds={}, excluded_inbounds={})
    ops.update_user(user)
    assert calls == ["remove"]
    calls.clear()
    ops.add_user(user)
    assert "submit" not in calls


def test_reset_does_not_revive_a_disabled_user(client, auth):
    mk(client, auth, "rst1")
    client.put("/api/user/rst1", headers=auth, json={"status": "disabled"})
    assert client.post("/api/user/rst1/reset", headers=auth).json()["status"] == "disabled"


def test_next_plan_without_limit_can_be_activated(client, auth):
    mk(client, auth, "np1", data_limit=1000, next_plan={"data_limit": 0, "expire": 0, "add_remaining_traffic": True, "fire_on_either": True})
    r = client.post("/api/user/np1/active-next", headers=auth)
    assert r.status_code == 200, r.text


def test_failed_login_password_is_not_reported(client, monkeypatch):
    import app.routers.admin as mod
    sent = []
    monkeypatch.setattr(mod.report, "login", lambda *a, **k: sent.append((a, k)))
    client.post("/api/admin/token", data={"username": "admin", "password": "my-real-passw0rd"})
    assert "my-real-passw0rd" not in repr(sent)


# ------------------------------------------------------------------ hysteria
def test_private_networks_are_blocked_by_the_real_server(client, auth, running, origin, tmp_dir, monkeypatch, selfsigned, port):  # noqa: F811
    """With the default setting a VPN user cannot reach services on the server itself (panel, stats API, database)."""
    from app.hysteria2 import service as mod
    mk_user(client, auth, "aclu")
    monkeypatch.setattr(mod, "HYSTERIA2_BLOCK_PRIVATE", True)
    assert client.post("/api/hysteria2/restart", headers=auth).status_code == 200
    proc, hp = start_client(client, auth, "aclu", tmp_dir)
    try:
        with pytest.raises(Exception):
            fetch(hp, origin)
    finally:
        proc.terminate(); proc.wait(5)
    monkeypatch.setattr(mod, "HYSTERIA2_BLOCK_PRIVATE", False)
    assert client.post("/api/hysteria2/restart", headers=auth).status_code == 200
    proc, hp = start_client(client, auth, "aclu", tmp_dir)
    try:
        assert fetch(hp, origin) == 200_000
    finally:
        proc.terminate(); proc.wait(5)


def test_revoking_the_subscription_changes_the_hysteria_password_at_once(client, auth, running):  # noqa: F811
    from app.hysteria2.users import cache
    old = mk_user(client, auth, "rvk").json()["proxies"]["hysteria2"]["password"]
    cache.invalidate()
    new = client.post("/api/user/rvk/revoke_sub", headers=auth).json()["proxies"]["hysteria2"]["password"]
    assert new != old


def test_traffic_is_kept_when_an_instance_is_stopped(client, auth, running, origin, tmp_dir):  # noqa: F811
    mk_user(client, auth, "acct")
    proc, hp = start_client(client, auth, "acct", tmp_dir)
    try:
        fetch(hp, origin)
        assert client.post("/api/hysteria2/restart", headers=auth).status_code == 200
    finally:
        proc.terminate(); proc.wait(5)
    client.post("/api/hysteria2/sync", headers=auth)
    assert client.get("/api/user/acct", headers=auth).json()["used_traffic"] >= 200_000


# ------------------------------------------------------------------ requests
def test_client_that_never_finishes_its_request_does_not_block_others(monkeypatch):
    from app.utils import admission
    monkeypatch.setattr(admission, "BODY_TIMEOUT", 0.2)

    async def app(scope, receive, send):
        await receive()
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def main():
        gate, seen = admission.Admission(app, ("/api/",), slots=1, max_wait=0.1), []

        async def stuck():
            await asyncio.sleep(60)

        async def send(m):
            if m["type"] == "http.response.start":
                seen.append(m["status"])
        slow = asyncio.create_task(gate({"type": "http", "path": "/api/x", "method": "POST"}, stuck, send))
        await asyncio.sleep(0.05)

        async def body():
            return {"type": "http.request", "body": b"{}", "more_body": False}
        await gate({"type": "http", "path": "/api/y", "method": "POST"}, body, send)
        await slow
        return seen
    assert asyncio.run(main()) == [200, 408]


# ------------------------------------------------------------------ system tab
def test_system_health_and_upkeep(client, auth):
    d = client.get("/api/system/health", headers=auth).json()
    assert d["machine"]["mem_total"] > 0 and isinstance(d["history"], list)
    r = client.post("/api/system/actions/backup-db", headers=auth)
    assert r.status_code == 200, r.text
    import sqlite3
    from app.utils import health
    path = os.path.join(health.backup_dir(), r.json()["name"])
    assert oct(os.stat(path).st_mode & 0o777) == "0o600"
    con = sqlite3.connect(path)
    assert con.execute("select count(*) from users").fetchone()[0] >= 0
    con.close()
    assert client.post("/api/system/actions/compact-db", headers=auth).status_code == 200
    assert client.post("/api/system/actions/free-memory", headers=auth).status_code == 200
    assert client.post("/api/system/actions/rm-rf", headers=auth).status_code == 422
    assert client.post("/api/system/actions/backup-db").status_code == 401


def test_upkeep_stops_when_the_disk_is_full(client, auth, monkeypatch):
    from app.utils import health
    monkeypatch.setattr(health.shutil, "disk_usage", lambda p: SimpleNamespace(total=1, used=1, free=0))
    r = client.post("/api/system/actions/compact-db", headers=auth)
    assert r.status_code == 409 and "space" in r.text


# ------------------------------------------------------------------ old links keep working
def _hosts(*rows):
    from app.hysteria2.schema import Hysteria2Settings
    return Hysteria2Settings.model_validate({"enabled": True, "hosts_managed": True, "hosts": [
        {"id": f"h{i}", "remark": "x", "address": a, "port": p, "pin_sha256": pin, "auto_acme": acme}
        for i, (a, p, pin, acme) in enumerate(rows)]})


def test_adding_a_host_does_not_replace_the_pinned_certificate_of_existing_links():
    from app.hysteria2.provision import needs_provisioning
    old = _hosts(("a.example.com", 8443, "aa" * 32, False))
    assert needs_provisioning(old, _hosts(("a.example.com", 8443, "aa" * 32, False), ("b.example.com", 8443, "", False))) == []
    assert needs_provisioning(old, _hosts(("a.example.com", 8443, "aa" * 32, False), ("b.example.com", 9443, "", False))) == [9443]
    assert needs_provisioning(_hosts(), old) == [8443]


def test_reality_public_key_is_derived_with_old_and_new_xray(monkeypatch):
    import app.xray as xray
    mod = sys.modules[type(xray.core).__module__]
    for out in (b"Private key: PRV\nPublic key: PUB\n", b"PrivateKey: PRV\nPassword: PUB\nHash32: H\n",
                b"PrivateKey: PRV\nPassword (PublicKey): PUB\nHash32: H\n"):
        monkeypatch.setattr(mod.subprocess, "check_output", lambda *a, _o=out, **k: _o)
        assert xray.core.get_x25519("PRV") == {"private_key": "PRV", "public_key": "PUB"}


def test_reality_with_the_installed_binary():
    from app import xray
    key = xray.core.get_x25519()
    assert xray.core.get_x25519(key["private_key"]) == key


def test_underscore_in_a_search_is_not_a_wildcard(client, auth):
    """"select all matching" uses the same filter: a search for ali_1 must not also change alix1."""
    mk(client, auth, "wild_1"); mk(client, auth, "wildx1")
    names = [u["username"] for u in client.get("/api/users?search=wild_1", headers=auth).json()["users"]]
    assert names == ["wild_1"]
    r = bulk(client, auth, select_matching=True, search="wild_1", action="add", protocols=["hysteria2"], dry_run=True).json()
    assert r["selected"] == 1


def test_xhttp_links_carry_only_changed_extras_and_no_plus_signs():
    from urllib.parse import parse_qs, urlsplit
    from app.subscription.v2ray import V2rayShareLink
    common = dict(remark="a", address="h", port=443, net="xhttp", path="/a b", tls="reality")
    for link in (V2rayShareLink.vless(id="x", **common), V2rayShareLink.trojan(password="x", **common)):
        assert "extra=" not in link and "+" not in link and parse_qs(urlsplit(link).query)["path"] == ["/a b"]
    link = V2rayShareLink.vless(id="x", x_padding_bytes="1-5", xmux={"maxConcurrency": "8"}, **common)
    assert parse_qs(urlsplit(link).query)["extra"] == ['{"xPaddingBytes":"1-5","xmux":{"maxConcurrency":"8"}}']
