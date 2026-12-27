from app.utils import membudget


def test_status_and_relieve(client, auth):
    r = client.get("/api/google-api/memory", headers=auth)
    assert r.status_code == 200 and r.json()["rss_mb"] > 0 and r.json()["budget_mb"] >= 128
    called = []
    membudget.register(lambda: called.append(1))
    r = client.post("/api/google-api/memory/relieve", headers=auth)
    assert r.status_code == 200 and called


def test_pressure_levels(client, auth):
    try:
        r = client.put("/api/google-api/settings", headers=auth, json={"memory_budget_mb": 128, "memory_soft_pct": 40, "memory_hard_pct": 50})
        assert r.status_code == 200, r.text
        assert membudget.pressure() == 2            # the test process is far above 52 MB
        r = client.put("/api/google-api/settings", headers=auth, json={"memory_guard": False})
        assert membudget.pressure() == 0
        r = client.put("/api/google-api/settings", headers=auth, json={"memory_soft_pct": 90, "memory_hard_pct": 60})
        assert r.status_code in (400, 422)
    finally:
        client.put("/api/google-api/settings", headers=auth, json={"memory_guard": True, "memory_budget_mb": 560, "memory_soft_pct": 75, "memory_hard_pct": 90})
