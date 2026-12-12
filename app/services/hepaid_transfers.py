from sqlalchemy import select

from app.core.database import SessionLocal
from app.integrations.hepaid import HePaidClient, HePaidError
from app.models import Beneficiary, LedgerEntry, PayCycle, SplitRule, TransferStatus, User
from app.services.ledger import post_journal


def submit_pending_transfer(ledger_id: int) -> None:
    """Submit a reserved split allocation to HePaid with a stable provider reference."""
    with SessionLocal() as db:
        entry = db.scalar(select(LedgerEntry).where(LedgerEntry.id == ledger_id))
        if entry is None or entry.direction != "transfer" or entry.status != TransferStatus.PENDING:
            return
        user = db.scalar(select(User).where(User.id == entry.user_id))
        if user is None or not user.is_kyc_verified:
            return
        rule = db.scalar(select(SplitRule).where(SplitRule.id == entry.rule_id))
        beneficiary = db.scalar(select(Beneficiary).where(Beneficiary.id == rule.beneficiary_id)) if rule and rule.beneficiary_id else None
        if beneficiary is None:
            _release_failed(db, entry)
            return

        reference = entry.provider_reference or f"paysplit-transfer-{entry.id}"
        entry.provider_reference = reference
        db.commit()
        client = HePaidClient()
        try:
            resolved = client.resolve_bank_account(beneficiary.bank_code, beneficiary.account_number)
            account_name = resolved.get("accountName")
            if not account_name:
                _release_failed(db, entry)
                return
            transfer = client.create_transfer({
                "reference": reference,
                "amount": entry.amount_kobo,
                "currency": "NGN",
                "recipient": {
                    "bankCode": beneficiary.bank_code,
                    "accountNumber": beneficiary.account_number,
                    "accountName": account_name,
                },
                "narration": (rule.name if rule else "PaySplit allocation")[:100],
                "metadata": {"ledgerEntryId": str(entry.id)},
            }, idempotency_key=reference)
        except HePaidError as exc:
            if not exc.retriable:
                _release_failed(db, entry)
            return

        # Provider callbacks own the final status. The deterministic reference makes retries safe.
        if transfer.get("status") == "Succeeded":
            if entry.status == TransferStatus.PENDING:
                post_journal(
                    db, entry, f"ledger-entry:{entry.id}:settled",
                    None, "payout_pending", None, "provider_clearing", entry.amount_kobo,
                )
                entry.status = TransferStatus.COMPLETED
                db.commit()


def _release_failed(db, entry: LedgerEntry) -> None:
    if entry.status != TransferStatus.PENDING:
        return
    post_journal(
        db, entry, f"ledger-entry:{entry.id}:failed-refund",
        None, "payout_pending", entry.user_id, "salary", entry.amount_kobo,
    )
    entry.status = TransferStatus.FAILED
    cycle = db.get(PayCycle, entry.cycle_id)
    if cycle:
        cycle.status = "partial_failure"
    db.commit()
