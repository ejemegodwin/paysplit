"""Retryable transactional email outbox worker. Run with python -m app.workers.notification_sender."""
import argparse
import logging
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select, update

from app.core.database import SessionLocal
from app.models import NotificationOutbox, User
from app.services.email_delivery import EmailDeliveryError, send_email

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("paysplit.notification_sender")
LEASE = timedelta(minutes=2)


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
    }
    return templates.get(event.event_type, ("PaySplit account update", "There is an update to your PaySplit account. Sign in to review it."))


def deliver_once(batch_size: int = 50) -> dict[str, int]:
    counts = {"claimed": 0, "sent": 0, "failed": 0}
    with SessionLocal() as db:
        now = datetime.now(timezone.utc)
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
