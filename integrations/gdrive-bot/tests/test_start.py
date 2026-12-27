"""/start on a bot that was installed together with the panel: the menu, not the old setup wizard."""
import asyncio, os, sys, tempfile
from types import SimpleNamespace

tmp = tempfile.mkdtemp()
os.environ["MZBOT_DB_PATH"] = os.path.join(tmp, "data.db")
os.environ["MZBOT_CONFIG"] = os.path.join(tmp, "config.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bot           # noqa: E402
import config        # noqa: E402
import db            # noqa: E402
import panel_link    # noqa: E402
from telegram.ext import ConversationHandler   # noqa: E402

LOGIN = dict(marzban_base_url="https://127.0.0.1:2096", marzban_username="google-bot", marzban_password="p")
DRIVE = dict(google_api_key="k", gdrive_oauth_refresh_token="r")


def say_start(uid, **cfg):
    db.init()
    config.save({**config.load(), "google_api_key": None, "gdrive_oauth_refresh_token": None, "marzban_base_url": None, "admin_ids": [7], **cfg})
    out = []

    async def reply_text(text, **k): out.append((text, bool(k.get("reply_markup"))))
    upd = SimpleNamespace(effective_user=SimpleNamespace(id=uid), message=SimpleNamespace(reply_text=reply_text), callback_query=None)
    return asyncio.run(bot.start(upd, SimpleNamespace(user_data={}))), out


def test_linked_bot_answers_with_the_menu_and_says_drive_is_missing():
    state, out = say_start(7, **LOGIN)
    assert state == ConversationHandler.END and out[0][1] and out[1][0] == bot.T["x_drive_missing"]


def test_no_drive_note_once_connected_and_strangers_are_refused():
    assert len(say_start(7, **LOGIN, **DRIVE)[1]) == 1
    assert say_start(8, **LOGIN)[1] == [(bot.T["not_admin"], False)]


def test_stand_alone_bot_still_gets_the_wizard():
    assert say_start(7)[0] == bot.SA_JSON


def test_panel_hears_from_a_bot_without_drive(monkeypatch):
    say_start(7, **LOGIN)
    seen = []

    async def sync_settings(): return {}
    async def heartbeat(cfg, *a, **k): seen.append(1)
    monkeypatch.setattr(panel_link, "sync_settings", sync_settings)
    monkeypatch.setattr(panel_link, "heartbeat", heartbeat)
    asyncio.run(bot.scheduled_panel(None))
    assert seen
