"""Hysteria 2 hosts: grouping by server port, legacy migration, duplicate-as-copy, links per host, weekly clean-up."""
import os
import time

import pytest

from app.hysteria2 import cleanup, hosts as hostmod
from app.hysteria2.schema import Hysteria2Settings


def S(**over):
    base = {"enabled": True, "hosts_managed": True}
    base.update(over)
    return Hysteria2Settings.model_validate(base)


def host(**kw):
    d = {"address": "203.0.113.5", "port": 8443, "tls_mode": "self_signed"}
    d.update(kw)
    return d


# ---- pure logic (no hysteria binary needed) ----------------------------------------------------------------------
def test_hosts_on_one_port_share_one_instance():
    s = S(hosts=[host(id="a"), host(id="b", address="198.51.100.7")])
    groups = hostmod.groups(s)
    assert list(groups) == [8443] and [h.id for h in groups[8443]] == ["a", "b"]


def test_server_port_separates_instances_but_client_port_stays():
    s = S(hosts=[host(id="a"), host(id="b", port=443, server_port=9443)])
    assert list(hostmod.groups(s)) == [8443, 9443]
    assert hostmod.find(s, "b").client_port == 443


def test_same_port_different_obfs_is_rejected():
    with pytest.raises(ValueError, match="server UDP port 8443"):
        S(hosts=[host(id="a"), host(id="b", obfs={"type": "salamander", "password": "secret123"})])


def test_disabled_hosts_do_not_conflict_or_run():
    s = S(hosts=[host(id="a"), host(id="b", is_disabled=True, obfs={"type": "salamander", "password": "secret123"})])
    assert [h.id for h in hostmod.active(s)] == ["a"]


def test_duplicate_is_an_exact_copy():
    a = host(id="a", remark="x", sni="www.example.com")
    b = dict(a, id="b")
    s = S(hosts=[a, b])
    ha, hb = s.hosts
    assert (ha.address, ha.client_port, ha.listen_port, ha.sni) == (hb.address, hb.client_port, hb.listen_port, hb.sni)
    assert len(hostmod.groups(s)[8443]) == 2


def test_legacy_single_server_becomes_first_host():
    s = Hysteria2Settings.model_validate({
        "enabled": True, "network": {"udp_port": 8443, "client_port": 443, "public_ip": "203.0.113.9"},
        "tls": {"mode": "self_signed", "sni": "bts.com", "cert_path": "/x.crt", "key_path": "/x.key"},
        "obfs": {"type": "salamander", "password": "secret123"}})
    assert len(s.hosts) == 1
    h = s.hosts[0]
    assert (h.address, h.client_port, h.listen_port, h.sni, h.tls_mode.value) == ("203.0.113.9", 443, 8443, "bts.com", "self_signed")
    assert h.obfs.type.value == "salamander"


def test_emptied_host_list_is_not_migrated_back():
    s = Hysteria2Settings.model_validate({"hosts_managed": True, "network": {"public_ip": "203.0.113.9"}})
    assert s.hosts == []


def test_instance_settings_per_client_host():
    s = S(hosts=[host(id="a", sni="a.example.com"), host(id="b", address="198.51.100.7", port=443, server_port=8443)])
    grp = hostmod.groups(s)[8443]
    eff_b = hostmod.instance_settings(s, grp, grp[1])
    assert eff_b.network.udp_port == 8443 and eff_b.network.client_facing_port() == 443
    assert eff_b.network.client_host() == "198.51.100.7"
    assert eff_b.tls.mode.value == "self_signed" and eff_b.tls.sni_guard.value == "disable"


def test_auto_mode_is_self_signed_until_acme_succeeded():
    s = S(hosts=[host(id="a", tls_mode="auto")])
    assert hostmod.effective_mode(s.hosts[0]).value == "self_signed"
    s2 = S(hosts=[host(id="a", tls_mode="auto", auto_acme=True)])
    assert hostmod.effective_mode(s2.hosts[0]).value == "acme"
    assert hostmod.instance_settings(s2, hostmod.groups(s2)[8443]).tls.acme.domains == ["203.0.113.5"]


# ---- clean-up --------------------------------------------------------------------------------------------------
def test_cleanup_removes_only_old_unreferenced_files(tmp_path, monkeypatch):
    from app.hysteria2 import store
    data = tmp_path / "hy2"
    certs = data / "certs"
    certs.mkdir(parents=True)
    old, used, fresh = certs / "old.crt", certs / "used.crt", certs / "fresh.crt"
    for f in (old, used, fresh):
        f.write_text("x")
    past = time.time() - 30 * 86400
    for f in (old, used):
        os.utime(f, (past, past))
    monkeypatch.setattr(store, "data_dir", lambda: str(data))
    monkeypatch.setattr(store, "load_settings", lambda: S(hosts=[host(id="a", cert_path=str(used), key_path=str(used))]))
    res = cleanup.run(dry_run=True)
    assert [r["path"] for r in res["removed"]] == ["certs/old.crt"] and old.exists()
    monkeypatch.setattr(store, "update_state", lambda **kw: None)
    cleanup.run()
    assert not old.exists() and used.exists() and fresh.exists()
