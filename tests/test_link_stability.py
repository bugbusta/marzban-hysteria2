"""A user's subscription link must not change by itself: only 'revoke subscription' or deleting the user ends/changes it."""
import time


def _mk(client, auth, name):
    r = client.post("/api/user", headers=auth, json={"username": name, "proxies": {"shadowsocks": {}}, "inbounds": {}})
    assert r.status_code == 200, r.text
    return r.json()


def test_link_is_stable_across_requests_and_edits(client, auth):
    u = _mk(client, auth, "linkstable1")
    first = u["subscription_url"]
    time.sleep(1.2)
    again = client.get("/api/user/linkstable1", headers=auth).json()["subscription_url"]
    assert again == first
    # editing / disabling / re-enabling does not touch the link
    for body in ({"status": "disabled"}, {"status": "active"}, {"data_limit": 5 * 1024 ** 3}, {"expire": int(time.time()) + 86400}):
        assert client.put("/api/user/linkstable1", headers=auth, json=body).status_code == 200
    time.sleep(1.1)
    assert client.get("/api/user/linkstable1", headers=auth).json()["subscription_url"] == first
    assert client.get("/api/users?search=linkstable1", headers=auth).json()["users"][0]["subscription_url"] == first


def test_link_survives_rename_and_old_tokens_still_work(client, auth):
    u = _mk(client, auth, "linkstable2")
    link = u["subscription_url"]
    tok = link.split("/sub/")[1].rstrip("/")
    assert client.get(f"/sub/{tok}", headers={"user-agent": "v2rayN/6"}).status_code == 200
    r = client.put("/api/user/linkstable2/rename", headers=auth, json={"username": "linkstable2b"})
    assert r.status_code == 200, r.text
    assert client.get(f"/sub/{tok}", headers={"user-agent": "v2rayN/6"}).status_code == 200   # same link, new name


def test_revoke_changes_the_link_and_kills_the_old_one(client, auth):
    u = _mk(client, auth, "linkstable3")
    old = u["subscription_url"]
    otok = old.split("/sub/")[1].rstrip("/")
    time.sleep(1.1)
    new = client.post("/api/user/linkstable3/revoke_sub", headers=auth).json()["subscription_url"]
    assert new != old
    assert client.get(f"/sub/{otok}", headers={"user-agent": "v2rayN/6"}).status_code == 404
    ntok = new.split("/sub/")[1].rstrip("/")
    assert client.get(f"/sub/{ntok}", headers={"user-agent": "v2rayN/6"}).status_code == 200
    time.sleep(1.1)
    assert client.get("/api/user/linkstable3", headers=auth).json()["subscription_url"] == new
