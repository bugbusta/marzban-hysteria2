"""Automatic certificates for Xray inbounds: which inbounds ask for one, and what is written into the runtime config."""
import os

import pytest

from app.autocert import manager


def inbound(tag, **tls):
    return {"tag": tag, "protocol": "vless", "port": 443,
            "streamSettings": {"network": "tcp", "security": "tls", "tlsSettings": tls}}


def test_domain_validation():
    assert manager.valid_domain("vpn.example.com")
    for bad in ("1.2.3.4", "localhost", "*.example.com", "a b.com", ""):
        assert not manager.valid_domain(bad)


def test_detects_domain_without_certificate_files():
    cfg = {"inbounds": [
        inbound("a", serverName="vpn.example.com", certificates=[]),
        inbound("b", serverName="two.example.com"),
        inbound("c", serverName="three.example.com", certificates=[{"certificateFile": "auto", "keyFile": "auto"}]),
        inbound("d", certificates=[{"certificateFile": "auto:four.example.com", "keyFile": "auto"}]),
    ]}
    assert sorted(i["domain"] for i in manager.detect(cfg)) == [
        "four.example.com", "three.example.com", "two.example.com", "vpn.example.com"]


def test_explicit_files_and_missing_domain_are_left_alone():
    cfg = {"inbounds": [
        inbound("a", serverName="vpn.example.com",
                certificates=[{"certificateFile": "/etc/letsencrypt/live/x/fullchain.pem", "keyFile": "/etc/letsencrypt/live/x/privkey.pem"}]),
        inbound("b", certificates=[]),                       # no domain: nothing to obtain (IP-only setups keep working)
        inbound("c", serverName="1.2.3.4"),
        {"tag": "d", "protocol": "vless", "streamSettings": {"security": "none"}},
    ]}
    assert manager.detect(cfg) == []


def test_apply_fills_paths_and_makes_temporary_certificate(tmp_path, monkeypatch):
    monkeypatch.setattr(manager, "AUTOCERT_DIR", str(tmp_path))
    store = {"domains": {}, "settings": dict(manager.DEFAULT_SETTINGS, enabled=False)}
    monkeypatch.setattr(manager, "_load", lambda: store)
    monkeypatch.setattr(manager, "_save", lambda d: None)
    cfg = {"inbounds": [inbound("a", serverName="vpn.example.com", certificates=[])]}
    assert manager.apply(cfg) == {"vpn.example.com"}
    c = cfg["inbounds"][0]["streamSettings"]["tlsSettings"]["certificates"][0]
    assert os.path.isfile(c["certificateFile"]) and os.path.isfile(c["keyFile"])
    info = manager.inspect("vpn.example.com")
    assert info["temporary"] and info["covers"]


def test_unused_certificates_are_deleted_after_retention(tmp_path, monkeypatch):
    import time
    monkeypatch.setattr(manager, "AUTOCERT_DIR", str(tmp_path))
    manager._make_temporary("old.example.com")
    manager._make_temporary("kept.example.com")
    long_ago = time.time() - 40 * 86400
    store = {"settings": dict(manager.DEFAULT_SETTINGS, enabled=False), "domains": {
        "old.example.com": {"last_used_at": long_ago, "pinned": False},
        "kept.example.com": {"last_used_at": long_ago, "pinned": True}}}
    monkeypatch.setattr(manager, "_load", lambda: store)
    monkeypatch.setattr(manager, "_save", lambda d: None)
    monkeypatch.setattr(manager, "_domains_in_use", lambda: set())
    res = manager.maintenance()
    assert res["deleted"] == ["old.example.com"]
    assert not os.path.exists(manager.cert_dir("old.example.com")) and os.path.exists(manager.cert_dir("kept.example.com"))
