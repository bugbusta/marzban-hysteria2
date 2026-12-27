"""Bot feature "send an IP, hosts follow": list + change only the address of chosen hosts."""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _make_host(remark):
    from app import xray
    from app.db import GetDB
    from app.db.models import ProxyHost, ProxyInbound
    tag = next(iter(xray.config.inbounds_by_tag), None)
    if tag is None:
        pytest.skip("no inbound in the test xray config")
    with GetDB() as db:
        inb = db.query(ProxyInbound).filter(ProxyInbound.tag == tag).first() or ProxyInbound(tag=tag)
        db.add(inb)
        h = ProxyHost(remark=remark, address="1.1.1.1", inbound=inb)
        db.add(h)
        db.commit()
        return h.id


def test_list_and_change_address_only(client, auth):
    hid = _make_host("ip-test")
    r = client.get("/api/google-api/hosts", headers=auth)
    assert r.status_code == 200
    keys = {h["key"]: h for h in r.json()["hosts"]}
    assert f"x:{hid}" in keys and keys[f"x:{hid}"]["address"] == "1.1.1.1"
    r = client.post("/api/google-api/hosts/address", headers=auth, json={"keys": [f"x:{hid}", "x:999999"], "address": "8.8.4.4"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["changed"] == [f"x:{hid}"] and d["failed"][0]["key"] == "x:999999"
    again = client.post("/api/google-api/hosts/address", headers=auth, json={"keys": [f"x:{hid}"], "address": "8.8.4.4"}).json()
    assert again["same"] == [f"x:{hid}"] and not again["changed"]
    after = {h["key"]: h for h in client.get("/api/google-api/hosts", headers=auth).json()["hosts"]}
    assert after[f"x:{hid}"]["address"] == "8.8.4.4" and after[f"x:{hid}"]["remark"] == "ip-test"


@pytest.mark.parametrize("bad", ["", "not an ip", "999.1.1.1", "a_b.com", "http://x.com"])
def test_bad_address_rejected(client, auth, bad):
    r = client.post("/api/google-api/hosts/address", headers=auth, json={"keys": ["x:1"], "address": bad})
    assert r.status_code == 422


def test_requires_login(client):
    assert client.get("/api/google-api/hosts").status_code == 401
