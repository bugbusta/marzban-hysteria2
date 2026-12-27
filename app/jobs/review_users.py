from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app import logger, scheduler, xray
from app.db import (GetDB, get_notification_reminder, get_users,
                    start_user_expire, update_user_status, reset_user_by_next)
from app.models.user import ReminderType, UserResponse, UserStatus
from app.utils import report
from app.utils.helpers import (calculate_expiration_days,
                               calculate_usage_percent)
from config import (JOB_REVIEW_USERS_INTERVAL, NOTIFY_DAYS_LEFT,
                    NOTIFY_REACHED_USAGE_PERCENT, WEBHOOK_ADDRESS)

if TYPE_CHECKING:
    from app.db.models import User


def add_notification_reminders(db: Session, user: "User", now: datetime = None) -> None:
    now = now or datetime.utcnow()  # (the old default was evaluated once at import time)
    if user.data_limit:
        usage_percent = calculate_usage_percent(user.used_traffic, user.data_limit)

        for percent in sorted(NOTIFY_REACHED_USAGE_PERCENT, reverse=True):
            if usage_percent >= percent:
                if not get_notification_reminder(db, user.id, ReminderType.data_usage, threshold=percent):
                    report.data_usage_percent_reached(
                        db, usage_percent, UserResponse.model_validate(user),
                        user.id, user.expire, threshold=percent
                    )
                break

    if user.expire:
        expire_days = calculate_expiration_days(user.expire)

        for days_left in sorted(NOTIFY_DAYS_LEFT):
            if expire_days <= days_left:
                if not get_notification_reminder(db, user.id, ReminderType.expiration_date, threshold=days_left):
                    report.expire_days_reached(
                        db, expire_days, UserResponse.model_validate(user),
                        user.id, user.expire, threshold=days_left
                    )
                break


def reset_user_by_next_report(db: Session, user: "User"):
    user = reset_user_by_next(db, user)

    xray.operations.update_user(user)

    report.user_data_reset_by_next(user=UserResponse.model_validate(user), user_admin=user.admin)


REVIEW_BATCH = 200


def _candidate_ids(db: Session, now_ts: float, now: datetime):
    """Ids of users that MAY need action, selected in SQL. The old implementation loaded every active user (with
    its admin/plan joins) into memory every few seconds, which is what made RAM and latency grow with the user
    count. Only the (few) users that are over their limit / expired / due for a reminder are loaded now."""
    from sqlalchemy import and_, or_

    from app.db.models import User

    active = and_(User.status == UserStatus.active, or_(
        and_(User.data_limit.isnot(None), User.data_limit > 0, User.used_traffic >= User.data_limit),
        and_(User.expire.isnot(None), User.expire > 0, User.expire <= now_ts),
    ))
    conds = [active]
    if WEBHOOK_ADDRESS:  # reminders: coarse SQL pre-filter, the exact thresholds are applied per user below
        pre = []
        if NOTIFY_REACHED_USAGE_PERCENT:
            pre.append(and_(User.data_limit.isnot(None), User.data_limit > 0,
                            User.used_traffic * 100 >= User.data_limit * min(NOTIFY_REACHED_USAGE_PERCENT)))
        if NOTIFY_DAYS_LEFT:
            pre.append(and_(User.expire.isnot(None), User.expire > 0,
                            User.expire <= now_ts + max(NOTIFY_DAYS_LEFT) * 86400))
        if pre:
            conds.append(and_(User.status == UserStatus.active, or_(*pre)))
    on_hold = and_(User.status == UserStatus.on_hold, or_(
        User.online_at.isnot(None),
        and_(User.on_hold_timeout.isnot(None), User.on_hold_timeout <= now),
    ))
    conds.append(on_hold)
    return [r[0] for r in db.query(User.id).filter(or_(*conds)).all()]


def review():
    from app.db import crud
    from app.db.models import User

    now = datetime.utcnow()
    now_ts = now.timestamp()
    with GetDB() as db:
        ids = _candidate_ids(db, now_ts, now)
        for start in range(0, len(ids), REVIEW_BATCH):
            chunk = ids[start:start + REVIEW_BATCH]
            users = crud.get_user_queryset(db).filter(User.id.in_(chunk)).all()
            for user in users:
                uid = user.id
                try:
                    if user.status == UserStatus.active:
                        _review_active(db, user, now, now_ts)
                    elif user.status == UserStatus.on_hold:
                        _review_on_hold(db, user, now_ts)
                except Exception:       # one broken account must never stop the limits of everybody after it
                    db.rollback()
                    logger.exception(f"review of user id {uid} failed, continuing with the next one")
            db.expire_all()  # do not keep every processed user alive for the rest of the run


def _review_active(db: Session, user: "User", now: datetime, now_ts: float) -> None:
    limited = user.data_limit and user.used_traffic >= user.data_limit
    expired = user.expire and user.expire <= now_ts

    if (limited or expired) and user.next_plan is not None:
        if user.next_plan.fire_on_either:
            reset_user_by_next_report(db, user)
            return
        elif limited and expired:
            reset_user_by_next_report(db, user)
            return

    if limited:
        status = UserStatus.limited
    elif expired:
        status = UserStatus.expired
    else:
        if WEBHOOK_ADDRESS:
            add_notification_reminders(db, user, now)
        return

    xray.operations.remove_user(user)
    update_user_status(db, user, status)

    report.status_change(username=user.username, status=status,
                         user=UserResponse.model_validate(user), user_admin=user.admin)

    logger.info(f"User \"{user.username}\" status changed to {status}")


def _review_on_hold(db: Session, user: "User", now_ts: float) -> None:
    if user.edit_at:
        base_time = datetime.timestamp(user.edit_at)
    else:
        base_time = datetime.timestamp(user.created_at)

    # Check if the user is online After or at 'base_time'
    if user.online_at and base_time <= datetime.timestamp(user.online_at):
        status = UserStatus.active

    elif user.on_hold_timeout and (datetime.timestamp(user.on_hold_timeout) <= now_ts):
        # If the user didn't connect within the timeout period, change status to "Active"
        status = UserStatus.active

    else:
        return

    update_user_status(db, user, status)
    start_user_expire(db, user)

    report.status_change(username=user.username, status=status,
                         user=UserResponse.model_validate(user), user_admin=user.admin)

    logger.info(f"User \"{user.username}\" status changed to {status}")


scheduler.add_job(review, 'interval',
                  seconds=JOB_REVIEW_USERS_INTERVAL,
                  coalesce=True, max_instances=1)
