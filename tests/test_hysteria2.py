"""End-to-end tests for the Hysteria 2 integration.

They drive the real FastAPI app + SQLite DB and the real ``hysteria`` binary (server *and* client)
over loopback, so authentication, traffic accounting, kick and rollback are exercised for real.
"""
import re
import http.server
import json
import os
import socket
import subprocess
import threading
import time

import pytest
import requests
import yaml

from app.hysteria2.users import identity_of
from tests.conftest import HY_BIN, free_port

pytestmark = pytest.mark.skipif(not os.path.isfile(HY_BIN), reason="hysteria binary not installed")


def wait_for(cond, timeout=20, step=0.2):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False


def udp_bound(svc, port):
    inst = svc.instances.get(port)
    return bool(inst and inst.pid() and inst._udp_bound(inst.pid()))


def config_without_stats_port(svc, port):
    cfg = yaml.safe_load(open(config_path(svc, port)))
    cfg["trafficStats"].pop("listen")          # a fresh loopback port is picked at every start
    return cfg


def config_path(svc, port):
    return svc.instances[port].config_path


def base_settings(selfsigned, port, **over):
    s = {
        "enabled": True,
        "network": {"udp_port": port, "ip_mode": "ipv4", "bind_address": "127.0.0.1",
                    "public_hostname": "127.0.0.1"},
        "tls": {"mode": "self_signed", "sni": "localhost", "cert_path": selfsigned["cert_path"],
                "key_path": selfsigned["key_path"], "pin_sha256": selfsigned["pin_sha256"]},
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(s.get(k), dict):
            s[k].update(v)
        else:
            s[k] = v
    return s


@pytest.fixture(scope="module")
def port():
    return free_port()


# ------------------------------------------------------------------ binary / schema / validation
def test_binary_detection(client, auth):
    r = client.get("/api/hysteria2/settings", headers=auth)
    assert r.status_code == 200
    b = r.json()["capabilities"]
    assert b["installed"] is True and b["version"].startswith("v2.")
    assert "gecko" in b["capabilities"] and "salamander" in b["capabilities"]


def test_endpoints_require_sudo_admin(client):
    for path in ("/api/hysteria2/status", "/api/hysteria2/settings", "/api/hysteria2/diagnostics"):
        assert client.get(path).status_code == 401


@pytest.mark.parametrize("patch,msg", [
    ({"network": {"udp_port": 70000}}, "udp_port"),
    ({"network": {"udp_port": 0}}, "udp_port"),
    ({"network": {"bind_address": "not-an-ip"}}, "bind_address"),
    ({"network": {"public_hostname": "bad host!"}}, "hostname"),
    ({"bandwidth": {"up": "fast"}}, "bandwidth"),
    ({"bandwidth": {"up": "1.5 gbps"}}, "bandwidth"),
    ({"obfs": {"type": "salamander", "password": "x"}}, "obfuscation password"),
    ({"masquerade": {"type": "proxy", "proxy_url": "ftp://x"}}, "proxy"),
    ({"tls": {"mode": "manual", "cert_path": "", "key_path": ""}}, "cert_path"),
    ({"resolver": {"type": "udp", "addr": ""}}, "resolver"),
    ({"sniff": {"udp_ports": "abc"}}, "ports"),
    ({"unknown_option": True}, "unknown_option"),
])
def test_settings_validation_rejects_bad_input(client, auth, selfsigned, port, patch, msg):
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port, **patch))
    assert r.status_code == 422, r.text
    assert msg.lower() in json.dumps(r.json()).lower()


def test_binary_rejects_what_schema_allows_and_nothing_changes(client, auth, selfsigned, port):
    # 100 kbps passes the regex but hysteria refuses < 65536 B/s: caught by the trial run, nothing applied
    r = client.put("/api/hysteria2/settings", headers=auth,
                   json=base_settings(selfsigned, port, bandwidth={"up": "100 bps", "down": "100 bps"}))
    assert r.status_code == 422 and "rejected" in r.json()["detail"].lower()
    assert client.get("/api/hysteria2/settings", headers=auth).json()["settings"]["enabled"] is False


def test_without_public_address_nothing_is_started(client, auth, selfsigned, port):
    s = base_settings(selfsigned, port)
    s["network"]["public_hostname"] = ""
    r = client.put("/api/hysteria2/settings", headers=auth, json=s)
    assert r.status_code == 200 and r.json()["status"]["hosts_active"] == 0 and not r.json()["status"]["running"]


# ------------------------------------------------------------------ lifecycle
def test_start_applies_custom_port_to_real_config(client, auth, svc, selfsigned, port):
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port))
    assert r.status_code == 200, r.text
    st = r.json()["status"]
    assert st["running"] and st["healthy"] and st["pid"]
    cfg = yaml.safe_load(open(config_path(svc, port)))
    assert cfg["listen"] == f"127.0.0.1:{port}"          # not 443, not hardcoded: the real file
    assert cfg["auth"]["type"] == "http"
    assert cfg["trafficStats"]["listen"].startswith("127.0.0.1:")  # loopback only
    assert len(cfg["trafficStats"]["secret"]) >= 32
    assert oct(os.stat(config_path(svc, port)).st_mode & 0o777) == "0o600"
    # the UDP socket really belongs to our hysteria pid
    assert udp_bound(svc, port)


def test_stats_api_is_authenticated_and_loopback(svc):
    stats_port = next(iter(svc.instances.values())).stats_port
    assert requests.get(f"http://127.0.0.1:{stats_port}/traffic", timeout=3).status_code == 401
    # not reachable on a non-loopback interface address
    for _addr, p, _ in __import__("app.hysteria2.procnet", fromlist=["x"]).listeners("tcp"):
        if p == stats_port:
            assert _addr in ("127.0.0.1",)


def test_pid_verification_and_restart(client, auth, svc):
    old = svc.pid()
    inst = next(iter(svc.instances.values()))
    info = inst._read_pidfile()
    assert inst._verify_pid(info)
    assert not inst._verify_pid({**info, "start_ticks": info["start_ticks"] + 1})  # recycled-PID protection
    r = client.post("/api/hysteria2/restart", headers=auth)
    assert r.status_code == 200 and r.json()["running"]
    assert r.json()["pid"] != old


def test_config_preview_masks_secrets(client, auth, svc):
    y = client.get("/api/hysteria2/config/preview", headers=auth).json()["instances"][0]["yaml"]
    from app.hysteria2 import store
    assert store.secrets_store()["stats_secret"] not in y
    assert store.secrets_store()["auth_token"] not in y


def test_watchdog_recovers_killed_process(svc):
    svc.watchdog()                 # the very first round also applies a one-time setting, which restarts the process on purpose
    pid = svc.pid()
    os.kill(pid, 9)
    assert wait_for(lambda: not svc.is_running(), 5)
    svc._next_retry = 0
    svc.watchdog()
    assert svc.is_running() and svc.pid() != pid
    from app.doctor import recent_recoveries
    from app.hysteria2 import store
    n, last = recent_recoveries(store.load_state())
    assert n >= 1 and "signal 9" in last["cause"]
    assert recent_recoveries({"restarts": 5, "recoveries": [{**last, "at": "2020-01-01T00:00:00Z"}]}) == (0, None)   # history only


def test_first_start_by_the_watchdog_is_not_a_crash(svc):
    """Enabled by another process (installer, import): nothing crashed, so nothing may be reported."""
    from app.hysteria2 import store
    before = store.load_state().get("restarts", 0)
    port = next(iter(svc.instances))
    svc.instances[port].stop()
    del svc.instances[port]
    svc.watchdog()
    assert svc.is_running() and store.load_state().get("restarts", 0) == before


def test_manual_stop_is_not_auto_recovered(client, auth, svc):
    assert client.post("/api/hysteria2/stop", headers=auth).json()["running"] is False
    svc.watchdog()
    assert not svc.is_running()
    assert client.post("/api/hysteria2/start", headers=auth).json()["running"] is True


def test_persistence_across_service_restart(svc):
    """A fresh service object (as after a Marzban restart) finds and verifies the running process."""
    from app.hysteria2.service import Hysteria2Service
    fresh = Hysteria2Service()
    port = next(iter(svc.instances))
    assert fresh._adopt_instance(port).pid() == svc.pid()


def test_port_change_and_rollback_on_bind_failure(client, auth, svc, selfsigned, port):
    # occupy a UDP port with something else: validation (loopback trial) passes, the real bind fails
    blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    blocker.bind(("127.0.0.1", 0))
    busy = blocker.getsockname()[1]
    before = config_without_stats_port(svc, port)
    try:
        r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, busy))
        assert r.status_code == 500 and "previous configuration restored" in r.json()["detail"]
    finally:
        blocker.close()
    assert config_without_stats_port(svc, port) == before                     # config rolled back
    assert svc.is_running() and udp_bound(svc, port)       # old service still serving
    cur = client.get("/api/hysteria2/settings", headers=auth).json()["settings"]
    assert cur["network"]["udp_port"] == port                         # DB unchanged
    assert client.get("/api/hysteria2/status", headers=auth).json()["last_error"]["rolled_back"] is True

    # a free port changes the real config and the real socket
    new_port = free_port()
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, new_port))
    assert r.status_code == 200
    assert yaml.safe_load(open(config_path(svc, new_port)))["listen"] == f"127.0.0.1:{new_port}"
    assert udp_bound(svc, new_port)
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port))
    assert r.status_code == 200


def test_gecko_gated_by_installed_binary(client, auth, svc, selfsigned, port):
    supported = svc.binary_info()["capabilities"]["gecko"]
    r = client.put("/api/hysteria2/settings", headers=auth,
                   json=base_settings(selfsigned, port, obfs={"type": "gecko", "password": "geckopass1"}))
    if supported:
        assert r.status_code == 200
        client.put("/api/hysteria2/settings", headers=auth,
                   json=base_settings(selfsigned, port, obfs={"type": "none", "password": ""}))
    else:
        assert r.status_code == 400 and "not supported" in r.json()["detail"]


def test_self_signed_without_certificate_is_generated(client, auth, selfsigned, port):
    """Regression: self_signed + empty cert paths used to crash the server ("empty cert or key path")."""
    s = base_settings(selfsigned, port)
    s["tls"] = {"mode": "self_signed", "sni": "localhost"}
    r = client.put("/api/hysteria2/settings", headers=auth, json=s)
    assert r.status_code == 200, r.text
    tls = r.json()["settings"]["tls"]
    assert tls["cert_path"] and tls["key_path"] and tls["pin_sha256"]
    assert client.get("/api/hysteria2/status", headers=auth).json()["running"] is True
    client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port))


# ------------------------------------------------------------------ certificates
def test_certificate_report_for_self_signed(client, auth, selfsigned):
    rep = client.get("/api/hysteria2/certificates", headers=auth).json()
    c = rep["instances"][0]["certificates"][0]
    assert c["ok"] and c["key_matches"] is True
    assert c["self_signed"] is True and c["trust"]["publicly_trusted"] is False
    assert "127.0.0.1" in c["san_ip"] and "localhost" in c["san_dns"]
    assert c["fingerprint_sha256"] == selfsigned["pin_sha256"]
    assert c["permissions"]["key"]["mode"] == "0o600" and not c["permissions"]["key"]["issues"]


def test_ip_certificate_is_not_reported_trusted_when_self_signed(client, auth, selfsigned):
    r = client.post("/api/hysteria2/certificates/inspect", headers=auth,
                    json={"cert_path": selfsigned["cert_path"], "key_path": selfsigned["key_path"],
                          "expect_name": "127.0.0.1"})
    j = r.json()
    assert j["covers_expected_name"] is True
    assert j["trust"]["publicly_trusted"] is False            # never claimed without verification
    r = client.post("/api/hysteria2/certificates/inspect", headers=auth,
                    json={"cert_path": selfsigned["cert_path"], "key_path": selfsigned["key_path"],
                          "expect_name": "10.9.9.9"})
    assert r.json()["covers_expected_name"] is False and not r.json()["ok"]


def test_key_mismatch_and_bad_upload(client, auth, svc, tmp_dir):
    from cryptography import x509
    pair_a = subprocess.run([HY_BIN, "cert", "--host", "a.example", "--cert", f"{tmp_dir}/a.crt",
                             "--key", f"{tmp_dir}/a.key", "--overwrite"], capture_output=True)
    subprocess.run([HY_BIN, "cert", "--host", "b.example", "--cert", f"{tmp_dir}/b.crt",
                    "--key", f"{tmp_dir}/b.key", "--overwrite"], capture_output=True)
    cert_a, key_b = open(f"{tmp_dir}/a.crt").read(), open(f"{tmp_dir}/b.key").read()
    r = client.post("/api/hysteria2/certificates/upload", headers=auth,
                    json={"certificate": cert_a, "private_key": key_b, "name": "bad"})
    assert r.status_code == 422 and "does not match" in r.json()["detail"]
    r = client.post("/api/hysteria2/certificates/upload", headers=auth,
                    json={"certificate": "garbage", "private_key": key_b, "name": "bad"})
    assert r.status_code == 422
    r = client.post("/api/hysteria2/certificates/upload", headers=auth,
                    json={"certificate": cert_a, "private_key": open(f"{tmp_dir}/a.key").read(), "name": "good"})
    assert r.status_code == 200 and r.json()["report"]["key_matches"]
    assert oct(os.stat(r.json()["key_path"]).st_mode & 0o777) == "0o600"
    r = client.post("/api/hysteria2/certificates/upload", headers=auth,
                    json={"certificate": cert_a, "private_key": open(f"{tmp_dir}/a.key").read(),
                          "name": "../../evil"})
    assert r.status_code == 422                                # no path traversal


def test_combined_pem_works_as_cert_and_key(client, auth, svc, tmp_dir, port):
    """Backups from this installer hold `<domain>.pem` files (cert+key in one file)."""
    subprocess.run([HY_BIN, "cert", "--host", "combo.example", "--cert", f"{tmp_dir}/c.crt",
                    "--key", f"{tmp_dir}/c.key", "--overwrite"], capture_output=True, check=True)
    combo = f"{tmp_dir}/combo.pem"
    with open(combo, "w") as f:
        f.write(open(f"{tmp_dir}/c.crt").read() + open(f"{tmp_dir}/c.key").read())
    os.chmod(combo, 0o600)
    rep = client.post("/api/hysteria2/certificates/inspect", headers=auth,
                      json={"cert_path": combo, "key_path": combo, "expect_name": "combo.example"}).json()
    assert rep["ok"], rep
    s = base_settings({"cert_path": combo, "key_path": combo, "pin_sha256": ""}, port)
    s["tls"].update({"mode": "manual", "sni": "combo.example", "cert_hostname": "combo.example"})
    r = client.put("/api/hysteria2/settings", headers=auth, json=s)
    assert r.status_code == 200 and r.json()["status"]["healthy"], r.text
    # restore self-signed config used by the remaining tests
    sc = subprocess.run([HY_BIN, "cert", "--host", "localhost,127.0.0.1", "--cert", f"{tmp_dir}/s.crt",
                         "--key", f"{tmp_dir}/s.key", "--overwrite"], capture_output=True)


def test_acme_mode_renders_official_keys_and_dns01_rules(client, auth, svc, selfsigned, port):
    from app.hysteria2.render import render_config
    from app.hysteria2.schema import Hysteria2Settings
    s = Hysteria2Settings.model_validate({
        "enabled": True, "network": {"public_domain": "vpn.example.com", "udp_port": 8443},
        "tls": {"mode": "acme", "acme": {"domains": ["vpn.example.com"], "email": "a@example.com",
                                          "ca": "zerossl", "challenge": "tls", "tls_alt_port": 8444}}})
    cfg = render_config(s, auth_url="http://127.0.0.1:1/x", stats_listen="127.0.0.1:2", stats_secret="s",
                        acme_dir="/d")
    assert cfg["acme"] == {"domains": ["vpn.example.com"], "email": "a@example.com", "ca": "zerossl",
                           "type": "tls", "dir": "/d", "tls": {"altPort": 8444}}
    assert "tls" not in cfg
    with pytest.raises(Exception):  # DNS-01 can't be used for IP identifiers
        Hysteria2Settings.model_validate({"tls": {"mode": "acme", "acme": {
            "domains": ["1.2.3.4"], "challenge": "dns", "dns_provider": "cloudflare",
            "dns_config": {"cloudflare_api_token": "x"}}}})


def test_acme_without_issued_cert_is_never_reported_as_issued(client, auth, svc, selfsigned, port):
    from app.hysteria2 import certs
    from app.hysteria2.schema import Hysteria2Settings
    s = Hysteria2Settings.model_validate({
        "enabled": True, "network": {"public_ip": "203.0.113.7"},
        "tls": {"mode": "acme", "acme": {"domains": ["203.0.113.7"]}}})
    rep = certs.certificate_report(s, "/nonexistent")
    c = rep["certificates"][0]
    assert c["issued"] is False and "no certificate found" in c["error"]


# ------------------------------------------------------------------ users
@pytest.fixture(scope="module")
def running(client, auth, svc, selfsigned, port):
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port))
    assert r.status_code == 200, r.text
    return True


def mk_user(client, auth, name, **extra):
    body = {"username": name, "proxies": {"hysteria2": {}}, "inbounds": {}, **extra}
    return client.post("/api/user", headers=auth, json=body)


def test_create_user_with_hysteria2_and_other_protocols(client, auth, running):
    r = mk_user(client, auth, "multi", proxies={"shadowsocks": {}, "hysteria2": {}})
    assert r.status_code == 200, r.text
    u = r.json()
    assert set(u["proxies"]) == {"shadowsocks", "hysteria2"}
    assert len(u["proxies"]["hysteria2"]["password"]) >= 8
    assert any(l.startswith("hysteria2://") for l in u["links"])
    assert any(l.startswith("ss://") for l in u["links"])      # existing protocols untouched


def test_unique_credentials_enforced(client, auth, running):
    a = mk_user(client, auth, "uniq_a").json()["proxies"]["hysteria2"]["password"]
    r = mk_user(client, auth, "uniq_b", proxies={"hysteria2": {"password": a}})
    assert r.status_code == 409
    assert mk_user(client, auth, "uniq_c", proxies={"hysteria2": {"password": "bad pw!"}}).status_code == 422
    assert mk_user(client, auth, "uniq_d", proxies={"hysteria2": {"password": "short"}}).status_code == 422


def test_hysteria2_refused_when_disabled(client, auth, svc, selfsigned, port):
    client.put("/api/hysteria2/settings", headers=auth, json={"enabled": False})
    # accounts may carry a Hysteria credential while the service is off (the panel warns, link works once enabled)
    r0 = mk_user(client, auth, "nohy2")
    assert r0.status_code == 200
    info = client.get("/api/hysteria2/users/nohy2", headers=auth)
    assert info.status_code == 200 and info.json()["server_enabled"] is False
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port))
    assert r.status_code == 200


def test_existing_user_gets_hysteria2_and_shadowsocks_still_works(client, auth, running):
    assert client.post("/api/user", headers=auth, json={"username": "legacy", "proxies": {"shadowsocks": {}},
                                                        "inbounds": {}}).status_code == 200
    r = client.put("/api/user/legacy", headers=auth, json={"proxies": {"shadowsocks": {}, "hysteria2": {}}})
    assert r.status_code == 200 and "hysteria2" in r.json()["proxies"]
    r = client.put("/api/user/legacy", headers=auth, json={"proxies": {"shadowsocks": {}}})
    assert "hysteria2" not in r.json()["proxies"]                   # can be disabled per user


def auth_call(secret):
    from app.hysteria2.auth_server import auth_server
    return requests.post(auth_server.url(), json={"addr": "1.2.3.4:1", "auth": secret, "tx": 0}, timeout=3).json()


def test_auth_backend_follows_marzban_account_state(client, auth, running):
    from app.hysteria2.users import cache
    u = mk_user(client, auth, "stateful", data_limit=1000).json()
    secret = u["proxies"]["hysteria2"]["password"]
    ok = auth_call(secret)
    assert ok["ok"] and ok["id"] == identity_of(_uid("stateful"))
    assert auth_call("does-not-exist-123")["ok"] is False
    assert requests.post(__import__("app.hysteria2.auth_server", fromlist=["x"]).auth_server.url()
                         .replace("/auth/", "/auth/wrong"), json={"auth": secret}, timeout=3).status_code == 404

    client.put("/api/user/stateful", headers=auth, json={"status": "disabled"})
    cache.invalidate()
    assert auth_call(secret)["ok"] is False                         # disabled
    client.put("/api/user/stateful", headers=auth, json={"status": "active"})
    cache.invalidate()
    assert auth_call(secret)["ok"] is True
    client.put("/api/user/stateful", headers=auth, json={"expire": int(time.time()) - 10})
    cache.invalidate()
    assert auth_call(secret)["ok"] is False                         # expired


def _uid(username):
    from app.db import GetDB, crud
    with GetDB() as db:
        return crud.get_user(db, username).id


def test_delete_user_revokes_access(client, auth, running):
    from app.hysteria2.users import cache
    secret = mk_user(client, auth, "todelete").json()["proxies"]["hysteria2"]["password"]
    assert auth_call(secret)["ok"]
    assert client.delete("/api/user/todelete", headers=auth).status_code == 200
    cache.invalidate()
    assert auth_call(secret)["ok"] is False


def test_revoke_credential_changes_secret(client, auth, running):
    u = mk_user(client, auth, "revokeme").json()
    old = u["proxies"]["hysteria2"]["password"]
    r = client.post("/api/hysteria2/users/revokeme/revoke", headers=auth)
    assert r.status_code == 200
    new = client.get("/api/user/revokeme", headers=auth).json()["proxies"]["hysteria2"]["password"]
    assert new != old and new in r.json()["link"]
    assert auth_call(old)["ok"] is False and auth_call(new)["ok"] is True


# ------------------------------------------------------------------ links / QR / subscription
def test_share_link_format(client, auth, running, selfsigned, port):
    from urllib.parse import parse_qs, urlparse, unquote
    client.put("/api/hysteria2/settings", headers=auth, json=base_settings(
        selfsigned, port, obfs={"type": "salamander", "password": "obfspass123"},
        network={"client_port": 44444}))
    u = mk_user(client, auth, "linky").json()
    link = client.get("/api/hysteria2/users/linky", headers=auth).json()["link"]
    p = urlparse(link)
    assert p.scheme == "hysteria2" and p.hostname == "127.0.0.1" and p.port == 44444   # client port, not bind port
    assert unquote(p.username) == u["proxies"]["hysteria2"]["password"]
    q = {k: v[0] for k, v in parse_qs(p.query).items()}
    assert q["sni"] == "localhost" and q["obfs"] == "salamander" and q["obfs-password"] == "obfspass123"
    assert q["insecure"] == "1" and len(q["pinSHA256"].replace(":", "")) == 64                # pinned, not silently insecure
    assert set(q) <= {"sni", "obfs", "obfs-password", "insecure", "pinSHA256"}        # only documented keys
    assert unquote(p.fragment) == "linky [Hysteria2]"
    assert link in client.get("/api/user/linky", headers=auth).json()["links"]        # regenerated from settings
    client.put("/api/hysteria2/settings", headers=auth,
               json=base_settings(selfsigned, port, obfs={"type": "none", "password": ""},
                                  network={"client_port": None}))


def test_qrcode_png(client, auth, running):
    mk_user(client, auth, "qrme")
    r = client.get("/api/hysteria2/users/qrme/qrcode", headers=auth)
    assert r.status_code == 200 and r.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_client_config_generation(client, auth, running, selfsigned):
    mk_user(client, auth, "cfgme")
    r = client.get("/api/hysteria2/users/cfgme/client-config", headers=auth)
    cfg = yaml.safe_load(r.text)
    assert cfg["server"].startswith("127.0.0.1:") and (
        cfg["tls"]["pinSHA256"].replace(":", "").lower() == selfsigned["pin_sha256"].replace(":", "").lower())
    assert cfg["auth"] == client.get("/api/user/cfgme", headers=auth).json()["proxies"]["hysteria2"]["password"]


def test_subscription_formats(client, auth, running):
    u = mk_user(client, auth, "subby", proxies={"shadowsocks": {}, "hysteria2": {}}).json()
    sub = u["subscription_url"].split("/sub/")[-1]
    path = f"/sub/{sub}"
    clash_path, sb_path, v2_path = f"{path}/clash-meta", f"{path}/sing-box", f"{path}/v2ray"
    import base64
    plain = client.get(path, headers={"user-agent": "v2rayN/6"})
    assert plain.status_code == 200
    assert "hysteria2://" in base64.b64decode(plain.text).decode()
    assert "hysteria2://" in client.get(v2_path).text or "hysteria2://" in base64.b64decode(client.get(v2_path).text).decode()
    clash = client.get(clash_path)
    assert any(p["type"] == "hysteria2" for p in yaml.safe_load(clash.text)["proxies"])
    sb = client.get(sb_path)
    assert any(o["type"] == "hysteria2" for o in sb.json()["outbounds"])
    plain_clash = client.get(f"{path}/clash")
    assert plain_clash.status_code == 200 and "hysteria2" not in plain_clash.text   # legacy clash can't carry it


# ------------------------------------------------------------------ real traffic, limits, kick, reset
class _Origin(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"x" * 200_000
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@pytest.fixture()
def origin():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Origin)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1]
    srv.shutdown()


def start_client(client, auth, username, tmp_dir):
    cfg = client.get(f"/api/hysteria2/users/{username}/client-config", headers=auth).text
    y = yaml.safe_load(cfg)
    sp, hp = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_STREAM)
    y["socks5"], y["http"] = {"listen": f"127.0.0.1:{sp}"}, {"listen": f"127.0.0.1:{hp}"}
    path = f"{tmp_dir}/client-{username}.yaml"
    yaml.safe_dump(y, open(path, "w"))
    proc = subprocess.Popen([HY_BIN, "client", "-c", path, "--disable-update-check"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if not wait_for(lambda: _port_open(sp), 10):
        proc.terminate()
        out = proc.communicate(timeout=5)[0]
        raise AssertionError(f"client did not start:\n{out[-1500:]}\nconfig:\n{cfg}")
    return proc, hp


def _port_open(p):
    try:
        socket.create_connection(("127.0.0.1", p), 0.3).close()
        return True
    except OSError:
        return False


def fetch(hp, origin_port):
    r = requests.get(f"http://127.0.0.1:{origin_port}/", proxies={"http": f"http://127.0.0.1:{hp}"}, timeout=15)
    r.raise_for_status()   # the hysteria client's proxy answers 502 when the server dropped/refused the session
    return len(r.content)


# ------------------------------------------------------------------ quick (Blitz style) setup
def _client_from_link(link, tmp_dir, name, with_obfs=True, must_start=True):
    """What a real client app does with a pasted share link: build a hysteria client config from the URI alone."""
    from urllib.parse import parse_qs, unquote, urlparse
    p = urlparse(link)
    q = {k: v[0] for k, v in parse_qs(p.query).items()}
    y = {"server": f"{p.hostname}:{p.port}", "auth": unquote(p.username),
         "tls": {"sni": q["sni"], "insecure": q.get("insecure") == "1", "pinSHA256": q["pinSHA256"]}}
    if with_obfs and q.get("obfs") == "salamander":
        y["obfs"] = {"type": "salamander", "salamander": {"password": q["obfs-password"]}}
    sp, hp = free_port(socket.SOCK_STREAM), free_port(socket.SOCK_STREAM)
    y["socks5"], y["http"] = {"listen": f"127.0.0.1:{sp}"}, {"listen": f"127.0.0.1:{hp}"}
    path = f"{tmp_dir}/linkclient-{name}.yaml"
    yaml.safe_dump(y, open(path, "w"))
    proc = subprocess.Popen([HY_BIN, "client", "-c", path, "--disable-update-check"],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    started = wait_for(lambda: _port_open(sp), 10)
    if must_start:
        assert started, "client did not start"
    return proc, hp


def test_quick_setup_only_sni_gives_working_obfuscated_pinned_link(client, auth, running, origin, tmp_dir, selfsigned, port):
    from urllib.parse import parse_qs, urlparse
    qport = free_port(socket.SOCK_DGRAM)
    r = client.post("/api/hysteria2/quick-setup", headers=auth,
                    json={"sni": "bts.com", "port": qport, "public_host": "127.0.0.1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"]["running"] is True
    c = body["client"]
    assert c["sni"] == "bts.com" and c["port"] == qport and c["obfs"] == "salamander" and c["pin_sha256"]
    st = body["settings"]
    assert st["tls"]["mode"] == "self_signed" and st["masquerade"]["type"] == "proxy"
    assert st["network"]["public_ip"] == "127.0.0.1"
    try:
        mk_user(client, auth, "quickie")
        link = client.get("/api/hysteria2/users/quickie", headers=auth).json()["link"]
        q = {k: v[0] for k, v in parse_qs(urlparse(link).query).items()}
        assert q["sni"] == "bts.com" and q["obfs"] == "salamander" and len(q["obfs-password"]) >= 16
        assert q["insecure"] == "1" and re.fullmatch(r"([0-9A-F]{2}:){31}[0-9A-F]{2}", q["pinSHA256"])
        # the link alone is enough for a real client to connect and move data through the server
        proc, hp = _client_from_link(link, tmp_dir, "ok")
        try:
            assert fetch(hp, origin) == 200_000
        finally:
            proc.terminate()
            proc.wait(5)
        # ...and the obfuscation is real: the same link without the obfs part is refused
        proc, hp = _client_from_link(link, tmp_dir, "noobfs", with_obfs=False, must_start=False)
        try:
            with pytest.raises(Exception):   # the client cannot even complete its first handshake
                fetch(hp, origin)
        finally:
            proc.terminate()
            proc.wait(5)
    finally:
        r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(
            selfsigned, port, obfs={"type": "none", "password": ""}, masquerade={"type": "none"}))
        assert r.status_code == 200, r.text


def test_quick_setup_rejects_bad_input(client, auth, running, selfsigned):
    before = open(selfsigned["cert_path"], "rb").read()
    assert client.post("/api/hysteria2/quick-setup", headers=auth,
                       json={"sni": "bad host!", "public_host": "127.0.0.1"}).status_code == 422
    assert client.post("/api/hysteria2/quick-setup", headers=auth,
                       json={"sni": "bts.com", "public_host": "2001:db8::1"}).status_code == 422   # IPv6 is not used
    assert open(selfsigned["cert_path"], "rb").read() == before                       # live certificate untouched


def test_quick_setup_busy_port_is_refused(client, auth, running):
    busy = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    busy.bind(("0.0.0.0", 0))
    try:
        r = client.post("/api/hysteria2/quick-setup", headers=auth,
                        json={"sni": "bts.com", "port": busy.getsockname()[1], "public_host": "127.0.0.1"})
        assert r.status_code == 422 and "already in use" in r.json()["detail"]
    finally:
        busy.close()



def test_real_traffic_sync_no_double_count_reset_and_kick(client, auth, running, svc, origin, tmp_dir):
    from app.hysteria2.stats import sync_stats
    from app.hysteria2.users import cache
    mk_user(client, auth, "traffic")
    sync_stats()                               # traffic of earlier tests is accounted first
    proc, hp = start_client(client, auth, "traffic", tmp_dir)
    try:
        for _ in range(3):
            assert fetch(hp, origin) == 200_000
        assert wait_for(lambda: svc.fetch_online().get(identity_of(_uid("traffic"))), 5)
        info = client.get("/api/hysteria2/users/traffic", headers=auth).json()
        assert info["online_connections"] >= 1

        res = sync_stats()
        assert res["error"] is None and res["users"] == 1 and res["bytes"] >= 600_000
        u = client.get("/api/user/traffic", headers=auth).json()
        used = u["used_traffic"]
        assert used >= 600_000
        st = client.get("/api/hysteria2/users/traffic", headers=auth).json()
        assert st["download"] >= 600_000 and st["total"] == st["upload"] + st["download"] == used
        assert st["last_activity"]

        # nothing new transferred -> nothing is counted again
        sync_stats()
        assert client.get("/api/user/traffic", headers=auth).json()["used_traffic"] == used

        # kick closes the live session
        k = client.post("/api/hysteria2/users/traffic/kick", headers=auth)
        assert k.status_code == 200 and k.json()["connections_before"] >= 1

        # usage reset zeroes Marzban usage and the Hysteria counters
        assert client.post("/api/user/traffic/reset", headers=auth).status_code == 200
        assert client.get("/api/user/traffic", headers=auth).json()["used_traffic"] == 0
        assert client.get("/api/hysteria2/users/traffic", headers=auth).json()["total"] == 0
    finally:
        proc.terminate()


def test_data_limit_blocks_and_kicks(client, auth, running, svc, origin, tmp_dir):
    from app.hysteria2.stats import sync_stats
    from app.hysteria2.users import cache
    mk_user(client, auth, "limited", data_limit=300_000)
    secret = client.get("/api/user/limited", headers=auth).json()["proxies"]["hysteria2"]["password"]
    proc, hp = start_client(client, auth, "limited", tmp_dir)
    try:
        for _ in range(3):
            fetch(hp, origin)
        sync_stats()
        # review_users job flips status to limited; emulate by running the same job
        from app.jobs.review_users import review
        review()
        cache.invalidate()
        assert client.get("/api/user/limited", headers=auth).json()["status"] == "limited"
        assert auth_call(secret)["ok"] is False                     # can't open new sessions
        sync_stats()
        # Hysteria applies /kick on the client's NEXT traffic (see extras/trafficlogger LogTraffic), then
        # the client reconnects and the auth backend refuses it because the account is limited.
        with pytest.raises(Exception):
            for _ in range(5):
                fetch(hp, origin)
                time.sleep(0.5)
        assert wait_for(lambda: not svc.fetch_online().get(identity_of(_uid("limited"))), 10)
        assert auth_call(secret)["ok"] is False
    finally:
        proc.terminate()


def test_unauthorised_client_cannot_connect(client, auth, running, tmp_dir):
    mk_user(client, auth, "blocked")
    client.put("/api/user/blocked", headers=auth, json={"status": "disabled"})
    from app.hysteria2.users import cache
    cache.invalidate()
    cfgtxt = client.get("/api/hysteria2/users/blocked/client-config", headers=auth).text
    y = yaml.safe_load(cfgtxt)
    sp = free_port(socket.SOCK_STREAM)
    y["socks5"] = {"listen": f"127.0.0.1:{sp}"}
    y.pop("http", None)
    path = f"{tmp_dir}/client-blocked.yaml"
    yaml.safe_dump(y, open(path, "w"))
    p = subprocess.Popen([HY_BIN, "client", "-c", path, "--disable-update-check"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert wait_for(lambda: p.poll() is not None, 15), "client should exit on authentication failure"
        out = p.stdout.read().lower()
        assert "authentication failed" in out or "auth" in out
        assert "connected to server" not in out
    finally:
        p.kill()


# ------------------------------------------------------------------ userpass mode / diagnostics
def test_userpass_mode_renders_active_users_only(client, auth, svc, selfsigned, port):
    mk_user(client, auth, "up_ok")
    mk_user(client, auth, "up_off")
    client.put("/api/user/up_off", headers=auth, json={"status": "disabled"})
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port, auth_mode="userpass"))
    assert r.status_code == 200, r.text
    up = yaml.safe_load(open(config_path(svc, port)))["auth"]["userpass"]
    assert identity_of(_uid("up_ok")) in up and identity_of(_uid("up_off")) not in up
    assert r.json()["status"]["healthy"]
    r = client.put("/api/hysteria2/settings", headers=auth, json=base_settings(selfsigned, port, auth_mode="http"))
    assert r.status_code == 200


def test_diagnostics_distinguish_tcp_and_udp_and_detect_conflict(client, auth, running, port):
    rep = client.get("/api/hysteria2/diagnostics", headers=auth).json()
    d = {**rep["instances"][0], "reachability": rep["reachability"]}
    assert d["listening"]["udp_bound_by_hysteria"] is True
    assert d["port_usage"]["udp"]["conflict"] is False
    assert "TCP and UDP are independent" in d["port_usage"]["note"]
    assert d["firewall"]["advice"].endswith("never edits firewall rules.")
    assert "inbound_udp" in d["reachability"]

    blocker = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    blocker.bind(("0.0.0.0", 0))
    p = blocker.getsockname()[1]
    try:
        from app.hysteria2.diagnostics import port_usage
        u = port_usage(p, None)
        assert u["udp"]["in_use"] and u["udp"]["conflict"] and not u["tcp"]["in_use"]
        assert u["udp"]["listeners"][0]["ours"] is False
    finally:
        blocker.close()


def test_shutdown_stops_process(client, auth, svc):
    pid = svc.pid()
    svc.shutdown()
    assert wait_for(lambda: procnet_gone(pid), 10)


def procnet_gone(pid):
    from app.hysteria2 import procnet
    return procnet.start_ticks(pid) is None


def test_dashboard_payload_shape_and_inbounds_listing(client, auth, running):
    """The React dialog reads /api/inbounds to show the card and posts the inbound map it gets back."""
    ins = client.get("/api/inbounds", headers=auth)
    assert ins.status_code == 200
    body = ins.json()
    assert "hysteria2" in body and body["hysteria2"], body
    tag = body["hysteria2"][0]["tag"]
    payload = {
        "username": "dashuser", "status": "active", "data_limit": 0, "expire": 0,
        "data_limit_reset_strategy": "no_reset", "note": "",
        "inbounds": {"hysteria2": [tag], "shadowsocks": [i["tag"] for i in body["shadowsocks"]]},
        "proxies": {"hysteria2": {"password": "Dashboard_Pass-1"}, "shadowsocks": {"password": "", "method": "chacha20-ietf-poly1305"}},
    }
    r = client.post("/api/user", headers=auth, json=payload)
    assert r.status_code == 200, r.text
    assert r.json()["proxies"]["hysteria2"]["password"] == "Dashboard_Pass-1"
    # editing: the dialog loads user.proxies into the form, so the stored credential is sent back unchanged
    payload["proxies"]["hysteria2"] = {"password": "Dashboard_Pass-1"}
    r = client.put("/api/user/dashuser", headers=auth, json={k: v for k, v in payload.items() if k != "username"})
    assert r.status_code == 200, r.text
    assert r.json()["proxies"]["hysteria2"]["password"] == "Dashboard_Pass-1"


# ------------------------------------------------------------------ 1.5.0: ACME pre-check, status, discovery
def test_acme_preflight_unit_flags_foreign_and_missing_domains(monkeypatch):
    from app.hysteria2 import certs
    from app.hysteria2.schema import Hysteria2Settings

    def fake(host, *a, **k):
        if host == "gone.example":
            raise socket.gaierror("nx")
        return [(socket.AF_INET, 0, 0, "", ("142.250.1.1", 0))]
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    s = Hysteria2Settings.model_validate({"enabled": True, "network": {"public_ip": "203.0.113.5"},
                                          "tls": {"mode": "acme", "acme": {"domains": ["google.com", "gone.example"]}}})
    rep = certs.acme_preflight(s)
    assert rep["ok"] is False
    st = {d["domain"]: d["status"] for d in rep["domains"]}
    assert st == {"google.com": "wrong_ip", "gone.example": "nxdomain"}
    assert any("google.com" in p for p in rep["problems"])


def test_acme_precheck_blocks_unissuable_host_and_changes_nothing(client, auth, running, monkeypatch):
    monkeypatch.delenv("HYSTERIA2_SKIP_ACME_PREFLIGHT", raising=False)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, 0, 0, "", ("142.250.1.1", 0))])
    monkeypatch.setattr("app.hysteria2.quick.detect_public_ipv4", lambda *a, **k: "203.0.113.5")
    before = client.get("/api/hysteria2/settings", headers=auth).json()["settings"]
    r = client.put("/api/hysteria2/hosts", headers=auth, json={"hosts": [
        {"remark": "le", "address": "google.com", "port": free_port(), "tls_mode": "acme"}]})
    assert r.status_code == 422 and "acme_preflight:" in r.text, r.text
    assert client.get("/api/hysteria2/settings", headers=auth).json()["settings"] == before


def test_status_reports_tls_health_and_integration_version(client, auth, running):
    from app.hysteria2 import INTEGRATION_VERSION
    st = client.get("/api/hysteria2/status", headers=auth).json()
    assert st["integration"] == INTEGRATION_VERSION
    assert st["tls_mode"] == "self_signed" and st["tls"]["ready"] is True, st["tls"]
    assert st["client"]["tls_mode"] == "self_signed" and st["client"]["pin_sha256"]


def test_discover_is_safe_without_data(client, auth):
    d = client.get("/api/hysteria2/certificates/discover", headers=auth)
    assert d.status_code == 200 and isinstance(d.json()["options"], list)


# ------------------------------------------------------------------ performance changes
def test_review_job_only_touches_users_that_need_action(client, auth):
    """The SQL pre-filter must find an over-limit user and leave healthy ones alone."""
    from app.db import GetDB
    from app.db.models import User
    from app.jobs import review_users
    assert mk_user(client, auth, "perf_ok").status_code == 200
    assert mk_user(client, auth, "perf_over").status_code == 200
    with GetDB() as db:
        u = db.query(User).filter(User.username == "perf_over").one()
        u.data_limit, u.used_traffic = 1000, 5000
        db.commit()
        now = __import__("datetime").datetime.utcnow()
        ids = review_users._candidate_ids(db, now.timestamp(), now)
        names = {x.username for x in db.query(User).filter(User.id.in_(ids)).all()}
    assert "perf_over" in names and "perf_ok" not in names
    review_users.review()
    with GetDB() as db:
        assert db.query(User).filter(User.username == "perf_over").one().status.value == "limited"
        assert db.query(User).filter(User.username == "perf_ok").one().status.value == "active"


def test_sqlite_is_tuned_for_concurrency():
    from app.db import engine
    if not engine.url.drivername.startswith("sqlite"):
        return
    with engine.connect() as c:
        assert c.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert c.exec_driver_sql("PRAGMA busy_timeout").scalar() >= 30000


def test_performance_indexes_exist():
    import sqlalchemy as sa
    from app.db import engine
    names = {i["name"] for i in sa.inspect(engine).get_indexes("users")}
    assert {"ix_users_status", "ix_users_expire", "ix_users_admin_id", "ix_users_online_at"} <= names


def test_missing_self_signed_certificate_is_reissued_on_start(client, auth, running):
    import glob, os
    from app.hysteria2 import store
    from app.hysteria2.service import service
    s = store.load_settings()
    assert s.tls.mode.value == "self_signed"
    old_cert = s.hosts[0].cert_path or s.tls.cert_path
    service.stop()
    for f in glob.glob(os.path.splitext(old_cert)[0] + ".*"):
        os.remove(f)
    service.start_if_enabled()
    new = store.load_settings()
    h = new.hosts[0]
    assert h.pin_sha256 and service.status()["tls"]["ready"] is True
    assert service.is_running()
