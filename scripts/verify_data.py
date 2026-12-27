#!/usr/bin/env python3
"""Nothing may get lost in an install: compares what subscriptions and Google Drive links depend on, before and after.

verify_data.py OLD_PANEL_DB NEW_PANEL_DB [OLD_BOT_DB NEW_BOT_DB]     exit 0 = everything is there, 1 = something is missing
Only ever reads. Prints counts and user names, never keys. "-" skips a pair. Users that had already expired may be gone
(automatic deletion of old accounts is a panel setting), everybody else must be there with the same credentials."""
import json
import os
import sqlite3
import sys


def rows(path, sql):
    con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=30)
    try:
        return con.execute(sql).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc) or "no such column" in str(exc):
            return None                    # an older database did not have it yet
        raise
    finally:
        con.close()


def credentials(path):
    out = {}
    for uid, kind, raw in rows(path, "select user_id, type, settings from proxies") or []:
        try:
            s = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
        except ValueError:
            s = {}
        for field in ("id", "password"):
            if isinstance(s, dict) and s.get(field):
                out.setdefault(uid, set()).add((str(kind).lower(), field, str(s[field])))
    return out


def panel(old, new):
    bad, info = [], []
    sql = "select id, username, status, created_at, sub_revoked_at from users"
    before, after = rows(old, sql) or [], {r[1]: r for r in rows(new, sql) or []}
    oc, nc = credentials(old), credentials(new)
    for uid, name, status, created, revoked in before:
        now = after.get(name)
        if now is None:
            if str(status) not in ("expired", "limited"):
                bad.append("user %s is missing" % name)
        elif (created, revoked) != (now[3], now[4]):
            bad.append("user %s: the subscription link would stop working (creation date changed)" % name)
        elif oc.get(uid, set()) - nc.get(now[0], set()):
            bad.append("user %s: connection keys changed" % name)
    info.append("%d users" % len(before))
    if (rows(old, "select secret_key from jwt") or []) != (rows(new, "select secret_key from jwt") or []) and rows(old, "select secret_key from jwt"):
        bad.append("the key that signs subscription links changed: every old link would stop working")
    gone = {r[0] for r in rows(old, "select username from admins") or []} - {r[0] for r in rows(new, "select username from admins") or []}
    bad += ["admin %s is missing" % a for a in sorted(gone)]
    kept = {r[1] for r in before} & set(after)
    ids = {r[0] for r in before if r[1] in kept}
    mirror = "select kind, key, user_id from google_api_mirror"
    lost = {r for r in rows(old, mirror) or [] if r[2] is None or r[2] in ids} - set(rows(new, mirror) or [])
    if lost:
        bad.append("%d Google Drive link record(s) of the panel are missing" % len(lost))
    if rows(old, "select 1 from hysteria2_settings") and not rows(new, "select 1 from hysteria2_settings"):
        bad.append("the Hysteria 2 settings are missing")
    return bad, info


def bot(old, new):
    def links(path):
        out = set()
        for table in ("subscriptions", "link_history"):
            out |= set(rows(path, "select username, drive_file_id from %s" % table) or [])
        return out
    before, after = links(old), links(new)
    custom = "select scope, link from custom_links"
    bad = ["Google Drive link of %s is missing" % u for u in sorted({u for u, _f in before - after})]
    lost = set(rows(old, custom) or []) - set(rows(new, custom) or [])
    if lost:
        bad.append("%d added link(s) of the bot are missing" % len(lost))
    return bad, ["%d Google Drive links" % len(before)]


def main(argv):
    bad, info = [], []
    for check, pair in ((panel, argv[0:2]), (bot, argv[2:4])):
        if len(pair) < 2 or "-" in pair or not os.path.isfile(pair[0]):
            continue
        if not os.path.isfile(pair[1]):
            bad.append("%s does not exist" % pair[1])
            continue
        b, i = check(*pair)
        bad += b
        info += i
    if bad:
        print("\n".join(bad[:20] + (["... and %d more" % (len(bad) - 20)] if len(bad) > 20 else [])))
        return 1
    print("all there: " + ", ".join(info or ["nothing to compare"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
