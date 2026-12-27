"""Links survive: stale databases, removed users, old links."""
import asyncio, os, sys, tempfile

tmp = tempfile.mkdtemp()
os.environ["MZBOT_DB_PATH"] = os.path.join(tmp, "data.db")
os.environ["MZBOT_CONFIG"] = os.path.join(tmp, "config.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import db      # noqa: E402
import sync    # noqa: E402


class Drive:
    def __init__(self): self.files = {}; self.n = 0
    def upload_new(self, name, content):
        self.n += 1; fid = f"N{self.n}"; self.files[fid] = content; return fid
    def ensure_live(self, fid): return fid in self.files
    def update_content(self, fid, content): self.files[fid] = content
    def update_or_create(self, fid, name, content): self.files[fid] = content; return fid, False


USER = {"username": "ali", "status": "active", "links": ["vless://x@h:443#a"], "expire": 0, "data_limit": 0}


def run(c): return asyncio.run(c)


def test_old_and_new_links_both_get_content_and_user_keeps_link_after_removal():
    db.init(); gd = Drive()
    gd.files = {"OLD": b"stale", "NEW": b"stale"}
    db.upsert("ali", "NEW", None, "l", marzban_id=1)
    db.history_add("ali", "OLD")
    run(sync._sync_one(gd, "K", "ali", USER, db.get("ali")))
    run(sync._sync_aliases(gd, "ali", USER, [], None))
    assert gd.files["OLD"] == gd.files["NEW"] != b"stale"
    run(sync._retire(gd, "ali", db.get("ali"))); db.delete("ali")
    assert set(gd.files) == {"OLD", "NEW"} and gd.files["NEW"] == sync.RETIRED_CONTENT
    run(sync._sync_one(gd, "K", "ali", USER, db.get("ali")))
    assert db.get("ali")["drive_file_id"] in ("OLD", "NEW") and gd.n == 0


def test_panel_mirror_corrects_a_stale_database():
    db.init()
    db.upsert("veli", "STALE", None, "l", marzban_id=2)
    item = {"user_id": 2, "data": {"drive_file_id": "REAL", "aliases": ["OLDER"]}}
    assert db.merge_from_mirror([item], {2: "veli"}, "K") == 1
    assert db.get("veli")["drive_file_id"] == "REAL"
    assert set(db.history_ids("veli")) == {"STALE", "REAL", "OLDER"}
    mirrored = [i for i in db.mirror_drive_items() if i["user_id"] == 2][0]["data"]
    assert set(mirrored["aliases"]) == {"STALE", "OLDER"}


def test_list_files_reads_every_page():
    from gdrive_api import GDrive
    pages = [{"files": [{"id": "a", "name": "ali.txt", "md5Checksum": "x", "createdTime": "1"}], "nextPageToken": "p2"},
             {"files": [{"id": "b", "name": "ali.txt", "trashed": True}]}]
    seen = []

    class Req:
        def __init__(self, r): self.r = r
        def execute(self, num_retries=0): return self.r

    class Files:
        def list(self, **k):
            seen.append(k["pageToken"]); return Req(pages[len(seen) - 1])

    gd = GDrive.__new__(GDrive)
    gd.service = type("S", (), {"files": lambda self: Files()})()
    out = gd.list_files()
    assert seen == [None, "p2"] and set(out) == {"a", "b"} and out["b"]["trashed"]
    assert sync.DriveIndex(out).by_name == {"ali.txt": ["a"]}


def test_usage_counter_is_kept_apart_from_the_rest():
    d = {"expire": 0, "data_limit": 0, "status": "active", "links": ["vless://a"]}
    a = sync._fingerprint(d, [], ["#providerid x", "#subscription-userinfo: download=1"])
    b = sync._fingerprint(d, [], ["#providerid x", "#subscription-userinfo: download=2"])
    assert a != b and a.split("::U:")[0] == b.split("::U:")[0]
