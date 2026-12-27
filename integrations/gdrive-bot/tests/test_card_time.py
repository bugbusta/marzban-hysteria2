import os, sys, tempfile
os.environ.setdefault("MZBOT_CONFIG", os.path.join(tempfile.mkdtemp(), "config.json"))
os.environ.setdefault("MZBOT_DB_PATH", os.path.join(tempfile.mkdtemp(), "data.db"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot, db


def test_utc_shown_as_ashgabat():
    assert bot.format_utc_local("2026-12-17 17:16:23") == "2026-12-17 22:16:23"
    assert bot.format_utc_local(None) == "-"


def test_card_registry_is_bounded():
    from types import SimpleNamespace as N
    for i in range(100):
        bot._track_card(N(chat_id=1, message_id=i), "u%d" % i, 0)
    assert len(bot._cards) == 60
    assert bot._track_card(True, "x", 0) is True


def test_bad_backup_is_discarded(tmp_path, monkeypatch):
    db.init(force=True)
    monkeypatch.setattr(db, "integrity_ok", lambda p=None: False)
    try:
        db.backup(force=True)
        assert False
    except RuntimeError:
        pass
    assert not [f for f in os.listdir(db.resolve_backup_dir()) if f.startswith("data-")]
