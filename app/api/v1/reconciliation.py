from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models import LedgerEntry, LedgerPosting, TransferStatus, User


router = APIRouter(prefix="/reconciliation", tags=["Reconciliation"])


class LedgerDiscrepancy(BaseModel):
    event_key: str
    debits_kobo: int
    credits_kobo: int


class PendingTransfer(BaseModel):
    transaction_id: int
    provider_reference: str | None
    amount_kobo: int
    created_at: datetime
    age_minutes: int
    overdue: bool


class ReconciliationReport(BaseModel):
    status: str
    balanced_event_count: int
    discrepancy_count: int
    ledger_discrepancies: list[LedgerDiscrepancy]
    pending_transfer_count: int
    pending_transfers: list[PendingTransfer]


@router.get("/me", response_model=ReconciliationReport)
def reconciliation_report(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    debits = func.coalesce(func.sum(case((LedgerPosting.side == "debit", LedgerPosting.amount_kobo), else_=0)), 0)
    credits = func.coalesce(func.sum(case((LedgerPosting.side == "credit", LedgerPosting.amount_kobo), else_=0)), 0)
    grouped = db.execute(
        select(LedgerPosting.event_key, debits.label("debits"), credits.label("credits"))
        .join(LedgerEntry, LedgerEntry.id == LedgerPosting.ledger_entry_id)
        .where(LedgerEntry.user_id == user.id)
        .group_by(LedgerPosting.event_key)
    ).all()
    discrepancies = [LedgerDiscrepancy(
        event_key=row.event_key,
        debits_kobo=int(row.debits),
        credits_kobo=int(row.credits),
    ) for row in grouped if row.debits != row.credits]
    pending = db.scalars(select(LedgerEntry).where(
        LedgerEntry.user_id == user.id,
        LedgerEntry.direction == "transfer",
        LedgerEntry.status == TransferStatus.PENDING,
    ).order_by(LedgerEntry.created_at, LedgerEntry.id)).all()
    now = datetime.now(timezone.utc)
    pending_items = []
    for entry in pending:
        created_at = entry.created_at
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        age_minutes = max(0, int((now - created_at).total_seconds() // 60))
        pending_items.append(PendingTransfer(
            transaction_id=entry.id,
            provider_reference=entry.provider_reference,
            amount_kobo=entry.amount_kobo,
            created_at=entry.created_at,
            age_minutes=age_minutes,
            overdue=age_minutes >= 5,
        ))
    if discrepancies:
        state = "attention_required"
    elif pending:
        state = "awaiting_provider_confirmation"
    else:
        state = "reconciled"
    return ReconciliationReport(
        status=state,
        balanced_event_count=len(grouped) - len(discrepancies),
        discrepancy_count=len(discrepancies),
        ledger_discrepancies=discrepancies,
        pending_transfer_count=len(pending_items),
        pending_transfers=pending_items,
    )
