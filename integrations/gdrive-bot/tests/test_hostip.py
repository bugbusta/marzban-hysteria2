import asyncio, os, sys, tempfile
from types import SimpleNamespace as N
os.environ.setdefault("MZBOT_CONFIG", os.path.join(tempfile.mkdtemp(), "config.json"))
os.environ.setdefault("MZBOT_DB_PATH", os.path.join(tempfile.mkdtemp(), "data.db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot_hostip as H, config, lang


def test_find_ip():
    assert str(H.find_ip("yeni ip 8.8.4.4 boldy")) == "8.8.4.4"
    assert str(H.find_ip("2606:4700:4700::1111")) == "2606:4700:4700::1111"
    assert H.find_ip("version 1.2.3") is None and H.find_ip("999.1.1.1") is None and H.find_ip("salam") is None
    assert not H.usable(H.find_ip("192.168.1.5")) and not H.usable(H.find_ip("127.0.0.1")) and H.usable(H.find_ip("8.8.8.8"))


class Msg:
    def __init__(self, text):
        self.text, self.sent = text, []

    async def reply_text(self, t, reply_markup=None, **k):
        self.sent.append((t, reply_markup))


class FakeMz:
    def __init__(self):
        self.calls = []

    async def hosts_list(self):
        return [{"key": "x:1", "kind": "xray", "remark": "A", "address": "1.1.1.1", "tag": "t"},
                {"key": "h:ab", "kind": "hysteria2", "remark": "B", "address": "1.1.1.1", "tag": "Hysteria2"}]

    async def hosts_set_address(self, keys, address):
        self.calls.append((keys, address))
        return {"address": address, "changed": list(keys), "same": [], "failed": []}


def test_flow_select_then_auto(monkeypatch):
    fake = FakeMz()
    monkeypatch.setattr(H, "mz", lambda: fake)
    monkeypatch.setattr(H, "_owner", lambda: True)
    for code in ("tm", "tr"):
        lang.set_language(code)
        fake.calls.clear(); config.update(hostip_keys=[], hostip_auto=True)
        ctx = N(user_data={})
        m = Msg("8.8.4.4")
        assert asyncio.run(H.handle_text(N(message=m), ctx)) is True
        assert ctx.user_data["ip_state"]["ip"] == "8.8.4.4" and not fake.calls        # selection screen, nothing applied
        ctx.user_data["ip_state"]["sel"].update({"x:1", "h:ab"})
        config.update(hostip_keys=["x:1", "h:ab"])                                     # as "apply and save" would
        m2 = Msg("1.2.3.4 ")
        assert asyncio.run(H.handle_text(N(message=m2), N(user_data={}))) is True
        assert fake.calls[-1] == (["h:ab", "x:1"], "1.2.3.4")                           # saved selection: applied at once
    assert "Täzelendi" in m2.sent[-1][0] or "Güncellendi" in m2.sent[-1][0]


def test_non_owner_and_busy_ignored(monkeypatch):
    monkeypatch.setattr(H, "_owner", lambda: False)
    assert asyncio.run(H.handle_text(N(message=Msg("8.8.8.8")), N(user_data={}))) is False
    monkeypatch.setattr(H, "_owner", lambda: True)
    assert asyncio.run(H.handle_text(N(message=Msg("8.8.8.8")), N(user_data={"awaiting_cl_codes": True}))) is False
