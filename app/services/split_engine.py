from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LedgerEntry, PayCycle, RuleKind, SplitRule, TransferStatus, User, Wallet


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
    ).order_by(SplitRule.id)).all()
    fixed = sum(r.amount for r in rules if r.kind == RuleKind.FIXED)
    pct = sum(r.amount for r in rules if r.kind == RuleKind.PERCENTAGE)
    if pct > 10000 or fixed + amount_kobo * pct // 10000 > amount_kobo:
        raise HTTPException(422, "Active rules allocate more than the pay-in")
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
    wallet.balance_kobo += amount_kobo

    entries = [LedgerEntry(
        user_id=user.id,
        cycle_id=cycle.id,
        amount_kobo=amount_kobo,
        direction="income",
        status=TransferStatus.COMPLETED,
        provider_reference=provider_reference,
    )]
    db.add(entries[0])
    for rule in rules:
        amount = rule.amount if rule.kind == RuleKind.FIXED else amount_kobo * rule.amount // 10000
        if amount <= 0:
            continue
        direction = "savings" if rule.is_savings else "transfer"
        wallet.balance_kobo -= amount
        if rule.is_savings:
            wallet.savings_balance_kobo += amount
        row = LedgerEntry(
            user_id=user.id,
            cycle_id=cycle.id,
            rule_id=rule.id,
            amount_kobo=amount,
            direction=direction,
            status=TransferStatus.COMPLETED if rule.is_savings else TransferStatus.PENDING,
            provider_reference=None if rule.is_savings else f"ps-transfer-{cycle.id}-{rule.id}",
        )
        db.add(row)
        entries.append(row)
    db.flush()
    return entries
