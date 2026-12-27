"""End-to-end tests of scripts/marzban-update.sh with a fake docker daemon and a fake GitHub API.
The migration really runs (alembic on a copy of an OLD database), so user data safety is exercised for real.
Not covered here (needs a real daemon): the actual `docker build`, container swap timing, systemd units."""
import hashlib
import http.server
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import tarfile
import threading
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "marzban-update.sh")
FAKE = os.path.join(ROOT, "tests", "fakes")
EXCLUDE = {".git", "node_modules", "__pycache__", ".pytest_cache", "build", "tests", ".update"}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def source_tree(dst, version, top=None):
    """copy of the repo (without heavy dirs) with the given VERSION"""
    def ignore(d, names):
        return [n for n in names if n in EXCLUDE or n.endswith((".pyc", ".sqlite3", ".db"))]
    shutil.copytree(ROOT, dst, ignore=ignore, dirs_exist_ok=True)
    open(os.path.join(dst, "VERSION"), "w").write(version + "\n")


@pytest.fixture(scope="module")
def tree(tmp_path_factory):
    d = tmp_path_factory.mktemp("srcs")
    new = d / "new"
    source_tree(str(new), "9.9.9")
    return new


def make_tgz(src_dir, top="marzban-hysteria2-9.9.9", extra=None):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as tf:
        tf.add(src_dir, arcname=top)
        for name, data, kind in (extra or []):
            ti = tarfile.TarInfo(name)
            if kind == "file":
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            else:
                ti.type = tarfile.SYMTYPE
                ti.linkname = data
                tf.addfile(ti)
    return buf.getvalue()


class GH(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture()
def github(tree):
    cfg = {"tag": "v9.9.9", "tgz": make_tgz(str(tree)), "sha": None, "status": 200, "no_release": False}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            base = f"http://127.0.0.1:{srv.server_port}"
            if cfg["status"] != 200:
                self.send_response(cfg["status"]); self.end_headers(); return
            if self.path.endswith("/releases/latest"):
                if cfg["no_release"]:
                    self.send_response(404); self.end_headers(); return
                body = json.dumps({"tag_name": cfg["tag"], "assets": [
                    {"name": "m.tar.gz", "browser_download_url": base + "/dl/m.tar.gz"},
                    {"name": "m.tar.gz.sha256", "browser_download_url": base + "/dl/m.tar.gz.sha256"}]}).encode()
            elif self.path == "/dl/m.tar.gz":
                body = cfg["tgz"]
            elif self.path == "/dl/m.tar.gz.sha256":
                body = ((cfg["sha"] or hashlib.sha256(cfg["tgz"]).hexdigest()) + "  m.tar.gz\n").encode()
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    srv = GH(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cfg["url"] = f"http://127.0.0.1:{srv.server_port}"
    yield cfg
    srv.shutdown()


class Env:
    def __init__(self, tmp, github):
        self.tmp = tmp
        self.app = tmp / "opt" / "marzban"
        self.data = tmp / "data"
        self.fake = tmp / "fake"
        self.port = free_port()
        self.gh = github
        for p in (self.app, self.data, self.fake):
            p.mkdir(parents=True)
        source_tree(str(self.app / "src"), "1.0.0")
        # the installed (old) version predates the device-limit migration
        for mig in ("h2c3d4e5f6a7_device_limit.py", "h2d4e5f6a7b8_groups.py"):
            os.remove(self.app / "src" / "app" / "db" / "migrations" / "versions" / mig)
        (self.app / ".env").write_text(f'SQLALCHEMY_DATABASE_URL = "sqlite:////var/lib/marzban/db.sqlite3"\nUVICORN_PORT = {self.port}\n')
        (self.app / "docker-compose.yml").write_text("services:\n  marzban:\n    build:\n      context: ./src\n    image: marzban-hysteria2:1.0.0\n    restart: always\n")
        shutil.copy(os.path.join(ROOT, "xray_config.json"), self.data / "xray_config.json")
        # an OLD database: schema before the device-limit migration, with real users
        e = {**os.environ, "SQLALCHEMY_DATABASE_URL": f"sqlite:///{self.data}/db.sqlite3"}
        subprocess.run(["alembic", "upgrade", "h2b2c3d4e5f6"], cwd=ROOT, env=e, check=True, capture_output=True)
        con = sqlite3.connect(self.data / "db.sqlite3")
        con.execute("INSERT INTO admins (username, hashed_password, created_at, is_sudo) VALUES ('root','x',datetime('now'),1)")
        for i in range(25):
            con.execute("INSERT INTO users (username, status, used_traffic, created_at, data_limit_reset_strategy, sub_revoked_at) VALUES (?, 'active', 0, datetime('now'), 'no_reset', NULL)", (f"user{i}",))
        con.commit(); con.close()
        self.fake_env = {**os.environ, "APP_DIR": str(self.app), "DATA_DIR": str(self.data), "FAKE_DOCKER_DIR": str(self.fake),
                         "PATH": f"{FAKE}:{os.environ['PATH']}", "UPDATE_API_BASE": github["url"], "UPDATE_ALLOW_HTTP": "1",
                         "UPDATE_STABLE_SECONDS": "1", "UPDATE_HEALTH_TIMEOUT": "15", "UPDATE_JITTER": "1", "UPDATE_LANG": "tr", "BIN_DIR": str(tmp / "bin"), "SYSTEMD_DIR": str(tmp / "sd")}
        # the "running" 1.0.0 container, using the fake image built from the installed source
        subprocess.run(["docker", "build", "-t", "marzban-hysteria2:1.0.0", str(self.app / "src")], env=self.fake_env, check=True)
        subprocess.run(["docker", "compose", "-f", str(self.app / "docker-compose.yml"), "-p", "marzban", "up", "-d"], env=self.fake_env, check=True)
        (tmp / "bin").mkdir()

    def run(self, *args, **extra):
        env = {**self.fake_env, **{k: str(v) for k, v in extra.items()}}
        return subprocess.run(["bash", SCRIPT, *args], env=env, capture_output=True, text=True, timeout=600)

    def conf(self, **kw):
        base = {"UPDATE_REPO": "o/r", "UPDATE_CHANNEL": "release", "UPDATE_BRANCH": "main", "UPDATE_AUTO": "on", "UPDATE_KEEP": "5",
                "UPDATE_PROXY": "", "UPDATE_TOKEN": "", "UPDATE_PANEL_APPLY": "on"}
        base.update(kw)
        (self.app / "update.conf").write_text("".join(f"{k}={v}\n" for k, v in base.items()))

    def state(self):
        return json.load(open(self.data / "update" / "state.json"))

    def version(self):
        return (self.app / "src" / "VERSION").read_text().strip()

    def users(self):
        con = sqlite3.connect(self.data / "db.sqlite3")
        n = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        rev = con.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        con.close()
        return n, rev

    def docker_state(self):
        return json.load(open(self.fake / "state.json"))

    def healthy(self):
        import urllib.request
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{self.port}/dashboard/", timeout=2).status == 200
        except Exception:
            return False

    def compose_tag(self):
        return [l for l in (self.app / "docker-compose.yml").read_text().splitlines() if "image:" in l][0].split("image:")[1].strip()


@pytest.fixture()
def env(tmp_path, github):
    e = Env(tmp_path, github)
    yield e
    subprocess.run(["docker", "compose", "-f", str(e.app / "docker-compose.yml"), "-p", "marzban", "stop", "marzban"], env=e.fake_env)


def test_no_repo_configured(env):
    r = env.run("check")
    assert r.returncode == 0 and "ayarlı değil" in r.stdout
    assert env.state()["configured"] is False


def test_check_up_to_date_says_yok(env):
    env.conf(); env.gh["tag"] = "v1.0.0"
    r = env.run("check")
    assert r.returncode == 0 and "Güncelleme yok" in r.stdout and "1.0.0" in r.stdout
    assert env.state()["update_available"] is False


def test_check_no_release_yet(env):
    env.conf(); env.gh["no_release"] = True
    r = env.run("check")
    assert r.returncode == 0 and "yok" in r.stdout


def test_check_update_available(env):
    env.conf()
    r = env.run("check")
    assert r.returncode == 10 and "1.0.0 -> 9.9.9" in r.stdout
    st = env.state()
    assert st["update_available"] is True and st["latest"] == "9.9.9"
    assert env.version() == "1.0.0"          # a check never changes anything


def test_check_unreachable_changes_nothing(env):
    env.conf(); env.gh["status"] = 500
    r = env.run("check")
    assert r.returncode == 3 and "ulaşılamadı" in r.stdout
    assert env.version() == "1.0.0" and env.healthy()


def test_apply_success_keeps_all_users_and_migrates(env):
    env.conf()
    before = env.users()
    assert before[0] == 25
    r = env.run("apply")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Güncellendi: 1.0.0 -> 9.9.9" in r.stdout
    n, rev = env.users()
    assert n == 25                              # every user survived
    assert rev == "h4f6a7b8c9d0" != before[1]   # and the new migration was applied
    assert env.version() == "9.9.9" and env.compose_tag() == "marzban-hysteria2:9.9.9"
    assert env.healthy() and env.docker_state()["running"] == "marzban-hysteria2:9.9.9"
    st = env.state()
    assert st["last_result"] == "ok" and st["current"] == "9.9.9" and st["status"] == "idle"
    backups = list((env.app / "update-backups").glob("pre-update-*"))
    assert len(backups) == 1 and (backups[0] / "db.sqlite3").exists() and (backups[0] / ".env").exists()
    con = sqlite3.connect(backups[0] / "db.sqlite3")   # the backup is the OLD, untouched schema
    assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 25
    assert list(env.app.glob("src.prev-1.0.0-*"))      # the previous source is kept
    r2 = env.run("check")
    assert r2.returncode == 0 and "Güncelleme yok" in r2.stdout   # now current


def test_panel_stays_up_while_building(env):
    env.conf()
    results = []
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            results.append(env.healthy()); time.sleep(0.2)
    t = threading.Thread(target=poll); t.start()
    r = env.run("apply", FAKE_BUILD_SECONDS=4)
    stop.set(); t.join()
    assert r.returncode == 0, r.stdout + r.stderr
    # the build takes 4 s and must not interrupt serving; the only gap allowed is the swap at the very end
    first_down = results.index(False) if False in results else len(results)
    assert first_down >= 15, f"panel was down during the build: {results}"
    tail = results[first_down:]
    assert tail[-1] is True                      # and it is serving again at the end
    assert len(results) > 20


def test_failed_health_rolls_back_without_touching_data(env):
    env.conf()
    r = env.run("apply", FAKE_UNHEALTHY_TAG="marzban-hysteria2:9.9.9")
    assert r.returncode == 1 and "BAŞARISIZ" in r.stderr + r.stdout
    assert env.version() == "1.0.0" and env.compose_tag() == "marzban-hysteria2:1.0.0"
    assert env.healthy() and env.docker_state()["running"] == "marzban-hysteria2:1.0.0"
    assert env.users()[0] == 25
    assert env.state()["last_result"] in ("rolled_back",)


def test_build_failure_changes_nothing(env):
    env.conf()
    r = env.run("apply", FAKE_FAIL_BUILD=1)
    assert r.returncode == 1 and "hiçbir şey değişmedi" in r.stderr + r.stdout
    assert env.version() == "1.0.0" and env.compose_tag() == "marzban-hysteria2:1.0.0"
    assert env.healthy() and env.users() == (25, env.users()[1])
    assert env.state()["last_result"] == "aborted"
    assert not list((env.app / ".update").glob("staging-*"))


def test_migration_rehearsal_failure_never_touches_live_db(env):
    env.conf()
    rev = env.users()[1]
    r = env.run("apply", FAKE_FAIL_MIGRATE=1)
    assert r.returncode == 1 and "rehearsal" in (r.stderr + r.stdout).lower()
    assert env.users() == (25, rev)
    assert env.version() == "1.0.0" and env.healthy()


def test_sha256_mismatch_is_rejected(env):
    env.conf(); env.gh["sha"] = "0" * 64
    r = env.run("apply")
    assert r.returncode == 1 and "sha256" in r.stderr + r.stdout
    assert env.version() == "1.0.0"


@pytest.mark.parametrize("extra", [
    [("../evil.txt", b"x", "file")],
    [("marzban-hysteria2-9.9.9/link", "/etc/passwd", "link")],
    [("/abs/evil", b"x", "file")],
])
def test_malicious_archive_rejected(env, tree, extra):
    env.conf(); env.gh["tgz"] = make_tgz(str(tree), extra=extra)
    r = env.run("apply")
    assert r.returncode == 1, r.stdout + r.stderr
    assert env.version() == "1.0.0" and env.healthy() and not (env.tmp / "evil.txt").exists()


def test_version_must_match_tag(env):
    env.conf(); env.gh["tag"] = "v9.9.8"     # the archive says 9.9.9
    r = env.run("apply")
    assert r.returncode == 1 and env.version() == "1.0.0"


def test_second_update_is_blocked_by_lock(env):
    env.conf()
    p = subprocess.Popen(["bash", SCRIPT, "apply"], env={**env.fake_env, "FAKE_BUILD_SECONDS": "4"}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(1.5)
    r = env.run("apply")
    assert r.returncode == 4 and "sürüyor" in r.stdout
    p.communicate(timeout=300)


def test_auto_respects_switch_off(env):
    env.conf(UPDATE_AUTO="off")
    r = env.run("auto")
    assert r.returncode == 0 and env.version() == "1.0.0"
    env.conf(UPDATE_AUTO="on")
    r = env.run("auto")
    assert r.returncode == 0 and env.version() == "9.9.9"


def test_manual_rollback(env):
    env.conf()
    assert env.run("apply").returncode == 0
    r = env.run("rollback")
    assert r.returncode == 0, r.stdout + r.stderr
    assert env.version() == "1.0.0" and env.healthy() and env.users()[0] == 25


def test_panel_requests_are_validated(env):
    env.conf(UPDATE_REPO="")
    req = env.data / "update" / "request"
    req.parent.mkdir(exist_ok=True)
    req.write_text("set-repo ../../etc/passwd\n")
    env.run("handle-request")
    assert "UPDATE_REPO=\n" in (env.app / "update.conf").read_text() and not req.exists()
    req.write_text("set-repo acme/panel channel=release auto=off\n")
    env.run("handle-request")
    conf = (env.app / "update.conf").read_text()
    assert "UPDATE_REPO=acme/panel" in conf and "UPDATE_AUTO=off" in conf
    req.write_text("rm -rf /\n")
    r = env.run("handle-request")
    assert r.returncode == 0 and not req.exists()
    req.write_text("tune turbo\n")                     # unknown profile is ignored
    env.run("handle-request")
    assert env.version() == "1.0.0"


def test_set_repo_cli_rejects_bad_input(env):
    assert env.run("set-repo", "not a repo").returncode != 0
    assert env.run("set-repo", "a/b", "--channel", "weird").returncode != 0
    assert env.run("set-repo", "a/b", "--channel", "branch", "--branch", "dev").returncode == 0
    assert "UPDATE_CHANNEL=branch" in (env.app / "update.conf").read_text()


def test_nightly_run_does_not_repeat_a_broken_version(env):
    env.conf()
    assert env.run("auto", FAKE_UNHEALTHY_TAG="marzban-hysteria2:9.9.9").returncode is not None
    assert env.version() == "1.0.0" and env.healthy()
    n = len(env.docker_state()["log"])
    env.run("auto")
    assert env.version() == "1.0.0" and not any(x.startswith("build") for x in env.docker_state()["log"][n:])
    assert env.run("apply").returncode == 0 and env.version() == "9.9.9"        # a person can still decide to try again


def test_panel_cannot_choose_another_repository_when_applying_from_the_panel_is_off(env):
    env.conf(UPDATE_PANEL_APPLY="off")
    req = env.data / "update" / "request"
    req.parent.mkdir(exist_ok=True)
    req.write_text("set-repo evil/panel channel=release auto=on\n")
    env.run("handle-request")
    assert "UPDATE_REPO=o/r" in (env.app / "update.conf").read_text()
