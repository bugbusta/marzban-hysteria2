import time


def test_long_poll_waits_then_returns_and_changes_return_at_once(client, auth):
    first = client.get("/api/google-api/poll", headers=auth).json()
    q = {"rev": first["revision"], "feed": first["seq"], "ev": first["ev"], "boot": first["boot"]}
    t = time.monotonic()
    r = client.get("/api/google-api/poll", headers=auth, params={**q, "wait": 2})
    assert r.status_code == 200 and 1.5 <= time.monotonic() - t < 5          # nothing changed: held ~2 s
    assert not r.json()["settings_changed"] and not r.json()["usernames"]
    t = time.monotonic()
    r = client.get("/api/google-api/poll", headers=auth, params={**q, "rev": q["rev"] + 99, "wait": 10})
    assert time.monotonic() - t < 2 and r.json()["settings_changed"]         # a change answers immediately
    r = client.get("/api/google-api/poll", headers=auth, params={**q, "boot": "other", "wait": 10})
    assert r.json()["reset"] is True                                         # restart detected at once
