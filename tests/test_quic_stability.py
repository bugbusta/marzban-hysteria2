from app.hysteria2 import service as svc
from app.hysteria2.schema import Hysteria2Settings


def test_one_time_quic_stability_migration(monkeypatch):
    state, saved = {}, []
    monkeypatch.setattr(svc.store, "load_state", lambda: dict(state))
    monkeypatch.setattr(svc.store, "update_state", lambda **kw: state.update(kw))
    monkeypatch.setattr(svc.store, "save_settings", lambda s: saved.append(s.quic.disable_path_mtu_discovery))
    s = Hysteria2Settings(enabled=True)
    s2, changed = svc.Hysteria2Service._stability_migration(s)
    assert changed and s2.quic.disable_path_mtu_discovery and saved == [True] and state["quic_stable_v1"]
    # second run: nothing happens, and an operator who turns it back on keeps that choice
    s3 = Hysteria2Settings(enabled=True)
    _, changed = svc.Hysteria2Service._stability_migration(s3)
    assert not changed and not s3.quic.disable_path_mtu_discovery and saved == [True]
