from sqlalchemy.orm import Session

from app.models import AuditEvent


def record_audit(
    db: Session,
    *,
    user_id: int | None,
    action: str,
    resource_type: str,
    resource_id: int | str | None = None,
    details: dict | None = None,
    actor_type: str = "user",
) -> None:
    """Record a minimal audit fact; never pass credentials, provider payloads or PII."""
    db.add(AuditEvent(
        user_id=user_id,
        actor_type=actor_type,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        details=details,
    ))
