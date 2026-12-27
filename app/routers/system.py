from typing import Dict, List, Literal, Union
from pydantic import BaseModel

from fastapi import APIRouter, Depends, HTTPException

from app import __version__, logger, xray
from app.db import Session, crud, get_db
from app.models.admin import Admin
from app.models.proxy import ProxyHost, ProxyInbound, ProxyTypes
from app.models.system import SystemStats
from app.models.user import UserStatus
from app.utils import livestats, responses
from app.utils.system import cpu_usage, memory_usage, realtime_bandwidth

router = APIRouter(tags=["System"], prefix="/api", responses={401: responses._401})


_stats_cache = livestats.Ttl(2.0)


@router.get("/system", response_model=SystemStats)
def get_system_stats(
    db: Session = Depends(get_db), admin: Admin = Depends(Admin.get_current)
):
    """Fetch system stats including memory, CPU, and user metrics.

    Answers are shared for 2 seconds between all callers of the same admin: several open dashboards (or a slow remote
    connection that keeps retrying) cost the panel one computation, not one per request."""
    return _stats_cache.get((admin.username, bool(admin.is_sudo)), lambda: _compute_stats(db, admin))


def _compute_stats(db: Session, admin: Admin) -> SystemStats:
    mem = memory_usage()
    cpu = cpu_usage()
    system = crud.get_system_usage(db)
    dbadmin: Union[Admin, None] = crud.get_admin(db, admin.username)
    scope = None if admin.is_sudo else (dbadmin.id if dbadmin else -1)

    counts = livestats.status_counts(db, scope)
    total_user = sum(counts.values())
    users_active = counts.get(UserStatus.active.value, 0)
    users_disabled = counts.get(UserStatus.disabled.value, 0)
    users_on_hold = counts.get(UserStatus.on_hold.value, 0)
    users_expired = counts.get(UserStatus.expired.value, 0)
    users_limited = counts.get(UserStatus.limited.value, 0)
    online_users = crud.count_online_users(db, 24)
    live = livestats.online_now(db, scope)
    realtime_bandwidth_stats = realtime_bandwidth()

    return SystemStats(
        version=__version__,
        mem_total=mem.total,
        mem_used=mem.used,
        cpu_cores=cpu.cores,
        cpu_usage=cpu.percent,
        total_user=total_user,
        online_users=online_users,
        **live,
        users_active=users_active,
        users_disabled=users_disabled,
        users_expired=users_expired,
        users_limited=users_limited,
        users_on_hold=users_on_hold,
        incoming_bandwidth=system.uplink,
        outgoing_bandwidth=system.downlink,
        incoming_bandwidth_speed=realtime_bandwidth_stats.incoming_bytes,
        outgoing_bandwidth_speed=realtime_bandwidth_stats.outgoing_bytes,
    )


_health_cache = livestats.Ttl(3.0)


@router.get("/system/health")
def get_panel_health(db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)):
    """Live health of the panel process: response times, jobs, memory, database, disk, cores, and plain-language findings."""
    return _health_cache.get("h", lambda: _collect_health(db))


def _collect_health(db: Session) -> dict:
    from app.utils import health
    data = {
        "process": health.process_info(),
        "machine": health.machine_info(),
        "history": health.history(),
        "backups": health.list_backups(),
        "requests": health.request_summary(),
        "database": health.database_info(),
        "scheduler": health.scheduler_info(),
        "disk": health.disk_info(),
        "watchdog": health.watchdog_state(),
        "online": livestats.online_now(db, None),
        "cores": {"xray_started": bool(getattr(xray.core, "started", False)),
                  "nodes": {"total": len(xray.nodes), "connected": sum(1 for n in list(xray.nodes.values()) if getattr(n, "connected", False))}},
    }
    try:
        from config import HYSTERIA2_ENABLED
        if HYSTERIA2_ENABLED:
            from app.hysteria2.service import service
            from app.hysteria2 import store
            data["cores"]["hysteria2_instances"] = len(service.running_instances())
            data["cores"]["hysteria2_enabled"] = bool(store.load_settings().enabled)
    except Exception:
        pass
    data["findings"] = health.findings(data)
    return data


@router.post("/system/actions/{name}")
def run_action(name: Literal["backup-db", "compact-db", "free-memory"], admin: Admin = Depends(Admin.check_sudo_admin)):
    """Upkeep from the System tab. Nothing here changes users or settings."""
    from app.utils import health
    fn = {"backup-db": health.backup_database, "compact-db": health.compact_database, "free-memory": health.free_memory}[name]
    try:
        result = fn()
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"{name}: {exc}")
    logger.info(f'system action "{name}" run by {admin.username}: {result}')
    return result


@router.get("/inbounds", response_model=Dict[ProxyTypes, List[ProxyInbound]])
def get_inbounds(admin: Admin = Depends(Admin.get_current)):
    """Retrieve inbound configurations grouped by protocol."""
    result = dict(xray.config.inbounds_by_protocol)
    try:
        from config import HYSTERIA2_ENABLED
        if HYSTERIA2_ENABLED:
            from app.hysteria2 import store
            from app.hysteria2 import hosts as h2hosts
            s = store.load_settings()
            act = h2hosts.active(s)
            # always offered, so every user can be given a Hysteria 2 credential; `enabled` tells the UI whether the
            # server side is running yet
            result["hysteria2"] = [{
                "tag": "Hysteria2", "protocol": "hysteria2", "network": "udp", "tls": "tls",
                "port": act[0].client_port if act else 8443, "enabled": bool(s.enabled and act),
            }]
    except Exception:
        pass
    return result


@router.get(
    "/hosts", response_model=Dict[str, List[ProxyHost]], responses={403: responses._403}
)
def get_hosts(
    db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)
):
    """Get a list of proxy hosts grouped by inbound tag."""
    hosts = {tag: crud.get_hosts(db, tag) for tag in xray.config.inbounds_by_tag}
    return hosts


class HostsOrder(BaseModel):
    order: List[str]


@router.get("/hosts/order", responses={403: responses._403})
def get_hosts_order(admin: Admin = Depends(Admin.check_sudo_admin)):
    """Saved order of the host groups (inbound tags + "Hysteria2"), merged with the groups that exist now."""
    from app.utils import hosts_order
    saved = hosts_order.get_order()
    tags = list(xray.config.inbounds_by_tag)
    order = [t for t in saved if t in tags or t == hosts_order.H2]
    order += [t for t in tags if t not in order]
    if hosts_order.H2 not in order:
        order.append(hosts_order.H2)
    return {"order": order}


@router.put("/hosts/order", responses={403: responses._403})
def put_hosts_order(body: HostsOrder, admin: Admin = Depends(Admin.check_sudo_admin)):
    """Arrange the host groups; every subscription follows this order."""
    from app.utils import hosts_order
    return {"order": hosts_order.set_order(body.order)}


@router.put(
    "/hosts", response_model=Dict[str, List[ProxyHost]], responses={403: responses._403}
)
def modify_hosts(
    modified_hosts: Dict[str, List[ProxyHost]],
    db: Session = Depends(get_db),
    admin: Admin = Depends(Admin.check_sudo_admin),
):
    """Modify proxy hosts and update the configuration."""
    for inbound_tag in modified_hosts:
        if inbound_tag not in xray.config.inbounds_by_tag:
            raise HTTPException(
                status_code=400, detail=f"Inbound {inbound_tag} doesn't exist"
            )

    for inbound_tag, hosts in modified_hosts.items():
        crud.update_hosts(db, inbound_tag, hosts)

    xray.hosts.update()

    return {tag: crud.get_hosts(db, tag) for tag in xray.config.inbounds_by_tag}

