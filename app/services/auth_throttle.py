import hashlib
import hmac
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import AuthThrottle


WINDOW = timedelta(minutes=15)
MAX_FAILURES = 5


def login_bucket(email: str, client_address: str) -> str:
    material = f"{email.strip().lower()}|{client_address}".encode("utf-8")
    return hmac.new(settings.JWT_SECRET_KEY.encode("utf-8"), material, hashlib.sha256).hexdigest()


def is_login_blocked(db: Session, bucket_key: str) -> bool:
    row = db.scalar(select(AuthThrottle).where(AuthThrottle.bucket_key == bucket_key))
    if row is None or row.locked_until is None:
        return False
    locked_until = row.locked_until
    if locked_until.tzinfo is None:
        locked_until = locked_until.replace(tzinfo=timezone.utc)
    return locked_until > datetime.now(timezone.utc)


def record_login_failure(db: Session, bucket_key: str) -> None:
    now = datetime.now(timezone.utc)
    row = db.scalar(select(AuthThrottle).where(AuthThrottle.bucket_key == bucket_key).with_for_update())
    if row is None:
        row = AuthThrottle(bucket_key=bucket_key, failures=1, window_started_at=now)
        db.add(row)
    else:
        started = row.window_started_at
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        if now - started >= WINDOW:
            row.failures = 1
            row.window_started_at = now
            row.locked_until = None
        else:
            row.failures += 1
    if row.failures >= MAX_FAILURES:
        row.locked_until = now + WINDOW

