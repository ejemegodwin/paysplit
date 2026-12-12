"""Retryable transactional email outbox worker. Run with python -m app.workers.notification_sender."""
import argparse
import calendar
import logging
import time
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, update

from app.core.database import SessionLocal
from app.models import LedgerEntry, NotificationOutbox, TransferStatus, User
from app.services.notifications import queue_email
from app.services.email_delivery import EmailDeliveryError, send_email

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("paysplit.notification_sender")
LEASE = timedelta(minutes=2)


def _expected_date(day: int, reference: date) -> date:
    year, month = reference.year, reference.month
    candidate = date(year, month, min(day, calendar.monthrange(year, month)[1]))
    if candidate < reference:
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
        candidate = date(year, month, min(day, calendar.monthrange(year, month)[1]))
    return candidate


def enqueue_scheduled_notifications(db, now_local: datetime | None = None) -> int:
    """Queue expected-date and prior-month notices; these never initiate money movement."""
    local_now = now_local or datetime.now(ZoneInfo("Africa/Lagos"))
    tomorrow = local_now.date() + timedelta(days=1)
    users = db.scalars(select(User).where(
        User.email_verified.is_(True),
        User.expected_salary_day.is_not(None),
        User.is_active.is_(True),
    )).all()
    queued = 0
    for user in users:
        expected = _expected_date(user.expected_salary_day, local_now.date())
        if expected == local_now.date() or expected == tomorrow:
            queue_email(
                db,
                user_id=user.id,
                event_key=f"upcoming-split:{user.id}:{expected.isoformat()}",
                event_type="upcoming_split",
                payload={"expected_date": expected.isoformat()},
            )
            queued += 1

    if local_now.day <= 3:
        first_this_month = date(local_now.year, local_now.month, 1)
        if local_now.month == 1:
            prior_year, prior_month = local_now.year - 1, 12
        else:
            prior_year, prior_month = local_now.year, local_now.month - 1
        prior_start = datetime(prior_year, prior_month, 1, tzinfo=ZoneInfo("Africa/Lagos")).astimezone(timezone.utc).replace(tzinfo=None)
        month_end = datetime.combine(first_this_month, datetime_time.min, tzinfo=ZoneInfo("Africa/Lagos")).astimezone(timezone.utc).replace(tzinfo=None)
        for user in users:
            received = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
                LedgerEntry.user_id == user.id,
                LedgerEntry.direction == "income",
                LedgerEntry.status == TransferStatus.COMPLETED,
                ~LedgerEntry.source_name.like("Local%"),
                LedgerEntry.created_at >= prior_start,
                LedgerEntry.created_at < month_end,
            )) or 0
            allocated = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
                LedgerEntry.user_id == user.id,
                LedgerEntry.direction.in_(("savings", "transfer")),
                LedgerEntry.status == TransferStatus.COMPLETED,
                LedgerEntry.created_at >= prior_start,
                LedgerEntry.created_at < month_end,
            )) or 0
            if received or allocated:
                queue_email(
                    db,
                    user_id=user.id,
                    event_key=f"monthly-summary:{user.id}:{prior_year:04d}-{prior_month:02d}",
                    event_type="monthly_summary",
                    payload={"period": f"{prior_year:04d}-{prior_month:02d}", "received_kobo": int(received), "allocated_kobo": int(allocated)},
                )
                queued += 1
    return queued


def _message(event: NotificationOutbox) -> tuple[str, str]:
    data = event.payload or {}
    amount = int(data.get("amount_kobo", 0))
    amount_text = f"NGN {amount // 100:,}.{amount % 100:02d}" if amount else ""
    templates = {
        "verification_result": ("PaySplit verification update", f"Your identity verification status is {data.get('status', 'updated')}. Sign in to PaySplit to review any next steps."),
        "salary_received": ("Salary received in PaySplit", f"A salary payment of {amount_text} has been confirmed in your PaySplit collection account."),
        "transfer_succeeded": ("PaySplit transfer receipt", f"Your PaySplit transfer of {amount_text} completed. Transaction reference: {data.get('transaction_id', 'available in your account')} ."),
        "transfer_failed": ("PaySplit transfer needs attention", f"A PaySplit transfer of {amount_text} did not complete. Review the transaction in your account before taking further action."),
        "split_summary": ("Your PaySplit split update", f"Your salary split has finished with status {data.get('status', 'updated')}. Review the allocation breakdown in PaySplit."),
        "upcoming_split": ("Expected salary date reminder", f"You indicated salary may arrive on {data.get('expected_date', 'your expected date')}. PaySplit will split funds only after a salary payment is confirmed and available."),
        "monthly_summary": ("Your monthly PaySplit summary", f"For {data.get('period', 'last month')}, confirmed salary received was NGN {int(data.get('received_kobo', 0)) // 100:,}.{int(data.get('received_kobo', 0)) % 100:02d}; successfully allocated was NGN {int(data.get('allocated_kobo', 0)) // 100:,}.{int(data.get('allocated_kobo', 0)) % 100:02d}. Review your activity in PaySplit."),
    }
    return templates.get(event.event_type, ("PaySplit account update", "There is an update to your PaySplit account. Sign in to review it."))


def deliver_once(batch_size: int = 50) -> dict[str, int]:
    counts = {"claimed": 0, "sent": 0, "failed": 0}
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)
        enqueue_scheduled_notifications(db)
        db.commit()
        ids = db.scalars(select(NotificationOutbox.id).where(or_(
            and_(NotificationOutbox.status.in_(("queued", "failed")), NotificationOutbox.next_attempt_at <= now),
            and_(NotificationOutbox.status == "sending", NotificationOutbox.locked_until <= now),
        )).order_by(NotificationOutbox.created_at, NotificationOutbox.id).limit(batch_size)).all()
    for event_id in ids:
        with SessionLocal() as db:
            now = datetime.now(timezone.utc)
            claimed = db.execute(update(NotificationOutbox).where(
                NotificationOutbox.id == event_id,
                or_(
                    and_(NotificationOutbox.status.in_(("queued", "failed")), NotificationOutbox.next_attempt_at <= now),
                    and_(NotificationOutbox.status == "sending", NotificationOutbox.locked_until <= now),
                ),
            ).values(status="sending", attempts=NotificationOutbox.attempts + 1, locked_until=now + LEASE))
            db.commit()
            if not claimed.rowcount:
                continue
            counts["claimed"] += 1
            event = db.get(NotificationOutbox, event_id)
            user = db.get(User, event.user_id) if event else None
            if event is None or user is None:
                if event:
                    event.status = "failed"
                    event.last_error = "recipient_unavailable"
                    event.next_attempt_at = now + timedelta(hours=1)
                    event.locked_until = None
                    db.commit()
                counts["failed"] += 1
                continue
            subject, body = _message(event)
            try:
                send_email(user.email, subject, body)
                event.status = "sent"
                event.sent_at = datetime.now(timezone.utc)
                event.last_error = None
                event.locked_until = None
                db.commit()
                counts["sent"] += 1
            except EmailDeliveryError:
                event.status = "failed"
                event.last_error = "delivery_failed"
                event.next_attempt_at = datetime.now(timezone.utc) + timedelta(minutes=min(2 ** min(event.attempts, 6), 60))
                event.locked_until = None
                db.commit()
                counts["failed"] += 1
                logger.warning("Transactional email delivery failed for outbox id=%s", event.id)
    return counts


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval-seconds", type=int, default=30)
    args = parser.parse_args()
    if args.interval_seconds < 5:
        raise SystemExit("--interval-seconds must be at least 5")
    while True:
        try:
            result = deliver_once()
            if result["claimed"]:
                logger.info("Notification pass complete: %s", result)
        except Exception:
            logger.exception("Notification outbox pass failed")
        if args.once:
            return
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
