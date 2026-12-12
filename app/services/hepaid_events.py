from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CollectionAccount, LedgerEntry, PayCycle, TransferStatus, User, Wallet, WebhookReceipt,
)
from app.services.split_engine import create_split_cycle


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
            transfer_ids = [row.id for row in entries if row.direction == "transfer"]

    elif event_type in {"transfer.succeeded", "transfer.failed", "transfer.reversed"}:
        if not isinstance(data, dict) or not isinstance(data.get("reference"), str):
            raise HTTPException(400, "Invalid HePaid transfer event")
        entry = db.scalar(select(LedgerEntry).where(LedgerEntry.provider_reference == data["reference"]))
        if entry is not None:
            wallet = db.scalar(select(Wallet).where(Wallet.user_id == entry.user_id).with_for_update())
            if event_type == "transfer.succeeded":
                if entry.status == TransferStatus.PENDING:
                    entry.status = TransferStatus.COMPLETED
            elif event_type == "transfer.failed":
                if entry.status in {TransferStatus.PENDING, TransferStatus.COMPLETED}:
                    if wallet:
                        wallet.balance_kobo += entry.amount_kobo
                    entry.status = TransferStatus.FAILED
            elif event_type == "transfer.reversed":
                if entry.status == TransferStatus.COMPLETED:
                    if wallet:
                        wallet.balance_kobo += entry.amount_kobo
                    entry.status = TransferStatus.REVERSED
            _refresh_cycle_status(db, entry.cycle_id)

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
    elif any(row.status in {TransferStatus.FAILED, TransferStatus.REVERSED} for row in transfers):
        cycle.status = "partial_failure"
    else:
        cycle.status = "completed"
