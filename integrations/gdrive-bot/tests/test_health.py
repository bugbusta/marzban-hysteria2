"""Health messages: in the operator's language, and the same problem is not repeated at every check."""
import asyncio, os, re, sys, tempfile
from types import SimpleNamespace

tmp = tempfile.mkdtemp()
os.environ["MZBOT_DB_PATH"] = os.path.join(tmp, "data.db")
os.environ["MZBOT_CONFIG"] = os.path.join(tmp, "config.json")
BOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BOT)
import bot_health as h   # noqa: E402
import config            # noqa: E402


def test_every_check_of_the_panel_is_explained_in_both_languages():
    src = open(os.path.join(BOT, "..", "..", "app", "doctor.py"), encoding="utf-8").read()
    names = {n.split("{")[0].strip() for n in re.findall(r'_r\(f?"([^"]+)"', src)} - {"resources"}
    for table in h.MEANING.values():
        assert not [n for n in names if not any(n.startswith(k) for k in table)]
    assert h.meaning("hysteria 2 interruptions") != h.meaning("hysteria 2") and h.meaning("memory budget") != h.meaning("memory")


def test_same_problem_is_told_once_a_day(monkeypatch):
    config.save({**config.load(), "marzban_username": "google-bot", "admin_ids": [7]})
    sent, now = [], [1000.0]

    async def send_message(uid, text): sent.append(text)
    app = SimpleNamespace(bot=SimpleNamespace(send_message=send_message))
    monkeypatch.setattr(h.time, "time", lambda: now[0] + 10 ** 9)

    def check(ok, text):
        async def report(): return ok, text
        monkeypatch.setattr(h, "report", report)
        asyncio.run(h.scheduled_health(app))
        now[0] += 7200
    check(False, "memory: 90 MiB"); check(False, "memory: 85 MiB")
    assert len(sent) == 1
    check(False, "disk: 1 MiB"); assert len(sent) == 2                      # another problem: told at once
    check(True, "ok"); check(False, "disk: 1 MiB"); assert len(sent) == 3    # came back after it was fixed
    now[0] += 86400; check(False, "disk: 1 MiB"); assert len(sent) == 4
