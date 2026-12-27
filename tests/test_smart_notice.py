import time
from types import SimpleNamespace as NS
from app.google_api.drive_lines import smart_notice

G = 1024 ** 3


def u(**k):
    base = dict(status="active", expire=0, data_limit=0, used_traffic=0)
    base.update(k)
    return NS(**base)


def test_rules_priority_and_languages():
    now = time.time()
    assert smart_notice(u()) == ""
    assert "gutardy" in smart_notice(u(status="expired"))
    assert "doldu" in smart_notice(u(status="limited"), lang="tr")
    assert "3 gün" in smart_notice(u(expire=now + 2.5 * 86400), now=now, lang="tr")
    assert "sagat" in smart_notice(u(expire=now + 5 * 3600), now=now)
    assert smart_notice(u(expire=now + 30 * 86400), now=now) == ""
    assert "%95" in smart_notice(u(data_limit=100 * G, used_traffic=95 * G), lang="tr")
    assert smart_notice(u(data_limit=100 * G, used_traffic=50 * G)) == ""
    # most urgent wins: expiring soon is shown before quota
    assert "gün" in smart_notice(u(expire=now + 86400 * 2, data_limit=100 * G, used_traffic=99 * G), now=now, lang="tr")
