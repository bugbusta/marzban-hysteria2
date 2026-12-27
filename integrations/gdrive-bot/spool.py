"""Büyük kullanıcı listesini bellekte değil diskte (geçici SQLite) tutar.

Küçük listelerde düz liste (hızlı); eşik (varsayılan 1500 kullanıcı) ya da bellek baskısı aşılınca sayfalar geçici bir
SQLite dosyasına yazılır ve yalnızca bir kez, sırayla okunur. Dosya, nesne çöpe gidince / kapanınca silinir.
"""
import json
import os
import sqlite3
import tempfile
import weakref

import membudget

THRESHOLD = int(os.environ.get("MZBOT_SPOOL_THRESHOLD", "1500"))


def _unlink(path, conn_holder):
    try:
        for c in conn_holder:
            c.close()
    except Exception:
        pass
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


class UserSpool:
    """Liste gibi davranır: len(), for u in spool, usernames(). Tek geçişlik, sıralı okuma."""

    def __init__(self, threshold: int = None):
        self.threshold = THRESHOLD if threshold is None else threshold
        self._mem = []
        self._names = set()
        self._n = 0
        self._path = None
        self._conn = None
        self._fin = None

    @property
    def on_disk(self) -> bool:
        return self._conn is not None

    def _open(self):
        fd, self._path = tempfile.mkstemp(prefix="mzbot-spool-", suffix=".db", dir=os.environ.get("MZBOT_SPOOL_DIR") or None)
        os.close(fd)
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=OFF")
        self._conn.execute("PRAGMA synchronous=OFF")
        self._conn.execute("CREATE TABLE u (i INTEGER PRIMARY KEY, j TEXT)")
        self._fin = weakref.finalize(self, _unlink, self._path, [self._conn])
        rows = [(i, json.dumps(u, ensure_ascii=False)) for i, u in enumerate(self._mem)]
        self._conn.executemany("INSERT INTO u VALUES (?,?)", rows)
        self._conn.commit()
        self._mem = []

    def extend(self, users):
        for u in users:
            self._names.add(u["username"])
        if self._conn is None and (self._n + len(users) > self.threshold or membudget.pressure() >= 1):
            self._mem.extend(users)
            self._n += len(users)
            self._open()
            return
        if self._conn is None:
            self._mem.extend(users)
        else:
            self._conn.executemany("INSERT INTO u VALUES (?,?)",
                                   [(self._n + k, json.dumps(u, ensure_ascii=False)) for k, u in enumerate(users)])
            self._conn.commit()
        self._n += len(users)

    def usernames(self) -> set:
        return self._names

    def __len__(self):
        return self._n

    def __iter__(self):
        if self._conn is None:
            yield from self._mem
            return
        cur = self._conn.execute("SELECT j FROM u ORDER BY i")
        while True:
            rows = cur.fetchmany(200)
            if not rows:
                break
            for (j,) in rows:
                yield json.loads(j)

    def close(self):
        if self._fin is not None:
            self._fin()
            self._conn = None
