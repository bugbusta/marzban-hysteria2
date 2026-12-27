"""End-to-end tests of install.sh with a fake docker daemon (SKIP_DEPS=1). Real: backup, restore, alembic, file layout, compose
patching, old-Hysteria scan/cleanup. Simulated: containers and images, systemd. Needs bash + python3 + sqlite3 only."""
import os
import shutil
import sqlite3
import subprocess
import tarfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(ROOT, "install.sh")
FAKE = os.path.join(ROOT, "tests", "fakes")
EXCLUDE = {".git", "node_modules", "__pycache__", ".pytest_cache", "tests", ".update"}


@pytest.fixture(scope="module")
def src(tmp_path_factory):
    d = tmp_path_factory.mktemp("isrc") / "src"

    def ignore(_d, names):
        return [n for n in names if n in EXCLUDE or n.endswith((".pyc", ".sqlite3", ".db"))]
    shutil.copytree(ROOT, d, ignore=ignore)
    return str(d)


def old_db(path, rev=None, users=7):
    """a database as an older Marzban would have it: migrated by the real alembic, then filled with users"""
    env = {**os.environ, "SQLALCHEMY_DATABASE_URL": "sqlite:///" + path}
    subprocess.run(["alembic", "upgrade", "head"], cwd=ROOT, env=env, check=True, capture_output=True)
    c = sqlite3.connect(path)
    c.execute("insert into admins(username,hashed_password,created_at,is_sudo) values('root','x',datetime('now'),1)")
    for i in range(users):
        c.execute("insert into users(username,status,used_traffic,created_at) values(?, 'active', 0, datetime('now'))", ("u%d" % i,))
    if rev:
        c.execute("update alembic_version set version_num=?", (rev,))
    c.commit()
    c.close()


class Box:
    def __init__(self, tmp):
        self.t = str(tmp)
        for n in ("opt", "lib", "bin", "bk", "sd", "fk"):
            os.makedirs(os.path.join(self.t, n), exist_ok=True)
        self.app = os.path.join(self.t, "opt", "marzban")
        self.data = os.path.join(self.t, "lib", "marzban")
        self.bk = os.path.join(self.t, "bk")

    def env(self, **kw):
        e = {**os.environ, "PATH": FAKE + os.pathsep + os.environ["PATH"], "SKIP_DEPS": "1", "INSTALL_DIR": os.path.join(self.t, "opt"),
             "DATA_ROOT": os.path.join(self.t, "lib"), "BIN_DIR": os.path.join(self.t, "bin"), "BACKUP_ROOT": self.bk,
             "SYSTEMD_DIR": os.path.join(self.t, "sd"), "NO_SYSTEMD": "1", "FAKE_DOCKER_DIR": os.path.join(self.t, "fk"),
             "DATA_DIR": self.data, "APP_DIR": self.app, "UPDATE_LANG": "en",
             "H2_SCAN_ROOT": os.path.join(self.t, "emptyroot")}   # never scan/clean the real host
        e.update(kw)
        return e

    def run(self, src, *args, env=None, inp=None):
        return subprocess.run(["bash", INSTALL, "--yes", "--no-hysteria-setup", "--no-tune", "--keep-ipv6", "--source", src, *args],
                              env=env or self.env(), capture_output=True, text=True, timeout=240, input=inp)

    def old_marzban(self, rev=None, users=7):
        os.makedirs(self.app)
        os.makedirs(os.path.join(self.data, "certs"))
        open(os.path.join(self.data, "certs", "c.pem"), "w").write("CERT")
        open(os.path.join(self.data, "xray_config.json"), "w").write('{"inbounds": []}')
        old_db(os.path.join(self.data, "db.sqlite3"), rev, users)
        open(os.path.join(self.app, ".env"), "w").write('UVICORN_PORT = 18999\nSQLALCHEMY_DATABASE_URL = "sqlite:////var/lib/marzban/db.sqlite3"\nSUDO_USERNAME = "admin"\nSUDO_PASSWORD = "keepme"\n')
        open(os.path.join(self.app, "docker-compose.yml"), "w").write(
            "services:\n  marzban:\n    image: gozargah/marzban:v0.8.4\n    restart: always\n    env_file: .env\n    network_mode: host\n"
            "    volumes:\n      - /var/lib/marzban:/var/lib/marzban\n")


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    subprocess.run(["pkill", "-f", "http.server 18999"], capture_output=True)


def users(path):
    return sqlite3.connect(path).execute("select count(*) from users").fetchone()[0]


def test_fresh_install_lays_out_everything(box, src):
    r = box.run(src)
    assert r.returncode == 0, r.stdout + r.stderr
    for f in ("marzban", "marzban-update", "marzban-tune", "marzban-diagnose"):
        assert os.access(os.path.join(box.t, "bin", f), os.X_OK), f
    compose = open(os.path.join(box.app, "docker-compose.yml")).read()
    ver = open(os.path.join(ROOT, "VERSION")).read().strip()
    assert "image: marzban-hysteria2:%s" % ver in compose
    assert "nofile" in compose and "max-size" in compose
    assert os.path.exists(os.path.join(box.data, "update", "helper"))
    assert "empty field" in r.stdout or "no update repository" in r.stdout


def test_install_over_existing_keeps_users_and_backs_up(box, src):
    box.old_marzban()
    r = box.run(src)
    assert r.returncode == 0, r.stdout + r.stderr
    backups = [f for f in os.listdir(box.bk) if f.startswith("pre-install-")]
    assert len(backups) == 1
    with tarfile.open(os.path.join(box.bk, backups[0])) as tf:
        names = tf.getnames()
    assert any(n.endswith("db_backup.sqlite") for n in names) and any(n.endswith(".env") for n in names)
    assert users(os.path.join(box.data, "db.sqlite3")) == 7          # users carried over
    assert open(os.path.join(box.data, "certs", "c.pem")).read() == "CERT"
    env = open(os.path.join(box.app, ".env")).read()
    assert "keepme" in env and "18999" in env                         # panel credentials and port preserved
    compose = open(os.path.join(box.app, "docker-compose.yml")).read()
    assert "gozargah" not in compose and "marzban-hysteria2:" in compose
    assert sqlite3.connect(os.path.join(box.data, "db.sqlite3")).execute("select version_num from alembic_version").fetchone()


def test_newer_database_is_refused_and_nothing_changes(box, src):
    box.old_marzban(rev="ffffffffffff")
    before = open(os.path.join(box.app, "docker-compose.yml")).read()
    r = box.run(src)
    assert r.returncode != 0
    assert "downgrade" in (r.stdout + r.stderr)
    assert open(os.path.join(box.app, "docker-compose.yml")).read() == before
    assert not os.path.isdir(box.bk) or not os.listdir(box.bk)
    assert users(os.path.join(box.data, "db.sqlite3")) == 7


def test_existing_is_upgraded_automatically_without_any_question(box, src):
    box.old_marzban()
    cmd = ["bash", INSTALL, "--no-hysteria-setup", "--no-tune", "--source", src]
    r = subprocess.run(cmd, env=box.env(), capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                       preexec_fn=os.setsid)
    # no terminal, no -y: the user wants zero questions; a backup is taken and the users survive
    assert r.returncode == 0, r.stdout + r.stderr
    assert any(f.startswith("pre-install-") for f in os.listdir(box.bk))
    assert users(os.path.join(box.data, "db.sqlite3")) == 7


def test_fresh_install_never_asks_about_backups(box, src):
    cmd = ["bash", INSTALL, "--no-hysteria-setup", "--no-tune", "--source", src]
    r = subprocess.run(cmd, env=box.env(), capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                       preexec_fn=os.setsid)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "Do you have a Marzban backup" not in r.stdout + r.stderr


def test_backup_archives_are_found_by_scan_not_asked_for(box, src):
    root = os.path.join(box.t, "fakeroot2")
    os.makedirs(root + "/backups")
    open(root + "/backups/backup_1.tar.gz", "wb").write(b"x")
    fn = subprocess.run(["awk", "/^scan_backups\\(\\)/,/^}/", INSTALL], capture_output=True, text=True).stdout
    out = subprocess.run(["bash", "-c", fn + f'\nBACKUP_ROOT=/nonexistent H2_SCAN_ROOT={root} scan_backups'],
                         capture_output=True, text=True, timeout=60)
    assert "backup_1.tar.gz" in out.stdout, out.stdout + out.stderr


def test_repo_flag_rejects_garbage(box, src):
    cmd = ["bash", INSTALL, "--repo", "not a repo", "--no-tune", "--no-hysteria-setup"]
    env = box.env(); env.pop("MARZBAN_H2_SRC", None)
    r = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL, cwd=box.t)
    assert "OWNER/NAME" in r.stdout + r.stderr   # rejected with a clear message


def test_update_repo_flag_is_saved(box, src):
    r = box.run(src, "--update-repo", "someone/their-repo", "--no-auto-update")
    assert r.returncode == 0, r.stdout + r.stderr
    conf = open(os.path.join(box.app, "update.conf")).read()
    assert "someone/their-repo" in conf and "off" in conf


def test_inactive_old_hysteria_is_backed_up_and_removed(box, src):
    root = os.path.join(box.t, "fakeroot")                     # H2_SCAN_ROOT keeps the scan away from the real host
    os.makedirs(root + "/opt/hysteria")
    open(root + "/opt/hysteria/config.yaml", "w").write("listen: :443\nauth:\n  password: secret\n")
    r = box.run(src, env=box.env(H2_SCAN_ROOT=root))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not os.path.exists(root + "/opt/hysteria")
    kept = [d for d in os.listdir(box.bk) if d.startswith("old-hysteria-")]
    assert kept and any(os.path.exists(os.path.join(box.bk, kept[0], d, "config.yaml")) for d in os.listdir(os.path.join(box.bk, kept[0])))


def test_keep_old_hysteria_flag_leaves_it(box, src):
    root = os.path.join(box.t, "fakeroot")
    os.makedirs(root + "/opt/hysteria")
    r = box.run(src, "--keep-old-hysteria", env=box.env(H2_SCAN_ROOT=root))
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.path.isdir(root + "/opt/hysteria")


def test_failed_build_leaves_the_running_old_stack_untouched(box, src):
    box.old_marzban()
    env = box.env(FORCE_PREBUILD="1", FAKE_FAIL_BUILD="1")
    r = box.run(src, env=env)
    assert r.returncode != 0
    assert "old Marzban was NOT touched" in r.stdout + r.stderr
    assert "had already been stopped" not in r.stdout + r.stderr
    assert users(os.path.join(box.data, "db.sqlite3")) == 7


def test_upgrade_repins_the_image_tag_of_an_earlier_edition(box, src):
    box.old_marzban()
    box.run(src)                                            # first install -> compose pins marzban-hysteria2:<VERSION>
    comp = os.path.join(box.app, "docker-compose.yml")
    txt = open(comp).read()
    import re
    open(comp, "w").write(re.sub(r"(image:\s*)marzban-hysteria2:\S+", r"\1marzban-hysteria2:0.0.1-old", txt))
    r = box.run(src)                                        # reinstall over it
    assert r.returncode == 0, r.stdout + r.stderr
    assert "0.0.1-old" not in open(comp).read()


# ---------------------------------------------------------------- Happ (Provider ID question, old patcher retired)
def env_value(box, key):
    for line in open(os.path.join(box.app, ".env")):
        if line.split("=")[0].strip() == key:
            return line.split("=", 1)[1].strip().strip('"')
    return None


def test_happ_id_flag_is_written_to_env(box, src):
    r = box.run(src, "--happ-id", "prov-ID_42")
    assert r.returncode == 0, r.stdout + r.stderr
    assert env_value(box, "HAPP_PROVIDER_ID") == "prov-ID_42"
    assert "Happ Provider ID: prov-ID_42" in r.stdout
    assert "marzban happ id NEW_ID" in r.stdout


def test_happ_id_flag_is_validated(box, src):
    for bad in ("a b", "abc", "x" * 65, "id;rm"):
        r = box.run(src, "--happ-id", bad)
        assert r.returncode != 0 and "invalid --happ-id" in r.stdout + r.stderr, bad
    assert not os.path.exists(os.path.join(box.app, ".env"))          # refused before anything was written


def test_no_happ_and_empty_answer_leave_it_off(box, src):
    r = box.run(src)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not env_value(box, "HAPP_PROVIDER_ID")
    assert "no Provider ID" in r.stdout
    box2 = Box(box.t + "_b")
    r = box2.run(src, "--no-happ", "--happ-id", "abcd")
    assert r.returncode == 0 and not env_value(box2, "HAPP_PROVIDER_ID")


def test_upgrade_keeps_provider_id_from_existing_env(box, src):
    box.old_marzban()
    with open(os.path.join(box.app, ".env"), "a") as f:
        f.write('HAPP_PROVIDER_ID = "keepme-77"\n')
    r = box.run(src)
    assert r.returncode == 0, r.stdout + r.stderr
    assert env_value(box, "HAPP_PROVIDER_ID") == "keepme-77"


def test_old_happ_patcher_is_found_switched_off_and_moved_aside(box, src, tmp_path):
    """An earlier marzban-happ setup: its Provider ID is reused, its timers are disabled (they would patch share.py a second
    time), and its files are moved, never deleted."""
    unit, conf, state, root = (tmp_path / n for n in ("units", "conf", "state", "root"))
    for d in (unit, conf, state, root, tmp_path / "sbin"):
        d.mkdir()
    (conf / "ayar.json").write_text('{"provider_id": "oldprov1", "satirlar": ["#x"], "abonelik_url": "https://e.example/sub/x"}')
    for n in ("marzban-happ.service", "marzban-happ.timer", "marzban-yama-bekci.timer", "marzban-service.timer"):
        (unit / n).write_text("[Unit]\n")
    (tmp_path / "sbin" / "marzban-happ").write_text("#!/bin/bash\n")
    log = tmp_path / "systemctl.log"
    fake = tmp_path / "systemctl"
    fake.write_text('#!/bin/bash\necho "$@" >>%s\n' % log)
    fake.chmod(0o755)
    env = box.env(HAPP_UNIT_DIR=str(unit), HAPP_OLD_CONF=str(conf), HAPP_OLD_STATE=str(state), HAPP_OLD_ROOT=str(root),
                  HAPP_OLD_SELF=str(tmp_path / "sbin" / "marzban-happ"), HAPP_SYSTEMCTL=str(fake))
    r = box.run(src, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert env_value(box, "HAPP_PROVIDER_ID") == "oldprov1"
    calls = log.read_text()
    for t in ("marzban-happ.timer", "marzban-yama-bekci.timer", "marzban-service.timer"):
        assert "disable --now " + t in calls, calls
    assert not list(unit.iterdir()) and not conf.exists() and not (tmp_path / "sbin" / "marzban-happ").exists()
    moved = [p for p in os.listdir(box.bk) if p.startswith("old-happ-patch-")]
    assert moved, os.listdir(box.bk)
    kept = os.listdir(os.path.join(box.bk, moved[0]))
    assert len(kept) == 7, kept                                       # script, config dir, state dir, 4 unit files: each under its own name
    cfg = [k for k in kept if k.endswith("conf")][0]
    assert "ayar.json" in os.listdir(os.path.join(box.bk, moved[0], cfg))
    assert any(k.endswith("marzban-happ.timer") for k in kept) and any(k.endswith("sbin__marzban-happ") for k in kept)


def test_private_files_go_to_the_data_directory_only_and_survive_a_second_run(box, src, tmp_path):
    mine = str(tmp_path / "pkg")
    shutil.copytree(src, mine)
    open(os.path.join(mine, "google_api_seed.json"), "w").write('{"enabled": true}')
    open(os.path.join(mine, "integrations", "gdrive-bot", "recovery_links.json"), "w").write('[["ali", "FILEID"]]')
    r = box.run(mine)
    assert r.returncode == 0, r.stdout + r.stderr
    seed, links = os.path.join(box.data, "google_api_seed.json"), os.path.join(box.data, "gdrive-bot", "recovery_links.json")
    for f in (seed, links):
        assert os.path.isfile(f) and oct(os.stat(f).st_mode & 0o777) == "0o600", f
    installed = os.path.join(box.app, "src")
    assert not os.path.exists(os.path.join(installed, "google_api_seed.json"))
    assert not os.path.exists(os.path.join(installed, "integrations", "gdrive-bot", "recovery_links.json"))
    r = box.run(installed)                                   # run again from the installed copy itself
    assert r.returncode == 0, r.stdout + r.stderr
    assert os.path.isfile(os.path.join(installed, "main.py")) and open(links).read() == '[["ali", "FILEID"]]'


# ---------------------------------------------------------------- nothing may get lost in a reinstall
def bot_db(box, links=3):
    """The Drive bot's own database, created by the bot's real code."""
    d = os.path.join(box.data, "gdrive-bot")
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, "data.db")
    code = ("import sys; sys.path.insert(0, %r); import db; db.init()" % os.path.join(ROOT, "integrations", "gdrive-bot"))
    subprocess.run(["python3", "-c", code], env={**os.environ, "MZBOT_DB_PATH": path, "MZBOT_CONFIG": os.path.join(d, "config.json")},
                   check=True, capture_output=True)
    c = sqlite3.connect(path)
    for i in range(links):
        c.execute("insert into subscriptions(username, drive_file_id) values(?, ?)", ("u%d" % i, "FILE%d" % i))
    c.commit(); c.close()
    return path


def drive_links(path):
    return dict(sqlite3.connect(path).execute("select username, drive_file_id from subscriptions").fetchall())


def give_keys(box):
    c = sqlite3.connect(os.path.join(box.data, "db.sqlite3"))
    for (uid,) in c.execute("select id from users").fetchall():
        c.execute("insert into proxies(user_id, type, settings) values(?, 'VLESS', ?)", (uid, '{"id": "uuid-%d", "flow": ""}' % uid))
    c.commit(); c.close()


def on_stop(box, sql):
    open(os.path.join(box.t, "fk", "on-stop.sh"), "w").write(
        "python3 - <<'PY'\nimport sqlite3\nc = sqlite3.connect(%r); c.execute(%r); c.commit()\nPY\n" % (os.path.join(box.data, "db.sqlite3"), sql))


def test_google_links_survive_reinstall_after_reinstall(box, src):
    """The healthy link database used to be taken for damaged (the check looked for a table only the panel has) and set aside."""
    box.old_marzban(); give_keys(box)
    path = bot_db(box)
    for _ in range(2):
        r = box.run(src)
        assert r.returncode == 0, r.stdout + r.stderr
        assert drive_links(path) == {"u0": "FILE0", "u1": "FILE1", "u2": "FILE2"}
        assert "damaged" not in r.stdout + r.stderr
        assert "7 users, 3 Google Drive links" in r.stdout


def test_user_added_while_the_image_was_building_is_kept(box, src):
    box.old_marzban()
    on_stop(box, "insert into users(username,status,used_traffic,created_at) values('late','active',0,datetime('now'))")
    r = box.run(src)
    assert r.returncode == 0, r.stdout + r.stderr
    names = [x[0] for x in sqlite3.connect(os.path.join(box.data, "db.sqlite3")).execute("select username from users")]
    assert "late" in names and len(names) == 8


def test_panel_that_does_not_start_brings_the_old_one_back(box, src):
    box.old_marzban(); give_keys(box)
    path = bot_db(box)
    before = open(os.path.join(box.app, "docker-compose.yml")).read()
    ver = open(os.path.join(ROOT, "VERSION")).read().strip()
    r = box.run(src, env=box.env(FAKE_UNHEALTHY_TAG="marzban-hysteria2:" + ver, PANEL_WAIT="4"))
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "The old Marzban is running again" in out, out
    assert open(os.path.join(box.app, "docker-compose.yml")).read() == before
    assert users(os.path.join(box.data, "db.sqlite3")) == 7 and len(drive_links(path)) == 3
    assert open(os.path.join(box.data, "certs", "c.pem")).read() == "CERT"


def test_verify_data_names_what_is_missing(box):
    box.old_marzban(); give_keys(box)
    old, new = os.path.join(box.data, "db.sqlite3"), os.path.join(box.t, "new.db")
    b_old, b_new = bot_db(box), os.path.join(box.t, "bot.db")

    def check(*sql, bot=()):
        shutil.copy(old, new); shutil.copy(b_old, b_new)
        for path, cmds in ((new, sql), (b_new, bot)):
            c = sqlite3.connect(path)
            [c.execute(x) for x in cmds]
            c.commit(); c.close()
        r = subprocess.run(["python3", "-I", os.path.join(ROOT, "scripts", "verify_data.py"), old, new, b_old, b_new], capture_output=True, text=True)
        assert "uuid-" not in r.stdout + r.stderr                 # never prints a key
        return r.returncode, r.stdout
    assert check()[0] == 0
    assert check("delete from users where username='u3'") == (1, "user u3 is missing\n")
    assert "keys changed" in check("update proxies set settings='{}' where user_id=2")[1]
    assert "creation date" in check("update users set created_at='2020-01-01' where username='u1'")[1]
    assert "Drive link of u2" in check(bot=["delete from subscriptions where username='u2'", "delete from link_history"])[1]
    assert check("update users set used_traffic=5", "update proxies set settings=json_set(settings,'$.flow','x')")[0] == 0
