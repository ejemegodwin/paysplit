from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import NotificationOutbox


def queue_email(db: Session, *, user_id: int, event_key: str, event_type: str, payload: dict | None = None) -> None:
    if db.scalar(select(NotificationOutbox.id).where(NotificationOutbox.event_key == event_key)):
        return
    db.add(NotificationOutbox(
        user_id=user_id,
        event_key=event_key,
        event_type=event_type,
        payload=payload,
        status="queued",
    ))
    db.flush()
