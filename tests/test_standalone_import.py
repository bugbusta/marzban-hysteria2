"""Moving a server with a separate Hysteria (userpass name:password, Salamander) into the panel keeps its links working."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_device_limit import mk  # noqa: E402
from app.hysteria2 import bootstrap  # noqa: E402
from app.hysteria2.users import cache  # noqa: E402


def test_old_name_and_password_still_log_in(client, auth):
    mk(client, auth, "Tasinan")
    pw = "7d0f3b52-3c1e-4e0e-9f0a-0a4c5f1d2e3b"
    r = bootstrap.import_legacy_users({"auth": {"type": "userpass", "userpass": {"Tasinan": pw, "yok": "abcdefgh12"}}})
    assert r["imported"] == ["Tasinan"] and r["not_in_marzban"] == ["yok"]
    cache.invalidate()
    for given in (f"Tasinan:{pw}", pw):
        acc = cache.by_secret(given)
        assert acc and acc.username == "Tasinan" and acc.allowed()
    assert cache.by_secret(f"baska:{pw}") is None or cache.by_secret(f"baska:{pw}").username != "baska"


def test_client_only_quic_option_does_not_stop_the_import(tmp_path):
    from app.hysteria2 import native
    from app.hysteria2.schema import Hysteria2Settings
    for f in ("fullchain.pem", "key.pem"):
        (tmp_path / f).write_text("x")
    old = {"listen": ":443", "tls": {"cert": "/certs/fullchain.pem", "key": "/certs/key.pem"},
           "auth": {"type": "userpass", "userpass": {"a": "b"}}, "obfs": {"type": "salamander", "salamander": {"password": "gizli-sifre"}},
           "quic": {"maxIdleTimeout": "30s", "keepAlivePeriod": "10s"}, "speedTest": False, "udpIdleTimeout": "60s"}
    got, _ = native.parse_native(bootstrap.legacy_to_native(old, str(tmp_path), None), Hysteria2Settings(), strict=False)
    assert got.obfs.password == "gizli-sifre" and got.network.udp_port == 443
