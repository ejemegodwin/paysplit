from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CollectionAccount, LedgerEntry, PayCycle, TransferStatus, User, WebhookReceipt,
)
from app.services.split_engine import create_split_cycle
from app.services.ledger import post_journal
from app.services.audit import record_audit
from app.services.notifications import queue_email


def apply_hepaid_event(event: dict, db: Session) -> tuple[bool, list[int]]:
    event_id = event.get("id")
    event_type = event.get("type")
    if not isinstance(event_id, str) or not event_id or not isinstance(event_type, str):
        raise HTTPException(400, "Invalid HePaid event envelope")
    if db.scalar(select(WebhookReceipt.id).where(WebhookReceipt.provider_event_id == event_id)):
        return True, []

    transfer_ids: list[int] = []
    data = event.get("data")
    if event_type == "virtual_account.credited":
        if not isinstance(data, dict) or not isinstance(data.get("transaction"), dict):
            raise HTTPException(400, "Invalid virtual-account credit event")
        transaction = data["transaction"]
        account_id = transaction.get("virtualAccountId")
        reference = transaction.get("reference")
        paid = transaction.get("amountPaid")
        fee = transaction.get("fee", 0)
        if (
            transaction.get("status") != "Succeeded"
            or transaction.get("currency") != "NGN"
            or not isinstance(account_id, str)
            or not isinstance(reference, str)
            or type(paid) is not int
            or type(fee) is not int
            or paid <= fee
            or fee < 0
        ):
            raise HTTPException(400, "Invalid or non-final HePaid virtual-account credit")
        account = db.scalar(select(CollectionAccount).where(CollectionAccount.provider_account_id == account_id))
        if account is None:
            raise HTTPException(404, "Collection account is not linked to PaySplit")
        user = db.scalar(select(User).where(User.id == account.user_id))
        if user is None:
            raise HTTPException(404, "PaySplit user not found")
        prior = db.scalar(select(PayCycle.id).where(PayCycle.user_id == user.id, PayCycle.cycle_key == reference))
        if prior is None:
            # HePaid credits the product's balance net of its provider fee.
            entries = create_split_cycle(db, user, reference, paid - fee, provider_reference=reference)
            queue_email(
                db,
                user_id=user.id,
                event_key=f"salary-received:{user.id}:{reference}",
                event_type="salary_received",
                payload={"amount_kobo": paid - fee, "currency": "NGN"},
            )
            transfer_ids = [row.id for row in entries if row.direction == "transfer"]

    elif event_type in {"transfer.succeeded", "transfer.failed", "transfer.reversed"}:
        if not isinstance(data, dict) or not isinstance(data.get("reference"), str):
            raise HTTPException(400, "Invalid HePaid transfer event")
        entry = db.scalar(select(LedgerEntry).where(LedgerEntry.provider_reference == data["reference"]))
        if entry is not None:
            previous_status = entry.status
            if event_type == "transfer.succeeded":
                if entry.status == TransferStatus.PENDING:
                    post_journal(
                        db, entry, f"ledger-entry:{entry.id}:settled",
                        None, "payout_pending", None, "provider_clearing", entry.amount_kobo,
                    )
                    entry.status = TransferStatus.COMPLETED
            elif event_type == "transfer.failed":
                if entry.status == TransferStatus.PENDING:
                    post_journal(
                        db, entry, f"ledger-entry:{entry.id}:failed-refund",
                        None, "payout_pending", entry.user_id, "salary", entry.amount_kobo,
                    )
                    entry.status = TransferStatus.FAILED
            elif event_type == "transfer.reversed":
                if entry.status == TransferStatus.COMPLETED:
                    post_journal(
                        db, entry, f"ledger-entry:{entry.id}:reversed-refund",
                        None, "provider_clearing", entry.user_id, "salary", entry.amount_kobo,
                    )
                    entry.status = TransferStatus.REVERSED
            if entry.status != previous_status:
                record_audit(
                    db,
                    user_id=entry.user_id,
                    actor_type="system",
                    action="transfer.status_changed",
                    resource_type="transaction",
                    resource_id=entry.id,
                    details={"status": entry.status.value, "provider_event_type": event_type},
                )
                if entry.status == TransferStatus.COMPLETED:
                    queue_email(db, user_id=entry.user_id, event_key=f"transfer-success:{entry.id}",
                                event_type="transfer_succeeded", payload={"amount_kobo": entry.amount_kobo, "transaction_id": entry.id})
                elif entry.status in {TransferStatus.FAILED, TransferStatus.REVERSED}:
                    queue_email(db, user_id=entry.user_id, event_key=f"transfer-failure:{entry.id}:{entry.status.value}",
                                event_type="transfer_failed", payload={"amount_kobo": entry.amount_kobo, "transaction_id": entry.id})
            _refresh_cycle_status(db, entry.cycle_id)
            cycle = db.scalar(select(PayCycle).where(PayCycle.id == entry.cycle_id))
            if cycle and cycle.status != "processing":
                queue_email(db, user_id=entry.user_id, event_key=f"split-summary:{cycle.id}",
                            event_type="split_summary", payload={"status": cycle.status, "amount_kobo": cycle.amount_kobo, "cycle_id": cycle.id})

    db.add(WebhookReceipt(provider_event_id=event_id, event_type=event_type))
    db.commit()
    return True, transfer_ids


def _refresh_cycle_status(db: Session, cycle_id: int) -> None:
    cycle = db.scalar(select(PayCycle).where(PayCycle.id == cycle_id))
    if cycle is None:
        return
    transfers = db.scalars(select(LedgerEntry).where(
        LedgerEntry.cycle_id == cycle_id,
        LedgerEntry.direction == "transfer",
    )).all()
    if any(row.status == TransferStatus.PENDING for row in transfers):
        cycle.status = "processing"
        return

    rows = db.scalars(select(LedgerEntry).where(LedgerEntry.cycle_id == cycle_id)).all()
    has_skipped = any(row.status == TransferStatus.SKIPPED for row in rows)
    has_failed = any(row.status in {TransferStatus.FAILED, TransferStatus.REVERSED} for row in transfers)
    has_successful_allocation = any(
        row.direction in {"savings", "transfer"} and row.status == TransferStatus.COMPLETED
        for row in rows
    )
    if has_skipped or has_failed:
        cycle.status = "partially_completed" if has_successful_allocation else "failed"
    else:
        cycle.status = "completed"
