from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Beneficiary, LedgerEntry, PayCycle, RuleKind, SplitRule, TransferStatus, User, Wallet
from app.services.ledger import post_journal


def create_split_cycle(
    db: Session,
    user: User,
    cycle_key: str,
    amount_kobo: int,
    provider_reference: str | None = None,
) -> list[LedgerEntry]:
    if db.scalar(select(PayCycle.id).where(PayCycle.user_id == user.id, PayCycle.cycle_key == cycle_key)):
        raise HTTPException(409, "Pay cycle has already been processed")
    rules = db.scalars(select(SplitRule).where(
        SplitRule.user_id == user.id,
        SplitRule.is_active.is_(True),
    ).order_by(SplitRule.priority, SplitRule.id)).all()
    if not user.is_kyc_verified and amount_kobo > 10_000_000:
        raise HTTPException(403, "Unverified account limit is NGN 100,000 per pay-in")
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id).with_for_update())
    if wallet is None:
        raise HTTPException(404, "Wallet not found")
    cycle = PayCycle(
        user_id=user.id,
        cycle_key=cycle_key,
        amount_kobo=amount_kobo,
        status="processing" if any(not r.is_savings for r in rules) else "completed",
    )
    db.add(cycle)
    db.flush()
    entries = [LedgerEntry(
        user_id=user.id,
        cycle_id=cycle.id,
        amount_kobo=amount_kobo,
        direction="income",
        source_name="Local salary simulation" if (provider_reference or "").startswith("local-simulation:") else "Salary payer",
        source_detail=provider_reference,
        destination_name="Salary account",
        destination_detail="PaySplit collection account",
        status=TransferStatus.COMPLETED,
        provider_reference=provider_reference,
    )]
    db.add(entries[0])
    db.flush()
    post_journal(
        db, entries[0], f"ledger-entry:{entries[0].id}:received",
        None, "provider_clearing", user.id, "salary", amount_kobo,
    )
    available = amount_kobo
    successful_allocations = 0
    skipped_allocations = 0
    has_pending_transfer = False
    for rule in rules:
        amount = rule.amount if rule.kind == RuleKind.FIXED else amount_kobo * rule.amount // 10000
        if amount <= 0:
            continue
        beneficiary = db.scalar(select(Beneficiary).where(Beneficiary.id == rule.beneficiary_id)) if rule.beneficiary_id else None
        if rule.is_savings:
            destination_name = rule.name
            destination_detail = "PaySplit savings wallet"
        elif beneficiary:
            destination_name = beneficiary.name
            destination_detail = f"Bank code {beneficiary.bank_code}; account ending {beneficiary.account_number[-4:]}"
        else:
            destination_name = rule.name
            destination_detail = "Beneficiary unavailable"
        skip_reason = None
        if not user.is_kyc_verified and not rule.is_savings:
            skip_reason = "kyc_required"
        elif not rule.is_savings and beneficiary is None:
            skip_reason = "beneficiary_unavailable"
        elif amount > available:
            skip_reason = "insufficient_funds"
        if skip_reason:
            skipped = LedgerEntry(
                user_id=user.id,
                cycle_id=cycle.id,
                rule_id=rule.id,
                amount_kobo=amount,
                available_amount_kobo=available,
                reason=skip_reason,
                direction="skipped",
                source_name="Salary account",
                source_detail="PaySplit collection balance",
                destination_name=destination_name,
                destination_detail=destination_detail,
                status=TransferStatus.SKIPPED,
            )
            db.add(skipped)
            entries.append(skipped)
            skipped_allocations += 1
            continue

        available -= amount
        successful_allocations += 1
        direction = "savings" if rule.is_savings else "transfer"
        if rule.is_savings:
            destination_type = "savings"
            status = TransferStatus.COMPLETED
        else:
            destination_type = "payout_pending"
            status = TransferStatus.PENDING
        row = LedgerEntry(
            user_id=user.id,
            cycle_id=cycle.id,
            rule_id=rule.id,
            amount_kobo=amount,
            direction=direction,
            source_name="Salary account",
            source_detail="PaySplit collection balance",
            destination_name=destination_name,
            destination_detail=destination_detail,
            status=status,
            provider_reference=None if rule.is_savings else f"ps-transfer-{cycle.id}-{rule.id}",
        )
        db.add(row)
        db.flush()
        post_journal(
            db, row, f"ledger-entry:{row.id}:allocation",
            user.id, "salary", None if not rule.is_savings else user.id, destination_type, amount,
        )
        entries.append(row)
        has_pending_transfer = has_pending_transfer or direction == "transfer"
    if has_pending_transfer:
        cycle.status = "processing"
    elif skipped_allocations and successful_allocations:
        cycle.status = "partially_completed"
    elif skipped_allocations:
        cycle.status = "failed"
    else:
        cycle.status = "completed"
    db.flush()
    return entries
