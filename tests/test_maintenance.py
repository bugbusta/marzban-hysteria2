import json
import os

import pytest
from fastapi.testclient import TestClient

import tuning
from app.routers import maintenance


@pytest.fixture()
def client(tmp_path, monkeypatch):
    for name in ("UPDATE_DIR", "REQUEST", "STATE", "TUNE_STATE", "LOG"):
        pass
    d = tmp_path / "update"
    d.mkdir()
    monkeypatch.setattr(maintenance, "UPDATE_DIR", str(d))
    monkeypatch.setattr(maintenance, "REQUEST", str(d / "request"))
    monkeypatch.setattr(maintenance, "STATE", str(d / "state.json"))
    monkeypatch.setattr(maintenance, "TUNE_STATE", str(d / "tune.json"))
    monkeypatch.setattr(maintenance, "LOG", str(d / "update.log"))
    monkeypatch.setattr(tuning, "SETTINGS_FILE", str(tmp_path / "tuning.json"))
    monkeypatch.setitem(maintenance._last, "t", 0.0)
    from main import app
    c = TestClient(app)
    r = c.post("/api/admin/token", data={"username": "admin", "password": "admin12345"})
    c.headers["Authorization"] = "Bearer " + r.json()["access_token"]
    c.d = d
    return c


def test_requires_sudo():
    from main import app
    assert TestClient(app).get("/api/system/tuning").status_code == 401


def test_tuning_modes_roundtrip(client):
    r = client.get("/api/system/tuning").json()
    assert r["mode"] == "auto" and r["effective"] in ("low", "medium", "full")
    caches = {}
    for m in ("low", "medium", "full"):
        j = client.put("/api/system/tuning", json={"mode": m}).json()
        assert j["mode"] == m and j["effective"] == m
        caches[m] = j["sqlite"]["cache_kib"]
        assert json.load(open(tuning.SETTINGS_FILE))["mode"] == m
    assert caches["low"] < caches["medium"] < caches["full"]
    assert client.put("/api/system/tuning", json={"mode": "turbo"}).status_code == 422


def test_host_tuning_needs_helper_and_queues_validated_line(client):
    assert client.post("/api/system/tuning/host", json={"profile": "full"}).status_code == 503
    (client.d / "helper").write_text("x")
    r = client.post("/api/system/tuning/host", json={"profile": "full", "udp": False, "ipv6_off": True})
    assert r.status_code == 200
    assert (client.d / "request").read_text().strip() == "tune full udp=off ipv6=off"
    assert client.post("/api/system/tuning/host", json={"profile": "low"}).status_code == 409  # previous still pending
    assert client.post("/api/system/tuning/host", json={"profile": "x; rm -rf /"}).status_code == 422


def test_update_repo_validation(client):
    (client.d / "helper").write_text("x")
    for bad in ("../x", "a b/c", "a/b/c", "https://evil.example/a/b", "a/b;rm"):
        assert client.put("/api/system/update/repo", json={"repo": bad}).status_code == 422, bad
        assert not (client.d / "request").exists()
    r = client.put("/api/system/update/repo", json={"repo": "https://github.com/acme/panel.git", "channel": "branch", "branch": "dev", "auto": False})
    assert r.json()["repo"] == "acme/panel"
    assert (client.d / "request").read_text().strip() == "set-repo acme/panel channel=branch branch=dev auto=off"


def test_update_endpoints(client):
    st = client.get("/api/system/update").json()
    assert st["helper_installed"] is False and "running_version" in st
    assert client.post("/api/system/update/check").status_code == 503
    (client.d / "helper").write_text("x")
    (client.d / "state.json").write_text(json.dumps({"status": "updating"}))
    assert client.post("/api/system/update/apply").status_code == 409
    (client.d / "state.json").write_text(json.dumps({"status": "idle", "update_available": True, "latest": "2.0.0"}))
    assert client.post("/api/system/update/apply").status_code == 200
    assert (client.d / "request").read_text().strip() == "apply"
    (client.d / "update.log").write_text("a\nb\nc\n")
    assert client.get("/api/system/update/log?lines=2").json()["lines"] == ["b", "c"]


def test_doctor_endpoint(client):
    j = client.get("/api/system/doctor").json()
    assert j["status"] in ("ok", "warn", "fail") and any(c["name"] == "database" for c in j["checks"])


def test_unpicked_request_does_not_block_for_ever(tmp_path, monkeypatch):
    from app.routers import maintenance as m
    req = tmp_path / "request"
    monkeypatch.setattr(m, "REQUEST", str(req))
    assert not m._pending()
    req.write_text("check\n")
    assert m._pending()
    old = m.time.time() - m.STALE_REQUEST - 5
    os.utime(req, (old, old))
    assert not m._pending()
