"""Weekly clean-up of Hysteria 2 certificate material that nothing uses any more.

Removed, once older than ``MIN_AGE_DAYS`` and not referenced by any host:
* certificate/key files in ``<data>/certs`` (old self-signed, healed, quick-setup, uploaded pairs),
* ACME data of instances (server UDP ports) that no host uses any more, and ACME certificates of addresses that are no
  longer on a host,
* the pre-1.10 shared ``acme`` directory and ``backups`` (the JSON-editor config backups).
Files a host still points to are never touched, whatever their age.
"""
import os
import shutil
import time
from datetime import datetime
from typing import Dict, List, Set

from . import hosts as hostmod, store
from .schema import Hysteria2Settings

MIN_AGE_DAYS = 7


def _newest(path: str) -> float:
    """Latest modification time inside ``path`` (a file or a directory tree)."""
    try:
        newest = os.path.getmtime(path)
    except OSError:
        return 0.0
    if os.path.isdir(path):
        for base, dirs, files in os.walk(path):
            for n in dirs + files:
                try:
                    newest = max(newest, os.path.getmtime(os.path.join(base, n)))
                except OSError:
                    pass
    return newest


def _referenced(s: Hysteria2Settings) -> Set[str]:
    refs: Set[str] = set()
    for h in s.hosts:
        for p in (h.cert_path, h.key_path):
            if p:
                refs.add(os.path.realpath(p))
    for p in (s.tls.cert_path, s.tls.key_path):   # single-server fields of older installations
        if p:
            refs.add(os.path.realpath(p))
    return refs


def _remove(path: str, dry_run: bool) -> None:
    if dry_run:
        return
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            os.unlink(path)
        except OSError:
            pass


def run(dry_run: bool = False, min_age_days: int = MIN_AGE_DAYS) -> Dict:
    s = store.load_settings()
    data = store.data_dir()
    cutoff = time.time() - min_age_days * 86400
    refs = _referenced(s)
    removed: List[Dict] = []

    def consider(path: str, kind: str) -> None:
        if os.path.realpath(path) in refs or _newest(path) > cutoff:
            return
        size = _newest_size(path)
        _remove(path, dry_run)
        removed.append({"path": os.path.relpath(path, data), "kind": kind, "bytes": size})

    certs_dir = os.path.join(data, "certs")
    if os.path.isdir(certs_dir):
        for name in sorted(os.listdir(certs_dir)):
            if name.endswith((".crt", ".key", ".pem")):
                consider(os.path.join(certs_dir, name), "certificate file")

    active_ports = set(hostmod.groups(s)) if s.enabled else set()
    inst_root = os.path.join(data, "instances")
    if os.path.isdir(inst_root):
        for name in sorted(os.listdir(inst_root)):
            path = os.path.join(inst_root, name)
            if not os.path.isdir(path) or not name.isdigit():
                continue
            if int(name) not in active_ports:
                consider(path, "unused instance data")
                continue
            # a live instance: drop ACME certificates of addresses that are no longer on any of its hosts
            names = set(hostmod.group_addresses(hostmod.groups(s)[int(name)]))
            cert_root = os.path.join(path, "acme", "certificates")
            if os.path.isdir(cert_root):
                for ca in os.listdir(cert_root):
                    ca_dir = os.path.join(cert_root, ca)
                    if os.path.isdir(ca_dir):
                        for domain in os.listdir(ca_dir):
                            if domain not in names:
                                consider(os.path.join(ca_dir, domain), "old ACME certificate")

    for legacy in ("acme", "backups"):
        path = os.path.join(data, legacy)
        if os.path.exists(path):
            consider(path, "pre-1.10 leftover")

    result = {"at": datetime.utcnow().isoformat(timespec="seconds") + "Z", "dry_run": dry_run,
              "removed": removed, "freed_bytes": sum(r["bytes"] for r in removed)}
    if not dry_run:
        store.update_state(last_cleanup=result)
    return result


def _newest_size(path: str) -> int:
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for base, _d, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(base, f))
            except OSError:
                pass
    return total
