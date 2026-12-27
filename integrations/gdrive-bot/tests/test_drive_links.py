"""Drive link stability: a trashed file is restored (same id = same link); only a file that is really gone is re-created."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from googleapiclient.errors import HttpError  # noqa: E402

import gdrive_api  # noqa: E402


def err(status):
    return HttpError(SimpleNamespace(status=status, reason="x"), b"{}")


def make(files):
    """files: {id: {"trashed": bool}}; a fake Drive service with get/update/create."""
    g = gdrive_api.GDrive.__new__(gdrive_api.GDrive)
    g.folder_id = None
    log = {"created": 0, "updated": []}
    svc = MagicMock()

    def files_get(fileId, fields=None):
        m = MagicMock()
        if fileId not in files:
            m.execute.side_effect = err(404)
        else:
            m.execute.return_value = {"id": fileId, "trashed": files[fileId]["trashed"]}
        return m

    def files_update(fileId, body=None, media_body=None, fields=None):
        m = MagicMock()
        if fileId not in files:
            m.execute.side_effect = err(404)
        else:
            if body and "trashed" in body:
                files[fileId]["trashed"] = body["trashed"]
            log["updated"].append(fileId)
            m.execute.return_value = {"id": fileId}
        return m

    def files_create(body=None, media_body=None, fields=None):
        log["created"] += 1
        nid = f"N{log['created']}"
        files[nid] = {"trashed": False}
        m = MagicMock()
        m.execute.return_value = {"id": nid}
        return m

    svc.files.return_value.get.side_effect = files_get
    svc.files.return_value.update.side_effect = files_update
    svc.files.return_value.create.side_effect = files_create
    svc.permissions.return_value.create.return_value.execute.return_value = {}
    g.service = svc
    return g, log


def test_trashed_file_is_restored_not_recreated():
    files = {"A": {"trashed": True}}
    g, log = make(files)
    fid, recreated = g.update_or_create("A", "u.txt", b"x")
    assert (fid, recreated) == ("A", False) and files["A"]["trashed"] is False and log["created"] == 0


def test_live_file_is_just_updated():
    g, log = make({"A": {"trashed": False}})
    assert g.update_or_create("A", "u.txt", b"x") == ("A", False) and log["created"] == 0


def test_only_a_really_missing_file_is_recreated():
    g, log = make({})
    fid, recreated = g.update_or_create("GONE", "u.txt", b"x")
    assert recreated is True and fid != "GONE" and log["created"] == 1


def test_ensure_live():
    g, _ = make({"T": {"trashed": True}, "L": {"trashed": False}})
    assert g.ensure_live("L") and g.ensure_live("T") and not g.ensure_live("NOPE")
