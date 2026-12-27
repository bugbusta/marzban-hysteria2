"""Installer helper: certificate/domain detection from a restored backup layout + pre-filled settings."""
import json
import os
import subprocess

import pytest


def _mk_cert(dirpath, domain, combined=False):
    key = os.path.join(dirpath, f"{domain}.key.pem")
    crt = os.path.join(dirpath, f"{domain}.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt, "-days", "90",
                    "-subj", f"/CN={domain}", "-addext", f"subjectAltName=DNS:{domain}"], check=True, capture_output=True)
    return crt, key


@pytest.fixture(scope="module")
def port():
    from tests.conftest import free_port
    return free_port()


@pytest.fixture(scope="module")
def restored(tmp_dir):
    data = os.path.join(tmp_dir, "restored")
    certs = os.path.join(data, "certs")
    os.makedirs(certs, exist_ok=True)
    crt_a, key_a = _mk_cert(certs, "panel.example.test")
    crt_b, key_b = _mk_cert(certs, "other.example.test")
    # an unrelated key without certificate and a garbage file must not confuse the scan
    with open(os.path.join(certs, "stray.pem"), "w") as fh:
        fh.write("not a pem")
    xray = {"inbounds": [{"tag": "VLESS TLS", "streamSettings": {"tlsSettings": {"certificates": [
        {"certificateFile": crt_a, "keyFile": key_a}]}}}]}
    with open(os.path.join(data, "xray_config.json"), "w") as fh:
        json.dump(xray, fh)
    return data, crt_a, key_a, crt_b, key_b


def test_scan_prefers_domain_used_by_xray_and_hosts(client, auth, restored):
    from app.hysteria2 import bootstrap
    data, crt_a, key_a, crt_b, _ = restored
    from app.db import GetDB
    from sqlalchemy import text
    with GetDB() as db:
        db.execute(text("INSERT OR IGNORE INTO inbounds (tag) VALUES ('VLESS TLS')"))
        db.execute(text("INSERT INTO hosts (remark, address, inbound_tag, security, alpn, fingerprint, allowinsecure, is_disabled) "
                        "VALUES ('h', 'panel.example.test', 'VLESS TLS', 'inbound_default', 'none', 'none', 0, 0)"))
        db.commit()
    options = bootstrap.scan(data)
    domains = [o["domain"] for o in options]
    assert domains[0] == "panel.example.test" and "other.example.test" in domains
    top = options[0]
    assert top["cert_path"] == crt_a and top["key_path"] == key_a and top["used_by"] == ["VLESS TLS"]
    assert top["self_signed"] is True and top["in_marzban_hosts"] is True


def test_apply_prefills_manual_tls_with_restored_certificate(client, auth, restored, svc, port):
    from app.hysteria2 import bootstrap, store
    data, crt_a, key_a, *_ = restored
    rc = bootstrap.main(["apply", "--data-dir", data, "--port", str(port), "--force"])
    assert rc == 0
    s = store.load_settings()
    assert s.enabled and s.network.public_domain == "panel.example.test" and s.network.udp_port == port
    assert s.tls.mode.value == "manual" and s.tls.cert_path == crt_a and s.tls.key_path == key_a
    assert s.tls.sni == "panel.example.test"


def test_apply_keeps_existing_settings_without_force(client, auth, restored, port):
    from app.hysteria2 import bootstrap, store
    data = restored[0]
    before = store.load_settings().model_dump()
    assert bootstrap.main(["apply", "--data-dir", data, "--port", str(port), "--domain", "other.example.test"]) == 0
    assert store.load_settings().model_dump() == before


def test_apply_without_certificate_stays_disabled(client, auth, tmp_dir, port):
    from app.hysteria2 import bootstrap, store
    empty = os.path.join(tmp_dir, "empty-restore")
    os.makedirs(empty, exist_ok=True)
    assert bootstrap.main(["apply", "--data-dir", empty, "--port", str(port), "--force"]) == 2
    assert store.load_settings().enabled is False


# ------------------------------------------------------------------ import of a standalone Hysteria 2 config
def test_legacy_config_and_users_are_imported(client, auth, restored, port):
    import yaml
    from app.hysteria2 import bootstrap, store
    from app.hysteria2.users import cache
    data, crt_a, key_a, *_ = restored
    for name in ("alice", "Bob"):
        r = client.post("/api/user", headers=auth, json={"username": name, "proxies": {"shadowsocks": {}},
                                                         "inbounds": {"shadowsocks": ["Shadowsocks TCP"]}})
        assert r.status_code == 200, r.text
    legacy_port = free_port_local()
    legacy = {
        "listen": f"[::]:{legacy_port}",                                   # IPv6 listener -> becomes IPv4
        "tls": {"cert": "/etc/hysteria/" + os.path.basename(crt_a), "key": "/etc/hysteria/" + os.path.basename(key_a)},
        "auth": {"type": "userpass", "userpass": {"alice": "alicepass1", "bob": "bobpass22", "ghost": "ghostpass1", "tiny": "x"}},
        "obfs": {"type": "salamander", "salamander": {"password": "obfs-from-legacy"}},
        "masquerade": {"type": "string", "string": {"content": "hello", "statusCode": 200}},
        "bandwidth": {"up": "100 mbps", "down": "200 mbps"},
        "acl": {"inline": ["reject(geoip:cn)"]},                           # unsupported: dropped with a warning
    }
    with open(os.path.join(data, "hysteria2_config.yaml"), "w") as fh:
        yaml.safe_dump(legacy, fh)

    summary = bootstrap.legacy_summary(data)
    assert summary["found"] and summary["port"] == legacy_port and summary["auth_type"] == "userpass"
    assert "alice" in summary["users"] and "obfs" in summary and "alicepass1" not in json.dumps(summary)

    out = os.path.join(data, "result.json")
    rc = bootstrap.main(["apply", "--data-dir", data, "--force", "--out", out])
    assert rc == 0, open(out).read()
    res = json.load(open(out))
    assert res["legacy"]["imported_settings"] and any("acl" in w for w in res["legacy"]["warnings"])
    assert sorted(res["users"]["imported"]) == ["Bob", "alice"]
    assert sorted(res["users"]["not_in_marzban"]) == ["ghost", "tiny"] and res["users"]["invalid_password"] == []
    assert "alicepass1" not in json.dumps(res)                              # no secrets in the report

    s = store.load_settings()
    assert s.network.udp_port == legacy_port and s.network.bind_address == "" and s.enabled
    assert s.obfs.type.value == "salamander" and s.obfs.password == "obfs-from-legacy"
    assert s.masquerade.type.value == "string" and s.bandwidth.up == "100 mbps"
    assert s.tls.cert_path == crt_a and s.tls.key_path == key_a            # old path mapped to the restored file
    assert s.tls.sni == "panel.example.test"

    # old clients authenticate as "name:password"; a bare password works too; wrong ones do not
    cache.invalidate()
    assert cache.by_secret("alice:alicepass1").username == "alice"
    assert cache.by_secret("bob:bobpass22").username == "Bob"
    assert cache.by_secret("bobpass22").username == "Bob"
    assert cache.by_secret("alice:wrongpass1") is None and cache.by_secret("mallory:alicepass1") is None


def free_port_local():
    from tests.conftest import free_port
    return free_port()


@pytest.fixture(scope="module", autouse=True)
def _reset_hysteria_state():
    """These tests write settings/users straight into the shared test DB; leave it as they found it."""
    yield
    from sqlalchemy import text

    from app.db import GetDB
    from app.hysteria2 import store
    from app.hysteria2.schema import Hysteria2Settings
    store.save_settings(Hysteria2Settings())
    with GetDB() as db:
        db.execute(text("DELETE FROM proxies WHERE type='hysteria2'"))
        db.execute(text("DELETE FROM users WHERE username IN ('alice','Bob')"))
        db.commit()


def test_quick_mode_needs_only_sni_and_generates_everything(client, auth, restored, svc, port):
    from app.hysteria2 import bootstrap, store
    data = restored[0]
    rc = bootstrap.main(["quick", "--data-dir", data, "--sni", "www.google.com", "--port", str(port),
                         "--public-ip", "203.0.113.7", "--force"])
    assert rc == 0
    s = store.load_settings()
    assert s.enabled and s.tls.mode.value == "self_signed" and s.tls.sni == "www.google.com"
    assert s.tls.pin_sha256 and os.path.isfile(s.tls.cert_path) and os.path.isfile(s.tls.key_path)
    assert s.obfs.type.value == "salamander" and len(s.obfs.password) >= 16
    assert s.network.public_ip == "203.0.113.7" and s.network.udp_port == port
    assert s.masquerade.type.value == "proxy"


def test_quick_mode_can_skip_obfuscation_and_never_overwrites_without_force(client, auth, restored, svc, port):
    from app.hysteria2 import bootstrap, store
    data = restored[0]
    before = store.load_settings().model_dump()
    assert bootstrap.main(["quick", "--data-dir", data, "--sni", "bts.com", "--public-ip", "203.0.113.9"]) == 0
    assert store.load_settings().model_dump() == before            # existing settings are kept
    assert bootstrap.main(["quick", "--data-dir", data, "--sni", "bts.com", "--port", str(port), "--no-obfs",
                           "--public-ip", "203.0.113.9", "--force"]) == 0
    assert store.load_settings().obfs.type.value == "none"


def test_apply_with_obfs_flag_adds_random_salamander_password(client, auth, restored, svc, port):
    from app.hysteria2 import bootstrap, store
    assert bootstrap.main(["apply", "--data-dir", restored[0], "--port", str(port), "--force", "--obfs"]) == 0
    s = store.load_settings()
    assert s.obfs.type.value == "salamander" and len(s.obfs.password) >= 16 and s.tls.mode.value == "manual"
