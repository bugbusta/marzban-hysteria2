import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import spool


def users(n, start=0):
    return [{"username": f"u{i}", "links": ["vless://x"] * 3, "status": "active"} for i in range(start, start + n)]


def test_small_stays_in_memory():
    sp = spool.UserSpool(threshold=100)
    sp.extend(users(50))
    assert not sp.on_disk and len(sp) == 50 and len(list(sp)) == 50


def test_big_goes_to_disk_and_cleans_up():
    sp = spool.UserSpool(threshold=100)
    for k in range(5):
        sp.extend(users(60, k * 60))
    assert sp.on_disk and len(sp) == 300
    got = [u["username"] for u in sp]
    assert got == [f"u{i}" for i in range(300)]                 # order and content preserved
    assert sp.usernames() == set(got)
    path = sp._path
    assert os.path.exists(path)
    sp.close()
    assert not os.path.exists(path)
