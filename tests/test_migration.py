"""The Hysteria 2 migration must keep existing users/proxies intact (and be reversible)."""
import os
import sqlite3
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def alembic(db, *args):
    env = {**os.environ, "SQLALCHEMY_DATABASE_URL": f"sqlite:///{db}"}
    return subprocess.run(["alembic", *args], cwd=ROOT, env=env, capture_output=True, text=True)


def test_upgrade_preserves_existing_rows_and_downgrade_is_clean():
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "m.sqlite3")
        assert alembic(db, "upgrade", "2b231de97dc3").returncode == 0
        con = sqlite3.connect(db)
        con.execute("INSERT INTO users (username, status, used_traffic, created_at) VALUES ('old_user','active',123,'2026-01-01')")
        uid = con.execute("SELECT id FROM users").fetchone()[0]
        con.execute("INSERT INTO proxies (user_id, type, settings) VALUES (?, 'VLESS', '{\"id\": \"abc\", \"flow\": \"\"}')", (uid,))
        con.execute("INSERT INTO proxies (user_id, type, settings) VALUES (?, 'Shadowsocks', '{\"password\": \"pw\", \"method\": \"chacha20-ietf-poly1305\"}')", (uid,))
        con.commit()
        con.close()

        r = alembic(db, "upgrade", "head")
        assert r.returncode == 0, r.stderr
        con = sqlite3.connect(db)
        rows = dict(con.execute("SELECT type, settings FROM proxies").fetchall())
        assert set(rows) == {"VLESS", "Shadowsocks"} and '"abc"' in rows["VLESS"]       # credentials untouched
        assert con.execute("SELECT used_traffic FROM users").fetchone()[0] == 123
        con.execute("INSERT INTO proxies (user_id, type, settings) VALUES (?, 'Hysteria2', '{\"password\": \"hy2pass123\"}')", (uid,))
        con.commit()
        con.close()

        r = alembic(db, "downgrade", "2b231de97dc3")
        assert r.returncode == 0, r.stderr
        con = sqlite3.connect(db)
        assert {t for (t,) in con.execute("SELECT type FROM proxies")} == {"VLESS", "Shadowsocks"}
        names = {n for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "hysteria2_settings" not in names and "hysteria2_user_stats" not in names
        assert alembic(db, "upgrade", "head").returncode == 0                          # re-runnable
