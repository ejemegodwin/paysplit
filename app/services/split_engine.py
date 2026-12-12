from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Beneficiary, LedgerEntry, PayCycle, RuleKind, SavingsWallet, SplitRule, TransferStatus, User, Wallet
from app.services.ledger import post_journal, user_balance
from app.services.audit import record_audit
from app.services.notifications import queue_email


def build_split_plan(db: Session, user: User, amount_kobo: int) -> tuple[list[SplitRule], list[dict], int]:
    rules = db.scalars(select(SplitRule).where(
        SplitRule.user_id == user.id,
        SplitRule.is_active.is_(True),
    ).order_by(SplitRule.priority, SplitRule.id)).all()
    available = amount_kobo
    plan = []
    for rule in rules:
        requested = rule.amount if rule.kind == RuleKind.FIXED else amount_kobo * rule.amount // 10000
        if requested <= 0:
            continue
        beneficiary = db.scalar(select(Beneficiary).where(Beneficiary.id == rule.beneficiary_id)) if rule.beneficiary_id else None
        savings_wallet = None
        if rule.is_savings:
            if rule.wallet_id is None:
                savings_wallet = db.scalar(select(SavingsWallet).where(
                    SavingsWallet.user_id == user.id,
                    SavingsWallet.is_active.is_(True),
                ).order_by(SavingsWallet.id))
                if savings_wallet is None:
                    savings_wallet = SavingsWallet(user_id=user.id, name="Savings", category="Savings")
                    db.add(savings_wallet)
                    db.flush()
                rule.wallet_id = savings_wallet.id
            savings_wallet = db.scalar(select(SavingsWallet).where(
                SavingsWallet.id == rule.wallet_id,
                SavingsWallet.user_id == user.id,
                SavingsWallet.is_active.is_(True),
            )) if rule.wallet_id else None
            destination_name = savings_wallet.name if savings_wallet else rule.name
            destination_detail = f"PaySplit {savings_wallet.category} wallet" if savings_wallet else "Savings wallet unavailable"
        elif beneficiary:
            destination_name = beneficiary.name
            destination_detail = f"Bank code {beneficiary.bank_code}; account ending {beneficiary.account_number[-4:]}"
        else:
            destination_name = rule.name
            destination_detail = "Beneficiary unavailable"

        reason = None
        if not user.is_kyc_verified and not rule.is_savings:
            reason = "kyc_required"
        elif rule.is_savings and savings_wallet is None:
            reason = "wallet_unavailable"
        elif not rule.is_savings and beneficiary is None:
            reason = "beneficiary_unavailable"
        elif requested > available:
            reason = "insufficient_funds"

        plan.append({
            "rule": rule,
            "beneficiary": beneficiary,
            "savings_wallet": savings_wallet,
            "requested": requested,
            "available": available,
            "reason": reason,
            "destination_name": destination_name,
            "destination_detail": destination_detail,
        })
        if reason is None:
            available -= requested
    return rules, plan, available


def create_split_cycle(
    db: Session,
    user: User,
    cycle_key: str,
    amount_kobo: int,
    provider_reference: str | None = None,
) -> list[LedgerEntry]:
    execution_type = "simulation" if (provider_reference or "").startswith("local-simulation:") else "automatic"
    return _execute_cycle(db, user, cycle_key, amount_kobo, provider_reference, execution_type, record_income=True)


def create_manual_split_cycle(db: Session, user: User, cycle_key: str) -> list[LedgerEntry]:
    return _execute_cycle(db, user, cycle_key, None, None, "manual", record_income=False)


def _execute_cycle(
    db: Session,
    user: User,
    cycle_key: str,
    amount_kobo: int | None,
    provider_reference: str | None,
    execution_type: str,
    *,
    record_income: bool,
) -> list[LedgerEntry]:
    if db.scalar(select(PayCycle.id).where(PayCycle.user_id == user.id, PayCycle.cycle_key == cycle_key)):
        raise HTTPException(409, "Pay cycle has already been processed")
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id).with_for_update())
    if wallet is None:
        raise HTTPException(404, "Wallet not found")
    if amount_kobo is None:
        amount_kobo = user_balance(db, user.id, "salary")
        if amount_kobo <= 0:
            raise HTTPException(409, "No unallocated salary funds are available to split")

    rules, plan, _ = build_split_plan(db, user, amount_kobo)
    if execution_type == "manual" and not rules:
        raise HTTPException(409, "Create an active split rule before running a split")
    if not user.is_kyc_verified and amount_kobo > 10_000_000:
        raise HTTPException(403, "Unverified account limit is NGN 100,000 per execution")

    cycle = PayCycle(
        user_id=user.id,
        cycle_key=cycle_key,
        amount_kobo=amount_kobo,
        execution_type=execution_type,
        status="processing",
    )
    db.add(cycle)
    db.flush()

    entries: list[LedgerEntry] = []
    if record_income:
        income = LedgerEntry(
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
        )
        db.add(income)
        db.flush()
        post_journal(
            db, income, f"ledger-entry:{income.id}:received",
            None, "provider_clearing", user.id, "salary", amount_kobo,
        )
        entries.append(income)

    successful_allocations = 0
    skipped_allocations = 0
    has_pending_transfer = False
    for allocation in plan:
        rule: SplitRule = allocation["rule"]
        amount = allocation["requested"]
        reason = allocation["reason"]
        if reason:
            skipped = LedgerEntry(
                user_id=user.id,
                cycle_id=cycle.id,
                rule_id=rule.id,
                amount_kobo=amount,
                available_amount_kobo=allocation["available"],
                reason=reason,
                direction="skipped",
                source_name="Salary account",
                source_detail="PaySplit collection balance",
                destination_name=allocation["destination_name"],
                destination_detail=allocation["destination_detail"],
                status=TransferStatus.SKIPPED,
            )
            db.add(skipped)
            entries.append(skipped)
            skipped_allocations += 1
            continue

        successful_allocations += 1
        direction = "savings" if rule.is_savings else "transfer"
        destination_type = "savings" if rule.is_savings else "payout_pending"
        status = TransferStatus.COMPLETED if rule.is_savings else TransferStatus.PENDING
        row = LedgerEntry(
            user_id=user.id,
            cycle_id=cycle.id,
            rule_id=rule.id,
            amount_kobo=amount,
            direction=direction,
            source_name="Salary account",
            source_detail="PaySplit collection balance",
            destination_name=allocation["destination_name"],
            destination_detail=allocation["destination_detail"],
            status=status,
            provider_reference=None if rule.is_savings else f"ps-transfer-{cycle.id}-{rule.id}",
        )
        db.add(row)
        db.flush()
        post_journal(
            db, row, f"ledger-entry:{row.id}:allocation",
            user.id, "salary", user.id if rule.is_savings else None, destination_type, amount,
            credit_wallet_id=allocation["savings_wallet"].id if rule.is_savings else None,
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
    record_audit(
        db,
        user_id=user.id,
        actor_type="system" if execution_type == "automatic" else "user",
        action="split.execution_created",
        resource_type="pay_cycle",
        resource_id=cycle.id,
        details={"execution_type": execution_type, "amount_kobo": amount_kobo, "status": cycle.status},
    )
    if cycle.status != "processing":
        queue_email(
            db,
            user_id=user.id,
            event_key=f"split-summary:{cycle.id}",
            event_type="split_summary",
            payload={"status": cycle.status, "amount_kobo": amount_kobo, "cycle_id": cycle.id},
        )
    db.flush()
    return entries
