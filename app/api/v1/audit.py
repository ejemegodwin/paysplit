from datetime import datetime

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models import AuditEvent, User


router = APIRouter(prefix="/audit", tags=["Audit"])


class AuditEventResponse(BaseModel):
    id: int
    actor_type: str
    action: str
    resource_type: str
    resource_id: str | None
    details: dict | None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


@router.get("/me", response_model=list[AuditEventResponse])
def my_audit_events(
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return db.scalars(select(AuditEvent).where(
        AuditEvent.user_id == user.id,
    ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit).offset(offset)).all()
