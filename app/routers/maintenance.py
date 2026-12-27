"""System tab of the panel: power mode, host network tuning, health report and GitHub updates.

Everything that must change the HOST (sysctl, docker, the update itself) is delegated to the host-side helpers
(`marzban-update`, `marzban-tune`) through a tiny request file in the shared data directory; the container itself
has no docker socket and no write access to /proc/sys. The helper validates every request again."""
import json
import os
import re
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import tuning
from app import doctor, logger, nethealth
from app.models.admin import Admin
from app.utils import responses

router = APIRouter(tags=["System"], prefix="/api/system", responses={401: responses._401})

UPDATE_DIR = os.environ.get("MARZBAN_UPDATE_DIR", "/var/lib/marzban/update")
REQUEST = os.path.join(UPDATE_DIR, "request")
STATE = os.path.join(UPDATE_DIR, "state.json")
TUNE_STATE = os.path.join(UPDATE_DIR, "tune.json")
LOG = os.path.join(UPDATE_DIR, "update.log")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}/(?!\.{1,2}$)[A-Za-z0-9._-]{1,100}$")  # GitHub owners start with a letter/digit
BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
_last = {"t": 0.0}


def _json(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def helper_installed() -> bool:
    """The host helper writes this marker when `marzban-update install-timer` ran (the installer does it)."""
    return os.path.exists(os.path.join(UPDATE_DIR, "helper"))


STALE_REQUEST = 15 * 60


def _pending() -> bool:
    """The helper removes the request the moment it picks it up. One that stays this long was never picked up (watcher
    stopped or broken): it must not block every System button for ever, a new request replaces it."""
    try:
        return time.time() - os.path.getmtime(REQUEST) < STALE_REQUEST
    except OSError:
        return False


def _send(line: str) -> None:
    if not helper_installed():
        raise HTTPException(503, "The host helper is not installed (run: marzban-update install-timer on the server).")
    if _pending():
        raise HTTPException(409, "A previous request is still being processed.")
    if time.time() - _last["t"] < 3:
        raise HTTPException(429, "Slow down.")
    _last["t"] = time.time()
    tmp = REQUEST + ".tmp"
    with open(tmp, "w") as f:
        f.write(line.strip() + "\n")
    os.replace(tmp, REQUEST)
    logger.info("host request queued: %s", line.split()[0])


# ------------------------------------------------------------------ performance
KERNEL_KEYS = [
    ("tcp_congestion", "/proc/sys/net/ipv4/tcp_congestion_control"),
    ("qdisc", "/proc/sys/net/core/default_qdisc"),
    ("udp_rmem_max", "/proc/sys/net/core/rmem_max"),
    ("udp_wmem_max", "/proc/sys/net/core/wmem_max"),
    ("somaxconn", "/proc/sys/net/core/somaxconn"),
    ("tcp_fastopen", "/proc/sys/net/ipv4/tcp_fastopen"),
    ("tcp_mtu_probing", "/proc/sys/net/ipv4/tcp_mtu_probing"),
    ("ipv6_disabled", "/proc/sys/net/ipv6/conf/all/disable_ipv6"),
    ("conntrack_max", "/proc/sys/net/netfilter/nf_conntrack_max"),
    ("conntrack_count", "/proc/sys/net/netfilter/nf_conntrack_count"),
    ("tw_reuse", "/proc/sys/net/ipv4/tcp_tw_reuse"),
    ("keepalive_time", "/proc/sys/net/ipv4/tcp_keepalive_time"),
    ("netdev_budget", "/proc/sys/net/core/netdev_budget"),
    ("swappiness", "/proc/sys/vm/swappiness"),
]


def _kernel() -> dict:
    out = {}
    for name, path in KERNEL_KEYS:
        try:
            out[name] = open(path).read().strip()
        except OSError:
            out[name] = None
    return out


class AppTuning(BaseModel):
    mode: Literal["auto", "low", "medium", "full"]


class HostTuning(BaseModel):
    profile: Literal["auto", "low", "medium", "full"] = "auto"
    udp: Optional[bool] = None
    fastopen: Optional[bool] = None
    mtu_probing: Optional[bool] = None
    ipv6_off: Optional[bool] = None
    conntrack: Optional[bool] = None
    stability: Optional[bool] = None


@router.get("/tuning")
def get_tuning(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Detected hardware, the active power mode and what it sized, plus the live kernel values."""
    res = tuning.detect()
    prof = tuning.profile(res)
    users, intervals = tuning.RUNTIME["users"], dict(tuning.RUNTIME["intervals"])
    if users is None:  # the hourly job has not run yet: compute what it would choose
        from app.db import GetDB
        from sqlalchemy import text
        with GetDB() as db:
            users = int(db.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0)
        intervals = tuning.user_scaled_intervals(users, prof["tier"], prof["effective"])
    adaptive = tuning.RUNTIME.get("adaptive") or (tuning.adaptive_factor() if prof["mode"] == "auto" else {"factor": 1.0, "reasons": []})
    pins = [n for n in ("SQLALCHEMY_POOL_SIZE", "SQLIALCHEMY_MAX_OVERFLOW", "SQLITE_CACHE_KIB", "SQLITE_MMAP_BYTES",
                        "JOB_RECORD_USER_USAGES_INTERVAL", "JOB_REVIEW_USERS_INTERVAL") if tuning.pinned(n)]
    return {
        "resources": res, "profile": prof, "mode": prof["mode"], "effective": prof["effective"],
        "sqlite": tuning.sqlite_pragmas(prof), "users": users,
        "job_intervals": intervals, "adaptive": adaptive, "pinned_by_operator": pins,
        "host": {"helper_installed": helper_installed(), "kernel": _kernel(), "applied": _json(TUNE_STATE)},
        "notes": {"pool_needs_restart": True},
    }


@router.put("/tuning")
def set_tuning(body: AppTuning, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Choose the panel power mode. Cache size and polling intervals apply within seconds; pool size on the next restart."""
    tuning.save_settings(body.mode)
    from app.db.base import engine
    engine.dispose()  # new connections pick up the new SQLite cache size
    _apply_intervals_now()
    return get_tuning(admin)


def _apply_intervals_now():
    from app import scheduler
    from app.db import GetDB
    from sqlalchemy import text
    prof = tuning.profile()
    with GetDB() as db:
        users = int(db.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0)
    adaptive = tuning.adaptive_factor() if prof["mode"] == "auto" else {"factor": 1.0, "reasons": []}
    tuning.RUNTIME["adaptive"] = adaptive
    wanted = tuning.user_scaled_intervals(users, prof["tier"], prof["effective"], adaptive["factor"])
    names = {"JOB_RECORD_USER_USAGES_INTERVAL": "record_user_usages", "JOB_REVIEW_USERS_INTERVAL": "review"}
    tuning.RUNTIME["users"] = users
    for var, seconds in wanted.items():
        if tuning.pinned(var):
            continue
        for job in scheduler.get_jobs():
            if getattr(job.func, "__name__", "") == names[var]:
                job.reschedule("interval", seconds=seconds)
                tuning.RUNTIME["intervals"][var] = seconds


@router.post("/tuning/host")
def set_host_tuning(body: HostTuning, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Ask the host helper to apply a network profile (QUIC/UDP buffers, queueing, ...). Takes effect within seconds."""
    parts = ["tune", body.profile]
    for key, val in (("udp", body.udp), ("fastopen", body.fastopen), ("mtu", body.mtu_probing),
                     ("conntrack", body.conntrack), ("stability", body.stability)):
        if val is not None:
            parts.append(f"{key}={'on' if val else 'off'}")
    if body.ipv6_off is not None:
        parts.append("ipv6=" + ("off" if body.ipv6_off else "keep"))
    _send(" ".join(parts))
    return {"queued": True}


@router.get("/network-health")
def network_health(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Live measurements that explain slow or failing pings: CPU/steal/iowait, memory, connection-tracking table, TCP
    retransmissions, accept-queue overflows, UDP buffer drops, file descriptors. Takes one second (two samples)."""
    return nethealth.measure()


@router.get("/doctor")
def get_doctor(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Read-only health report (database integrity, migrations, disk, limits, sysctl, services, updates)."""
    return doctor.run()


# ------------------------------------------------------------------ updates
class RepoBody(BaseModel):
    repo: str = Field("", description="OWNER/NAME on GitHub, empty to disconnect")
    channel: Literal["release", "branch"] = "release"
    branch: str = "main"
    auto: bool = True


@router.get("/update")
def get_update(admin: Admin = Depends(Admin.check_sudo_admin)):
    st = _json(STATE)
    from_file = None
    for p in ("/code/VERSION", os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "VERSION")):
        try:
            from_file = open(p).read().strip()
            break
        except OSError:
            continue
    st["running_version"] = from_file
    st["helper_installed"] = helper_installed()
    st["pending_request"] = _pending()
    return st


@router.post("/update/check")
def update_check(admin: Admin = Depends(Admin.check_sudo_admin)):
    _send("check")
    return {"queued": True}


@router.post("/update/apply")
def update_apply(admin: Admin = Depends(Admin.check_sudo_admin)):
    if _json(STATE).get("status") == "updating":
        raise HTTPException(409, "An update is already running.")
    _send("apply")
    return {"queued": True}


@router.post("/update/rollback")
def update_rollback(admin: Admin = Depends(Admin.check_sudo_admin)):
    if _json(STATE).get("status") == "updating":
        raise HTTPException(409, "An update is running.")
    _send("rollback")
    return {"queued": True}


@router.put("/update/repo")
def update_repo(body: RepoBody, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Connect (or, with an empty value, disconnect) the GitHub repository updates come from."""
    repo = body.repo.strip()
    if repo.startswith("https://github.com/"):
        repo = repo[len("https://github.com/"):].strip("/")
        repo = re.sub(r"\.git$", "", repo)
    if repo == "":
        _send("set-repo none")
        return {"queued": True, "repo": ""}
    if not REPO_RE.match(repo):
        raise HTTPException(422, "Repository must look like OWNER/NAME (or https://github.com/OWNER/NAME)")
    if not BRANCH_RE.match(body.branch):
        raise HTTPException(422, "Invalid branch name")
    _send(f"set-repo {repo} channel={body.channel} branch={body.branch} auto={'on' if body.auto else 'off'}")
    return {"queued": True, "repo": repo}


@router.get("/update/log")
def update_log(lines: int = 120, admin: Admin = Depends(Admin.check_sudo_admin)):
    lines = max(1, min(lines, 500))
    try:
        with open(LOG, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 64 * 1024))
            data = f.read().decode(errors="replace")
    except OSError:
        return {"lines": []}
    return {"lines": data.splitlines()[-lines:]}
