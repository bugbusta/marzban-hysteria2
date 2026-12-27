from datetime import datetime, timedelta, timezone
from typing import List, Optional, Union

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, field_validator
from sqlalchemy.exc import IntegrityError

from app import logger, xray
from app.db.models import UserGroup
from app.db import Session, crud, get_db
from app.dependencies import get_expired_users_list, get_validated_user, validate_dates
from config import USERS_LIST_MAX_LIMIT
from app.models.admin import Admin
from app.models.user import (
    USERNAME_REGEXP,
    UserCreate,
    UserModify,
    UserResponse,
    UsersResponse,
    UserStatus,
    UsersUsagesResponse,
    UserUsagesResponse,
)
from app.utils import report, responses

router = APIRouter(tags=["User"], prefix="/api", responses={401: responses._401})


def _ensure_protocol_available(proxy_type, db, exclude_user_id=None, credentials=None):
    """Xray protocols need a configured inbound; Hysteria 2 needs the feature compiled in (HYSTERIA2_ENABLED) and a
    unique credential. Whether the Hysteria 2 *server* is switched on does not matter here: accounts can be prepared
    (and unrelated fields edited) while it is off, they simply start working when the service is enabled."""
    from app.models.proxy import ProxyTypes
    if proxy_type == ProxyTypes.Hysteria2:
        from app.hysteria2 import users
        from config import HYSTERIA2_ENABLED
        if not HYSTERIA2_ENABLED:
            raise HTTPException(status_code=400, detail="Hysteria 2 is disabled on this panel (HYSTERIA2_ENABLED=False)")
        secret = getattr(credentials, "password", None)
        if secret and users.secret_in_use(db, secret, exclude_user_id):
            raise HTTPException(status_code=409, detail="This Hysteria 2 credential is already used by another user")
        return
    if not xray.config.inbounds_by_protocol.get(proxy_type):
        raise HTTPException(
            status_code=400,
            detail=f"Protocol {proxy_type} is disabled on your server",
        )



def _check_device_limit_input(value, admin):
    """A device limit sent with a user create/modify must respect the global rules and the admin's rights."""
    if value is None:
        return
    from app.device_limit import service as device_service
    s = device_service.get_settings()
    if not admin.is_sudo and not s.admin_management_enabled:
        raise HTTPException(status_code=403, detail="Device limits can only be changed by a sudo admin")
    try:
        device_service.validate_limit_value(value, s)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _check_group(db: Session, group_id) -> None:
    if group_id is not None and not db.query(UserGroup.id).filter(UserGroup.id == group_id).first():
        raise HTTPException(status_code=422, detail="group not found")


def _give_group_protocols(db: Session, dbuser) -> None:
    """A user placed into a group that manages protocols gets the missing ones (nothing is ever removed here; use the
    group's "Apply protocols" for an exact match)."""
    from app.groups import service as groups
    grp = dbuser.group
    if grp is None or not grp.protocols:
        return
    missing = [t for t in groups.parse_protocols(grp.protocols) if t not in {p.type for p in dbuser.proxies}]
    if missing:
        groups.sync_protocols(db, dbuser, add=missing)
        db.commit()
        db.refresh(dbuser)


@router.post("/user", response_model=UserResponse, responses={400: responses._400, 409: responses._409})
def add_user(
    new_user: UserCreate,
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    admin: Admin = Depends(Admin.get_current),
):
    """
    Add a new user

    - **username**: 3 to 32 characters, can include a-z, 0-9, and underscores.
    - **status**: User's status, defaults to `active`. Special rules if `on_hold`.
    - **expire**: UTC timestamp for account expiration. Use `0` for unlimited.
    - **data_limit**: Max data usage in bytes (e.g., `1073741824` for 1GB). `0` means unlimited.
    - **data_limit_reset_strategy**: Defines how/if data limit resets. `no_reset` means it never resets.
    - **proxies**: Dictionary of protocol settings (e.g., `vmess`, `vless`).
    - **inbounds**: Dictionary of protocol tags to specify inbound connections.
    - **note**: Optional text field for additional user information or notes.
    - **on_hold_timeout**: UTC timestamp when `on_hold` status should start or end.
    - **on_hold_expire_duration**: Duration (in seconds) for how long the user should stay in `on_hold` status.
    - **next_plan**: Next user plan (resets after use).
    """

    # TODO expire should be datetime instead of timestamp

    for proxy_type in new_user.proxies:
        _ensure_protocol_available(proxy_type, db, credentials=new_user.proxies[proxy_type])
    _check_device_limit_input(new_user.device_limit, admin)
    _check_group(db, new_user.group_id)

    try:
        dbuser = crud.create_user(
            db, new_user, admin=crud.get_admin(db, admin.username)
        )
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="User already exists")
    _give_group_protocols(db, dbuser)

    bg.add_task(xray.operations.add_user, dbuser=dbuser)
    user = UserResponse.model_validate(dbuser)
    report.user_created(user=user, user_id=dbuser.id, by=admin, user_admin=dbuser.admin)
    logger.info(f'New user "{dbuser.username}" added')
    return user


@router.get("/user/{username}", response_model=UserResponse, responses={403: responses._403, 404: responses._404})
def get_user(dbuser: UserResponse = Depends(get_validated_user)):
    """Get user information"""
    return dbuser


@router.put("/user/{username}", response_model=UserResponse, responses={400: responses._400, 403: responses._403, 404: responses._404})
def modify_user(
    modified_user: UserModify,
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    dbuser: UsersResponse = Depends(get_validated_user),
    admin: Admin = Depends(Admin.get_current),
):
    """
    Modify an existing user

    - **username**: Cannot be changed. Used to identify the user.
    - **status**: User's new status. Can be 'active', 'disabled', 'on_hold', 'limited', or 'expired'.
    - **expire**: UTC timestamp for new account expiration. Set to `0` for unlimited, `null` for no change.
    - **data_limit**: New max data usage in bytes (e.g., `1073741824` for 1GB). Set to `0` for unlimited, `null` for no change.
    - **data_limit_reset_strategy**: New strategy for data limit reset. Options include 'daily', 'weekly', 'monthly', or 'no_reset'.
    - **proxies**: Dictionary of new protocol settings (e.g., `vmess`, `vless`). Empty dictionary means no change.
    - **inbounds**: Dictionary of new protocol tags to specify inbound connections. Empty dictionary means no change.
    - **note**: New optional text for additional user information or notes. `null` means no change.
    - **on_hold_timeout**: New UTC timestamp for when `on_hold` status should start or end. Only applicable if status is changed to 'on_hold'.
    - **on_hold_expire_duration**: New duration (in seconds) for how long the user should stay in `on_hold` status. Only applicable if status is changed to 'on_hold'.
    - **next_plan**: Next user plan (resets after use).

    Note: Fields set to `null` or omitted will not be modified.
    """

    for proxy_type in modified_user.proxies:
        _ensure_protocol_available(proxy_type, db, exclude_user_id=dbuser.id,
                                   credentials=modified_user.proxies[proxy_type])

    old_status = dbuser.status
    old_device_limit = dbuser.device_limit
    if "device_limit" in modified_user.model_fields_set:
        _check_device_limit_input(modified_user.device_limit, admin)
        if modified_user.device_limit is None and old_device_limit is not None and not admin.is_sudo:
            from app.device_limit import service as device_service
            if not device_service.get_settings().admin_management_enabled:
                raise HTTPException(status_code=403, detail="Device limits can only be changed by a sudo admin")
    old_group = dbuser.group_id
    if "group_id" in modified_user.model_fields_set:
        _check_group(db, modified_user.group_id)
    dbuser = crud.update_user(db, dbuser, modified_user)
    if dbuser.group_id != old_group:
        _give_group_protocols(db, dbuser)
    if "device_limit" in modified_user.model_fields_set and dbuser.device_limit != old_device_limit:
        from app.device_limit import service as device_service
        device_service.log_event(db, "limit_changed", user=dbuser, actor=admin.username,
                                 detail=f"{old_device_limit if old_device_limit is not None else 'inherit'} -> "
                                        f"{dbuser.device_limit if dbuser.device_limit is not None else 'inherit'}")
    user = UserResponse.model_validate(dbuser)

    if user.status in [UserStatus.active, UserStatus.on_hold]:
        bg.add_task(xray.operations.update_user, dbuser=dbuser)
    else:
        bg.add_task(xray.operations.remove_user, dbuser=dbuser)

    bg.add_task(report.user_updated, user=user, user_admin=dbuser.admin, by=admin)

    logger.info(f'User "{user.username}" modified')

    if user.status != old_status:
        bg.add_task(
            report.status_change,
            username=user.username,
            status=user.status,
            user=user,
            user_admin=dbuser.admin,
            by=admin,
        )
        logger.info(
            f'User "{dbuser.username}" status changed from {old_status} to {user.status}'
        )

    return user


class RenameBody(BaseModel):
    username: str

    @field_validator("username")
    @classmethod
    def _name(cls, v):
        v = (v or "").strip()
        if not USERNAME_REGEXP.match(v):
            raise ValueError("Username only can be 3 to 32 characters and contain a-z, 0-9, and underscores in between.")
        return v


@router.put("/user/{username}/rename", responses={400: responses._400, 403: responses._403, 404: responses._404, 409: responses._409})
def rename_user(
    body: RenameBody,
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    dbuser: UserResponse = Depends(get_validated_user),
    admin: Admin = Depends(Admin.get_current),
):
    """Change a user's username. Subscription links that were already handed out keep working; the user's traffic,
    devices, group and Hysteria 2 account stay as they are (they are tied to the user id). The Xray account is re-created
    under the new name, so live connections of this user reconnect once."""
    old = dbuser.username
    new = body.username
    if new == old:
        return UserResponse.model_validate(dbuser)
    other = crud.get_user(db, new)
    if other is not None and other.id != dbuser.id:
        raise HTTPException(status_code=409, detail="User already exists")
    user_id = dbuser.id
    dbuser.username = new
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="User already exists")
    from app.utils import user_alias
    user_alias.remember(db, old, user_id)
    user_alias.taken(db, new, user_id)
    db.refresh(dbuser)

    def _swap_xray(uid: int, old_name: str, db_user):
        try:
            from app.xray.operations import _remove_user_from_inbound
            email = f"{uid}.{old_name}"
            for tag in list(xray.config.inbounds_by_tag):
                _remove_user_from_inbound(xray.api, tag, email)
                for node in list(xray.nodes.values()):
                    if node.connected and node.started:
                        _remove_user_from_inbound(node.api, tag, email)
        except Exception as exc:
            logger.warning(f'rename "{old_name}": removing the old Xray account failed: {exc}')
        if db_user.status in [UserStatus.active, UserStatus.on_hold]:
            xray.operations.update_user(dbuser=db_user)

    bg.add_task(_swap_xray, user_id, old, dbuser)
    logger.info(f'User "{old}" renamed to "{new}" by {admin.username}')
    return UserResponse.model_validate(dbuser)


@router.delete("/user/{username}", responses={403: responses._403, 404: responses._404})
def remove_user(
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    dbuser: UserResponse = Depends(get_validated_user),
    admin: Admin = Depends(Admin.get_current),
):
    """Remove a user"""
    crud.remove_user(db, dbuser)
    bg.add_task(xray.operations.remove_user, dbuser=dbuser)

    bg.add_task(
        report.user_deleted, username=dbuser.username, user_admin=Admin.model_validate(dbuser.admin) if dbuser.admin else None, by=admin
    )

    logger.info(f'User "{dbuser.username}" deleted')
    return {"detail": "User successfully deleted"}


@router.post("/user/{username}/reset", response_model=UserResponse, responses={403: responses._403, 404: responses._404})
def reset_user_data_usage(
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    dbuser: UserResponse = Depends(get_validated_user),
    admin: Admin = Depends(Admin.get_current),
):
    """Reset user data usage"""
    dbuser = crud.reset_user_data_usage(db=db, dbuser=dbuser)
    if dbuser.status in [UserStatus.active, UserStatus.on_hold]:
        bg.add_task(xray.operations.add_user, dbuser=dbuser)

    user = UserResponse.model_validate(dbuser)
    bg.add_task(
        report.user_data_usage_reset, user=user, user_admin=dbuser.admin, by=admin
    )

    logger.info(f'User "{dbuser.username}"\'s usage was reset')
    return dbuser


@router.post("/user/{username}/revoke_sub", response_model=UserResponse, responses={403: responses._403, 404: responses._404})
def revoke_user_subscription(
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    dbuser: UserResponse = Depends(get_validated_user),
    admin: Admin = Depends(Admin.get_current),
):
    """Revoke users subscription (Subscription link and proxies)"""
    dbuser = crud.revoke_user_sub(db=db, dbuser=dbuser)

    if dbuser.status in [UserStatus.active, UserStatus.on_hold]:
        bg.add_task(xray.operations.update_user, dbuser=dbuser)
    user = UserResponse.model_validate(dbuser)
    bg.add_task(
        report.user_subscription_revoked, user=user, user_admin=dbuser.admin, by=admin
    )

    logger.info(f'User "{dbuser.username}" subscription revoked')

    return user


@router.get("/users", response_model=UsersResponse, responses={400: responses._400, 403: responses._403, 404: responses._404})
def get_users(
    offset: int = None,
    limit: int = None,
    username: List[str] = Query(None),
    search: Union[str, None] = None,
    owner: Union[List[str], None] = Query(None, alias="admin"),
    status: UserStatus = None,
    sort: str = None,
    group_id: Optional[int] = Query(None, ge=0, description="members of this group (0 = users without a group)"),
    db: Session = Depends(get_db),
    admin: Admin = Depends(Admin.get_current),
):
    """Get all users"""
    if sort is not None:
        opts = sort.strip(",").split(",")
        sort = []
        for opt in opts:
            try:
                sort.append(crud.UsersSortingOptions[opt])
            except KeyError:
                raise HTTPException(
                    status_code=400, detail=f'"{opt}" is not a valid sort option'
                )

    if USERS_LIST_MAX_LIMIT and (limit is None or limit > USERS_LIST_MAX_LIMIT):
        limit = USERS_LIST_MAX_LIMIT  # one request must not serialize the whole table (CPU/RAM spike)

    users, count = crud.get_users(
        db=db,
        offset=offset,
        limit=limit,
        search=search,
        usernames=username,
        status=status,
        sort=sort,
        group_id=group_id,
        admins=owner if admin.is_sudo else [admin.username],
        return_with_count=True,
    )

    return {"users": users, "total": count}


@router.post("/users/reset", responses={403: responses._403, 404: responses._404})
def reset_users_data_usage(
    db: Session = Depends(get_db), admin: Admin = Depends(Admin.check_sudo_admin)
):
    """Reset all users data usage"""
    dbadmin = crud.get_admin(db, admin.username)
    crud.reset_all_users_data_usage(db=db, admin=dbadmin)
    startup_config = xray.config.include_db_users()
    xray.core.restart(startup_config)
    for node_id, node in list(xray.nodes.items()):
        if node.connected:
            xray.operations.restart_node(node_id, startup_config)
    return {"detail": "Users successfully reset."}


@router.get("/user/{username}/usage", response_model=UserUsagesResponse, responses={403: responses._403, 404: responses._404})
def get_user_usage(
    dbuser: UserResponse = Depends(get_validated_user),
    start: str = "",
    end: str = "",
    db: Session = Depends(get_db),
):
    """Get users usage"""
    start, end = validate_dates(start, end)

    usages = crud.get_user_usages(db, dbuser, start, end)

    return {"usages": usages, "username": dbuser.username}


@router.post("/user/{username}/active-next", response_model=UserResponse, responses={403: responses._403, 404: responses._404})
def active_next_plan(
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    dbuser: UserResponse = Depends(get_validated_user),
):
    """Reset user by next plan"""
    dbuser = crud.reset_user_by_next(db=db, dbuser=dbuser)

    if dbuser is None:
        raise HTTPException(
            status_code=404,
            detail=f"User doesn't have next plan",
        )

    if dbuser.status in [UserStatus.active, UserStatus.on_hold]:
        bg.add_task(xray.operations.update_user, dbuser=dbuser)

    user = UserResponse.model_validate(dbuser)
    bg.add_task(
        report.user_data_reset_by_next, user=user, user_admin=dbuser.admin,
    )

    logger.info(f'User "{dbuser.username}"\'s usage was reset by next plan')
    return dbuser


@router.get("/users/usage", response_model=UsersUsagesResponse)
def get_users_usage(
    start: str = "",
    end: str = "",
    db: Session = Depends(get_db),
    owner: Union[List[str], None] = Query(None, alias="admin"),
    admin: Admin = Depends(Admin.get_current),
):
    """Get all users usage"""
    start, end = validate_dates(start, end)

    usages = crud.get_all_users_usages(
        db=db, start=start, end=end, admin=owner if admin.is_sudo else [admin.username]
    )

    return {"usages": usages}


@router.put("/user/{username}/set-owner", response_model=UserResponse)
def set_owner(
    admin_username: str,
    dbuser: UserResponse = Depends(get_validated_user),
    db: Session = Depends(get_db),
    admin: Admin = Depends(Admin.check_sudo_admin),
):
    """Set a new owner (admin) for a user."""
    new_admin = crud.get_admin(db, username=admin_username)
    if not new_admin:
        raise HTTPException(status_code=404, detail="Admin not found")

    dbuser = crud.set_owner(db, dbuser, new_admin)
    user = UserResponse.model_validate(dbuser)

    logger.info(f'{user.username}"owner successfully set to{admin.username}')

    return user


@router.get("/users/expired", response_model=List[str])
def get_expired_users(
    expired_after: Optional[datetime] = Query(None, example="2024-01-01T00:00:00"),
    expired_before: Optional[datetime] = Query(None, example="2024-01-31T23:59:59"),
    db: Session = Depends(get_db),
    admin: Admin = Depends(Admin.get_current),
):
    """
    Get users who have expired within the specified date range.

    - **expired_after** UTC datetime (optional)
    - **expired_before** UTC datetime (optional)
    - At least one of expired_after or expired_before must be provided for filtering
    - If both are omitted, returns all expired users
    """

    expired_after, expired_before = validate_dates(expired_after, expired_before)

    expired_users = get_expired_users_list(db, admin, expired_after, expired_before)
    return [u.username for u in expired_users]


@router.delete("/users/expired", response_model=List[str])
def delete_expired_users(
    bg: BackgroundTasks,
    expired_after: Optional[datetime] = Query(None, example="2024-01-01T00:00:00"),
    expired_before: Optional[datetime] = Query(None, example="2024-01-31T23:59:59"),
    db: Session = Depends(get_db),
    admin: Admin = Depends(Admin.get_current),
):
    """
    Delete users who have expired within the specified date range.

    - **expired_after** UTC datetime (optional)
    - **expired_before** UTC datetime (optional)
    - At least one of expired_after or expired_before must be provided
    """
    expired_after, expired_before = validate_dates(expired_after, expired_before)

    expired_users = get_expired_users_list(db, admin, expired_after, expired_before)
    removed_users = [u.username for u in expired_users]

    if not removed_users:
        raise HTTPException(
            status_code=404, detail="No expired users found in the specified date range"
        )

    crud.remove_users(db, expired_users)

    for removed_user in removed_users:
        logger.info(f'User "{removed_user}" deleted')
        bg.add_task(
            report.user_deleted,
            username=removed_user,
            user_admin=next(
                (u.admin for u in expired_users if u.username == removed_user), None
            ),
            by=admin,
        )

    return removed_users
