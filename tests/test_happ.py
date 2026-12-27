"""Happ in the subscription (Provider ID, directive lines, per-group text), personalised headers, live online counter,
panel health. Everything goes through the real API and the real subscription endpoint."""
import base64
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_device_limit import mk  # noqa: E402


def sub_body(client, u, ua="Happ/1.0.0", path=""):
    r = client.get(u["subscription_url"].replace("http://testserver", "") + path, headers={"user-agent": ua})
    assert r.status_code == 200, r.text
    raw = r.text.strip()
    if "://" not in raw.split("\n")[0] and not raw.startswith("#"):
        raw = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode()
    return raw.splitlines(), r.headers


@pytest.fixture(autouse=True)
def _reset(client, auth):
    yield
    client.put("/api/happ", headers=auth, json={"enabled": True, "provider_id": None, "directives": None})
    client.put("/api/groups/branding/global", headers=auth, json={})


def put_happ(client, auth, **kw):
    r = client.put("/api/happ", headers=auth, json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def test_without_provider_id_subscription_is_untouched(client, auth):
    put_happ(client, auth, provider_id=None)
    u = mk(client, auth, "happ_none")
    lines, _ = sub_body(client, u)
    assert not any(x.startswith("#") for x in lines)


def test_provider_id_and_default_directives_come_first(client, auth):
    out = put_happ(client, auth, provider_id="abc-123_XYZ")
    assert out["effective"]["active"] and out["effective"]["source"] == "panel"
    u = mk(client, auth, "happ_on")
    lines, _ = sub_body(client, u)
    assert lines[0] == "#providerid abc-123_XYZ"
    assert "#ping-type: proxy-head" in lines
    first_link = next(i for i, x in enumerate(lines) if "://" in x and not x.startswith("#"))
    assert all(x.startswith("#") for x in lines[:first_link])           # the links follow the comment block, unchanged
    # explicit client type URL carries the lines too
    lines2, _ = sub_body(client, u, ua="x", path="/v2ray")
    assert lines2[0] == "#providerid abc-123_XYZ"


def test_other_formats_are_not_touched(client, auth):
    put_happ(client, auth, provider_id="abc-123")
    u = mk(client, auth, "happ_fmt")
    r = client.get(u["subscription_url"].replace("http://testserver", "") + "/clash-meta", headers={"user-agent": "x"})
    assert r.status_code == 200 and "providerid" not in r.text


def test_invalid_provider_id_and_lines_are_rejected(client, auth):
    assert client.put("/api/happ", headers=auth, json={"provider_id": "a b"}).status_code == 422
    assert client.put("/api/happ", headers=auth, json={"provider_id": "abc"}).status_code == 422       # too short
    assert client.put("/api/happ", headers=auth, json={"provider_id": "abcd", "directives": "ping-type: x"}).status_code == 422


def test_custom_directives_and_off_switch(client, auth):
    put_happ(client, auth, provider_id="abcd", directives="#one: 1\n\n#providerid evil\n#two: 2")
    u = mk(client, auth, "happ_custom")
    lines, _ = sub_body(client, u)
    assert lines[:3] == ["#providerid abcd", "#one: 1", "#two: 2"]       # a hand-written #providerid line never doubles it
    put_happ(client, auth, provider_id="abcd", enabled=False)
    lines, _ = sub_body(client, u)
    assert not any(x.startswith("#") for x in lines)


def test_group_override_inherit_and_hide(client, auth):
    put_happ(client, auth, provider_id="abcd", directives="#global: 1")
    g1 = client.post("/api/groups", headers=auth, json={"name": "happ_g1", "branding": {"happ_lines": "#only-here: 7"}}).json()
    g2 = client.post("/api/groups", headers=auth, json={"name": "happ_g2", "branding": {"happ_lines": ""}}).json()
    g3 = client.post("/api/groups", headers=auth, json={"name": "happ_g3"}).json()
    for i, g in enumerate((g1, g2, g3)):
        mk(client, auth, f"happ_gu{i}")
        client.post("/api/groups/assign", headers=auth, json={"usernames": [f"happ_gu{i}"], "target_group_id": g["id"]})
    got = []
    for i in range(3):
        u = client.get(f"/api/user/happ_gu{i}", headers=auth).json()
        lines, _ = sub_body(client, u)
        got.append([x for x in lines if x.startswith("#")])
    assert got[0] == ["#providerid abcd", "#only-here: 7"]
    assert got[1] == ["#providerid abcd"]                   # "" = this group gets no extra directives, the ID stays
    assert got[2] == ["#providerid abcd", "#global: 1"]     # not set = inherits the global lines
    assert client.post("/api/groups", headers=auth, json={"name": "happ_bad", "branding": {"happ_lines": "no hash"}}).status_code == 422


def test_group_texts_are_personalised_and_multiline(client, auth):
    """The panel can produce the Happ header of the screenshot: title, multi-line announcement, support link, interval."""
    announce = "📢 Kanal: @INFINITE\n🌐 Hos geldiniz!\n\n★ {USERNAME} / {GROUP} / {DAYS_LEFT}"
    g = client.post("/api/groups", headers=auth, json={"name": "happ_txt", "branding": {
        "title": "INFINITE VPNS · {GROUP}", "announce": announce, "support_url": "https://t.me/Mergenoff",
        "update_interval": 1}}).json()
    mk(client, auth, "happ_txt_u")
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["happ_txt_u"], "target_group_id": g["id"]})
    u = client.get("/api/user/happ_txt_u", headers=auth).json()
    _, h = sub_body(client, u)
    dec = lambda v: base64.b64decode(v.split("base64:", 1)[1]).decode()
    assert dec(h["profile-title"]) == "INFINITE VPNS · happ_txt"
    ann = dec(h["announce"])
    assert ann.startswith("📢 Kanal: @INFINITE\n🌐 Hos geldiniz!\n\n★ happ_txt_u / happ_txt / ")
    assert "{" not in ann
    assert h["support-url"] == "https://t.me/Mergenoff" and h["profile-update-interval"] == "1"
    assert "total=0" in h["subscription-userinfo"]                  # unlimited traffic is shown as 0B/∞ by Happ


def test_unknown_placeholder_is_left_alone():
    from app.subscription import happ
    assert happ.personalize("hi {USERNAME} {NOPE} {x}", {"USERNAME": "bob"}) == "hi bob {NOPE} {x}"
    assert happ.personalize("", {}) == "" and happ.personalize("plain", {}) == "plain"


def test_preview_endpoint(client, auth):
    put_happ(client, auth, provider_id="abcd")
    r = client.get("/api/happ/preview", headers=auth, params={"username": "happ_txt_u"})
    assert r.status_code == 200 and r.json()["lines"][0] == "#providerid abcd"
    assert client.get("/api/happ/preview", headers=auth, params={"username": "nobody_xx"}).status_code == 404


def test_json_for_happ_is_untouched_unless_force_links(client, auth, monkeypatch):
    """The config format a client receives never changes by itself: Provider ID alone must not turn JSON configs
    (fragment / noise) into plain links."""
    import app.routers.subscription as s
    monkeypatch.setattr(s, "USE_CUSTOM_JSON_FOR_HAPP", True)
    put_happ(client, auth, provider_id="abcd")
    u = mk(client, auth, "happ_json")
    r = client.get(u["subscription_url"].replace("http://testserver", ""), headers={"user-agent": "Happ/2.0.0"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    put_happ(client, auth, provider_id="abcd", force_links=True)
    lines, _ = sub_body(client, u, ua="Happ/2.0.0")
    assert lines[0] == "#providerid abcd"


def test_links_are_identical_with_and_without_happ(client, auth):
    """Happ only adds comment lines in front: every config line is byte-for-byte the same."""
    u = mk(client, auth, "happ_same")
    put_happ(client, auth, provider_id=None)
    plain, _ = sub_body(client, u)
    put_happ(client, auth, provider_id="abcd")
    with_happ, _ = sub_body(client, u)
    assert [x for x in with_happ if not x.startswith("#")] == plain and plain


def test_web_page_url_is_the_info_button(client, auth):
    g = client.post("/api/groups", headers=auth, json={"name": "happ_web", "branding": {"web_page_url": "https://example.com/me"}}).json()
    mk(client, auth, "happ_web_u")
    client.post("/api/groups/assign", headers=auth, json={"usernames": ["happ_web_u"], "target_group_id": g["id"]})
    u = client.get("/api/user/happ_web_u", headers=auth).json()
    _, h = sub_body(client, u)
    assert h["profile-web-page-url"] == "https://example.com/me"
    assert client.post("/api/groups", headers=auth, json={"name": "happ_web2", "branding": {"web_page_url": "ftp://x"}}).status_code == 422


# ---------------------------------------------------------------- live online counter
def test_online_now_counts_only_recent_traffic(client, auth):
    from app.db import GetDB
    from app.db.models import User
    from app.utils import livestats
    for n in ("on_a", "on_b", "on_c"):
        mk(client, auth, n)
    with GetDB() as db:
        now = datetime.utcnow()
        db.query(User).filter(User.username == "on_a").update({"online_at": now - timedelta(seconds=5)})
        db.query(User).filter(User.username == "on_b").update({"online_at": now - timedelta(hours=3)})
        db.query(User).filter(User.username == "on_c").update({"online_at": None})
        db.commit()
    s = client.get("/api/system", headers=auth).json()
    assert s["online_now"] >= 1
    assert s["online_users"] >= 2                               # the old 24 h figure still counts the 3-hours-ago user
    assert s["online_users"] > s["online_now"] or s["online_now"] == s["online_users"]
    assert s["online_window_seconds"] >= 30
    with GetDB() as db:
        a = livestats.online_now(db)["online_now"]
        db.query(User).filter(User.username == "on_a").update({"online_at": datetime.utcnow() - timedelta(minutes=10)})
        db.commit()
        assert livestats.online_now(db)["online_now"] == a - 1


def test_system_stats_counts_match_status_breakdown(client, auth):
    s = client.get("/api/system", headers=auth).json()
    total = s["users_active"] + s["users_disabled"] + s["users_on_hold"] + s["users_expired"] + s["users_limited"]
    assert s["total_user"] == total and 0 <= s["cpu_usage"] <= 100


def test_system_stats_single_flight_cache():
    import threading
    from app.utils.livestats import Ttl
    c, calls = Ttl(5.0), []
    def slow():
        calls.append(1)
        import time; time.sleep(0.2)
        return len(calls)
    out = []
    ts = [threading.Thread(target=lambda: out.append(c.get("k", slow))) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(calls) == 1 and set(out) == {1}


# ---------------------------------------------------------------- panel health
def test_health_endpoint_reports_and_is_sudo_only(client, auth):
    client.get("/api/system", headers=auth)
    r = client.get("/api/system/health", headers=auth)
    assert r.status_code == 200, r.text
    h = r.json()
    assert h["process"]["rss"] > 0 and h["database"]["ping_ms"] is not None and h["database"]["error"] is None
    assert h["requests"]["api"]["count"] >= 1 and h["requests"]["api"]["p95_ms"] >= 0
    assert h["findings"] and h["findings"][0]["level"] in ("ok", "warn", "bad")
    assert client.get("/api/system/health").status_code == 401


def test_findings_flag_slow_and_failing_things():
    from app.utils import health
    base = {"requests": {"api": {"count": 50, "p95_ms": 2400, "errors_5xx": 0}, "subscription": {"count": 0, "p95_ms": 0, "errors_5xx": 4}},
            "database": {"error": None, "ping_ms": 3, "wal": 0}, "scheduler": {"late": 2, "jobs": [{"id": "x", "errors": 5, "last_error": "boom"}]},
            "disk": {"total": 100, "free": 5}}
    keys = {(f["level"], f["key"]) for f in health.findings(base)}
    assert {("bad", "api_slow"), ("warn", "errors_5xx"), ("warn", "jobs_late"), ("warn", "jobs_failing"), ("bad", "disk_low")} <= keys
    base["requests"]["api"]["p95_ms"] = 20
    base["requests"]["subscription"]["errors_5xx"] = 0
    base["scheduler"] = {"late": 0, "jobs": []}
    base["disk"] = {"total": 100, "free": 90}
    assert health.findings(base) == [{"level": "ok", "key": "all_good"}]


def test_watchdog_resets_a_dead_database_pool(monkeypatch):
    from app.db import base
    from app.utils import health
    calls = {"dispose": 0}
    monkeypatch.setattr(base.engine, "connect", lambda: (_ for _ in ()).throw(RuntimeError("gone")))
    monkeypatch.setattr(base.engine, "dispose", lambda *a, **k: calls.__setitem__("dispose", calls["dispose"] + 1))
    health._state["db_failures"] = 0
    for _ in range(3):
        health.watchdog_tick()
    assert calls["dispose"] == 1 and health.watchdog_state()["db_resets"] >= 1


def test_cli_happ_commands(client, auth):
    from typer.testing import CliRunner
    import cli.happ as cli_happ
    r = CliRunner().invoke(cli_happ.app, ["id", "NEW-ID_1"])
    assert r.exit_code == 0, r.output
    assert client.get("/api/happ", headers=auth).json()["effective"]["provider_id"] == "NEW-ID_1"
    assert CliRunner().invoke(cli_happ.app, ["id", "bad id"]).exit_code == 1
    assert "NEW-ID_1" in CliRunner().invoke(cli_happ.app, ["show"]).output


def test_bulk_look_for_selected_and_matching_users(client, auth):
    """Selection-bar Happ dialog: a personal look beats the group's, inherit (null) removes it, reset clears all."""
    put_happ(client, auth, provider_id="abcd", directives="#global: 1")
    g = client.post("/api/groups", headers=auth, json={"name": "happ_bk", "branding": {
        "title": "GROUP {USERNAME}", "support_url": "https://t.me/group"}}).json()
    names = [f"happ_bk{i}" for i in range(3)]
    for n in names:
        mk(client, auth, n)
    client.post("/api/groups/assign", headers=auth, json={"usernames": names, "target_group_id": g["id"]})
    dec = lambda v: base64.b64decode(v.split("base64:", 1)[1]).decode()

    def view(n):
        return sub_body(client, client.get(f"/api/user/{n}", headers=auth).json())

    r = client.post("/api/happ/bulk", headers=auth, json={"usernames": names[:2], "dry_run": True,
                                                          "look": {"title": "x"}})
    assert r.json() == {"matched": 2, "fields": ["title"], "reset_all": False, "dry_run": True}
    assert client.post("/api/happ/bulk", headers=auth, json={"usernames": names[:2]}).status_code == 422
    assert client.post("/api/happ/bulk", headers=auth, json={"look": {"title": "x"}}).status_code == 422

    r = client.post("/api/happ/bulk", headers=auth, json={"usernames": names[:2], "look": {
        "title": "VIP {USERNAME} 💎", "announce": "📢 Hi\n🌐 {DAYS_LEFT}", "happ_lines": "#mine: 1", "support_url": ""}})
    assert r.status_code == 200 and r.json()["changed"] == 2
    lines, h = view(names[0])
    assert dec(h["profile-title"]) == "VIP happ_bk0 💎"
    assert dec(h["announce"]).startswith("📢 Hi\n🌐 ")
    assert "support-url" not in h                                     # "" hides what the group would show
    assert [x for x in lines if x.startswith("#")] == ["#providerid abcd", "#mine: 1"]
    lines, h = view(names[2])                                          # not selected: the group look is unchanged
    assert dec(h["profile-title"]) == "GROUP happ_bk2" and h["support-url"] == "https://t.me/group"

    # null = go back to the group's value for that one field only
    client.post("/api/happ/bulk", headers=auth, json={"usernames": [names[0]], "look": {"support_url": None}})
    _, h = view(names[0])
    assert h["support-url"] == "https://t.me/group" and dec(h["profile-title"]).startswith("VIP")

    # everything matching a filter (group) + full reset
    r = client.post("/api/happ/bulk", headers=auth, json={"select_matching": True, "group_id": g["id"], "reset_all": True})
    assert r.json()["matched"] == 3
    _, h = view(names[1])
    assert dec(h["profile-title"]) == "GROUP happ_bk1"
    assert client.post("/api/happ/bulk", headers=auth, json={"usernames": ["happ_bk0"], "look": {"title": "a"}}).json()["changed"] == 1
    # a user without any group can carry a personal look too
    mk(client, auth, "happ_bk_solo")
    client.post("/api/happ/bulk", headers=auth, json={"usernames": ["happ_bk_solo"], "look": {"title": "Solo {USERNAME}"}})
    _, h = view("happ_bk_solo")
    assert dec(h["profile-title"]) == "Solo happ_bk_solo"
