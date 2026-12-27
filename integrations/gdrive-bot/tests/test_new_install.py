"""A new installation (empty database) must keep every link that was handed out before, and must not fight with another
installation that is still running on the same Google Drive."""
import asyncio, datetime, hashlib, json, os, sys, tempfile

tmp = tempfile.mkdtemp()
os.environ["MZBOT_DB_PATH"] = os.path.join(tmp, "data.db")
os.environ["MZBOT_CONFIG"] = os.path.join(tmp, "config.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db              # noqa: E402
import pytest          # noqa: E402
import recover_links   # noqa: E402
import sync            # noqa: E402


class Drive:
    def __init__(self): self.files, self.owner, self.names, self.n = {}, {}, {}, 0
    def put(self, fid, name, content=b"old", owner=None): self.files[fid], self.names[fid], self.owner[fid] = content, name, owner
    def list_files(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        out = {f: {"name": self.names[f], "md5": hashlib.md5(c).hexdigest(), "trashed": False, "created": f, "modified": now.isoformat(),
                   "owner": self.owner[f]} for f, c in self.files.items()}
        for f, age in getattr(self, "leases", {}).items():
            out["lease" + f] = {"name": sync.GDrive.LEASE + f, "md5": "", "trashed": False, "created": "", "owner": f,
                                "modified": (now - datetime.timedelta(minutes=age)).isoformat()}
        return out
    def upload_new(self, name, content): self.n += 1; self.put(f"N{self.n}", name, content); return f"N{self.n}"
    def ensure_live(self, fid): return fid in self.files
    def update_content(self, fid, content): self.files[fid] = content
    def update_or_create(self, fid, name, content): self.files[fid] = content; return fid, False


USER = {"username": "ali", "status": "active", "links": ["vless://x@h:443#a"], "expire": 0, "data_limit": 0}


@pytest.fixture(autouse=True)
def empty_database(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "data.db"))
    db.init(force=True)


def one(gd, name="ali"):
    index = asyncio.run(sync._drive_index(gd))
    return asyncio.run(sync._sync_one(gd, "K", name, {**USER, "username": name}, db.get(name), index=index))


def test_links_from_the_recovery_list_are_reused_not_replaced(tmp_path):
    gd = Drive(); gd.put("OLDLINK", "renamed-by-hand.txt")
    (tmp_path / "recovery_links.json").write_text(json.dumps([["ali", "OLDLINK"]]))
    assert recover_links.import_all() == 1
    one(gd)
    assert db.get("ali")["drive_file_id"] == "OLDLINK" and gd.n == 0 and gd.files["OLDLINK"] != b"old"


def test_without_any_list_the_file_on_drive_is_found_by_name():
    gd = Drive(); gd.put("OLDLINK", "ali.txt")
    one(gd)
    assert db.get("ali")["drive_file_id"] == "OLDLINK" and gd.n == 0


def test_files_of_a_stopped_installation_are_taken_over():
    gd = Drive(); gd.put("OLDLINK", "ali.txt", owner="oldserver"); gd.leases = {"oldserver": sync.LEASE_ALIVE_MIN + 5}
    one(gd)
    assert db.get("ali")["drive_file_id"] == "OLDLINK" and gd.n == 0


def test_files_of_a_running_installation_are_left_alone():
    gd = Drive(); gd.put("THEIRS", "ali.txt", owner="oldserver"); gd.leases = {"oldserver": 1}
    one(gd)
    assert gd.files["THEIRS"] == b"old" and db.get("ali")["drive_file_id"] != "THEIRS"
    db.upsert("veli", "V", None, "l"); gd.put("V", "veli.txt", owner="oldserver")
    with pytest.raises(sync.LinkLocked):
        one(gd, "veli")
    assert gd.files["V"] == b"old"
    gd.leases = {"oldserver": sync.LEASE_ALIVE_MIN + 5}                    # the old server was switched off: same link, new content
    one(gd, "veli")
    assert db.get("veli")["drive_file_id"] == "V" and gd.files["V"] != b"old"


def test_a_new_user_with_a_reused_id_does_not_inherit_the_link_of_a_deleted_one():
    class G(Drive):
        def rename_file(self, *a): raise AssertionError("must not rename")
    db.upsert("silinen", "S", None, "l", marzban_id=9)
    ctx = {"linked": True, "id_by_name": {"silinen": 9}, "name_by_id": {9: "silinen"}, "created": {9: "2026-01-01"}, "happ": {}}
    asyncio.run(sync.apply_renames(G(), ctx))
    ctx = {"linked": True, "id_by_name": {"yeni": 9}, "name_by_id": {9: "yeni"}, "created": {9: "2026-05-05"}, "happ": {}}
    assert asyncio.run(sync.apply_renames(G(), ctx)) == 0
    assert db.get("silinen") and not db.get("yeni")
