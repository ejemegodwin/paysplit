import csv
from datetime import date, datetime, time, timedelta
from io import StringIO

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi import Query, Response
from sqlalchemy import select
from sqlalchemy import cast, func, or_, String as SQLString
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user, get_email_verified_user
from app.models import Beneficiary, LedgerEntry, PayCycle, SavingsWallet, SplitRule, TransferStatus, User, Wallet
from app.schemas.finance import BeneficiaryCreate, BeneficiaryDetailResponse, BeneficiaryLookupRequest, BeneficiaryLookupResponse, BeneficiaryResponse, CycleReceipt, CycleRequest, LedgerResponse, ManualRunRequest, RuleCreate, RuleResponse, RuleStatusUpdate, SplitPreviewResponse
from app.services.ledger import user_balance
from app.services.audit import record_audit
from app.services.hepaid_transfers import submit_pending_transfer
from app.services.split_engine import build_split_plan, create_manual_split_cycle, create_split_cycle
from app.services.statement_pdf import render_statement_pdf
from app.integrations.hepaid import HePaidClient, HePaidError

router = APIRouter(tags=["Money movement"])


def _csv_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _ensure_destination_has_no_rule(db: Session, user_id: int, body: RuleCreate, exclude_id: int | None = None):
    query = select(SplitRule.id).where(SplitRule.user_id == user_id)
    if body.is_savings:
        query = query.where(SplitRule.wallet_id == body.wallet_id)
    else:
        query = query.where(SplitRule.beneficiary_id == body.beneficiary_id)
    if exclude_id is not None:
        query = query.where(SplitRule.id != exclude_id)
    if db.scalar(query):
        raise HTTPException(409, "A split rule already exists for this destination; update that rule instead")


def _resolve_savings_wallet(db: Session, user_id: int, body: RuleCreate) -> RuleCreate:
    if not body.is_savings:
        return body
    wallet_id = body.wallet_id
    if wallet_id is None:
        default_wallet = db.scalar(select(SavingsWallet).where(
            SavingsWallet.user_id == user_id,
            SavingsWallet.is_active.is_(True),
        ).order_by(SavingsWallet.id))
        if default_wallet is None:
            default_wallet = SavingsWallet(user_id=user_id, name="Savings", category="Savings")
            db.add(default_wallet)
            db.flush()
        wallet_id = default_wallet.id
    elif db.scalar(select(SavingsWallet.id).where(
        SavingsWallet.id == wallet_id,
        SavingsWallet.user_id == user_id,
        SavingsWallet.is_active.is_(True),
    )) is None:
        raise HTTPException(404, "Savings wallet not found")
    return body.model_copy(update={"wallet_id": wallet_id})


@router.post("/beneficiaries", response_model=BeneficiaryResponse, status_code=201)
def create_beneficiary(body: BeneficiaryCreate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = Beneficiary(user_id=user.id, **body.model_dump()); db.add(item); db.flush()
    record_audit(db, user_id=user.id, action="beneficiary.created", resource_type="beneficiary", resource_id=item.id)
    db.commit(); db.refresh(item); return item


@router.post("/beneficiaries/lookup", response_model=BeneficiaryLookupResponse)
def lookup_beneficiary_account(body: BeneficiaryLookupRequest, user: User = Depends(get_email_verified_user)):
    del user  # Identity gates access; the account lookup itself never stores or transfers funds.
    try:
        result = HePaidClient().resolve_bank_account(body.bank_code, body.account_number)
    except HePaidError as exc:
        if exc.retriable:
            raise HTTPException(503, "Bank account lookup is temporarily unavailable")
        raise HTTPException(422, "Bank account details could not be resolved")
    account_name = result.get("accountName")
    if not isinstance(account_name, str) or not account_name.strip():
        raise HTTPException(422, "Provider did not return an account name")
    bank_name = result.get("bankName")
    return BeneficiaryLookupResponse(
        account_name=account_name.strip(),
        bank_name=bank_name.strip() if isinstance(bank_name, str) and bank_name.strip() else None,
    )


@router.get("/beneficiaries", response_model=list[BeneficiaryResponse])
def list_beneficiaries(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id).order_by(Beneficiary.id)).all()


@router.get("/beneficiaries/{item_id}", response_model=BeneficiaryDetailResponse)
def beneficiary_detail(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(Beneficiary).where(Beneficiary.id == item_id, Beneficiary.user_id == user.id))
    if item is None:
        raise HTTPException(404, "Beneficiary not found")
    rule = db.scalar(select(SplitRule).where(SplitRule.user_id == user.id, SplitRule.beneficiary_id == item.id))
    transactions = db.scalars(select(LedgerEntry).where(
        LedgerEntry.user_id == user.id,
        LedgerEntry.direction == "transfer",
        LedgerEntry.rule_id == rule.id if rule else False,
    ).order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(10)).all() if rule else []
    return BeneficiaryDetailResponse(
        id=item.id,
        name=item.name,
        category=item.category,
        bank_code=item.bank_code,
        bank_name=item.bank_name,
        account_number_masked=f"••••{item.account_number[-4:]}",
        narration=item.narration,
        created_at=item.created_at,
        split_rule=None if rule is None else {
            "id": rule.id, "name": rule.name, "kind": rule.kind.value, "amount": rule.amount,
            "priority": rule.priority, "is_active": rule.is_active,
        },
        recent_transfers=[{
            "id": row.id, "amount_kobo": row.amount_kobo, "status": row.status.value,
            "created_at": row.created_at, "provider_reference": row.provider_reference,
        } for row in transactions],
    )


@router.put("/beneficiaries/{item_id}", response_model=BeneficiaryResponse)
def update_beneficiary(item_id: int, body: BeneficiaryCreate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(Beneficiary).where(Beneficiary.id == item_id, Beneficiary.user_id == user.id))
    if item is None: raise HTTPException(404, "Beneficiary not found")
    for key, value in body.model_dump().items(): setattr(item, key, value)
    record_audit(db, user_id=user.id, action="beneficiary.updated", resource_type="beneficiary", resource_id=item.id)
    db.commit(); db.refresh(item); return item


@router.delete("/beneficiaries/{item_id}", status_code=204)
def delete_beneficiary(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(Beneficiary).where(Beneficiary.id == item_id, Beneficiary.user_id == user.id))
    if item is None: raise HTTPException(404, "Beneficiary not found")
    if db.scalar(select(SplitRule.id).where(SplitRule.user_id == user.id, SplitRule.beneficiary_id == item.id)):
        raise HTTPException(409, "Delete this beneficiary's split rule before removing the beneficiary")
    record_audit(db, user_id=user.id, action="beneficiary.deleted", resource_type="beneficiary", resource_id=item.id)
    db.delete(item); db.commit()


@router.post("/rules", response_model=RuleResponse, status_code=201)
def create_rule(body: RuleCreate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    body = _resolve_savings_wallet(db, user.id, body)
    if body.beneficiary_id is not None and db.scalar(select(Beneficiary.id).where(Beneficiary.id == body.beneficiary_id, Beneficiary.user_id == user.id)) is None:
        raise HTTPException(404, "Beneficiary not found")
    _ensure_destination_has_no_rule(db, user.id, body)
    item = SplitRule(user_id=user.id, **body.model_dump()); db.add(item); db.flush()
    record_audit(db, user_id=user.id, action="split_rule.created", resource_type="split_rule", resource_id=item.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A split rule already exists for this destination; update that rule instead")
    db.refresh(item)
    return item


@router.get("/rules", response_model=list[RuleResponse])
def list_rules(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return db.scalars(select(SplitRule).where(SplitRule.user_id == user.id).order_by(SplitRule.priority, SplitRule.id)).all()


@router.put("/rules/{item_id}", response_model=RuleResponse)
def update_rule(item_id: int, body: RuleCreate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(SplitRule).where(SplitRule.id == item_id, SplitRule.user_id == user.id))
    if item is None: raise HTTPException(404, "Split rule not found")
    body = _resolve_savings_wallet(db, user.id, body)
    if body.beneficiary_id is not None and db.scalar(select(Beneficiary.id).where(Beneficiary.id == body.beneficiary_id, Beneficiary.user_id == user.id)) is None:
        raise HTTPException(404, "Beneficiary not found")
    _ensure_destination_has_no_rule(db, user.id, body, exclude_id=item.id)
    for key, value in body.model_dump().items(): setattr(item, key, value)
    record_audit(db, user_id=user.id, action="split_rule.updated", resource_type="split_rule", resource_id=item.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A split rule already exists for this destination; update that rule instead")
    db.refresh(item)
    return item


@router.patch("/rules/{item_id}/status", response_model=RuleResponse)
def update_rule_status(item_id: int, body: RuleStatusUpdate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(SplitRule).where(SplitRule.id == item_id, SplitRule.user_id == user.id))
    if item is None:
        raise HTTPException(404, "Split rule not found")
    item.is_active = body.is_active
    record_audit(db, user_id=user.id, action="split_rule.resumed" if body.is_active else "split_rule.paused",
                 resource_type="split_rule", resource_id=item.id, details={"is_active": body.is_active})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Another active split rule already uses this destination")
    db.refresh(item)
    return item


@router.delete("/rules/{item_id}", status_code=204)
def delete_rule(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(SplitRule).where(SplitRule.id == item_id, SplitRule.user_id == user.id))
    if item is None: raise HTTPException(404, "Split rule not found")
    record_audit(db, user_id=user.id, action="split_rule.deleted", resource_type="split_rule", resource_id=item.id)
    db.delete(item); db.commit()


@router.post(
    "/cycles/execute",
    response_model=list[LedgerResponse],
    status_code=201,
    summary="Run a local salary-cycle simulation",
    description="Development-only shortcut. Production salary cycles are created from confirmed provider credits.",
)
def execute_cycle(body: CycleRequest, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    if settings.APP_ENV.lower() not in {"development", "dev", "test"}:
        raise HTTPException(403, "Local salary simulation is disabled outside development")
    rows = create_split_cycle(
        db,
        user,
        body.cycle_key,
        body.amount_kobo,
        provider_reference=f"local-simulation:user-{user.id}:{body.cycle_key}",
    )
    try: db.commit()
    except IntegrityError:
        db.rollback(); raise HTTPException(409, "Pay cycle has already been processed")
    record_audit(db, user_id=user.id, actor_type="user", action="split.simulated", resource_type="pay_cycle", resource_id=rows[0].cycle_id if rows else None)
    db.commit()
    for row in rows: db.refresh(row)
    return rows


@router.get("/cycles/preview", response_model=SplitPreviewResponse)
def preview_manual_split(db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id))
    if wallet is None:
        raise HTTPException(404, "Wallet not found")
    available = user_balance(db, user.id, "salary")
    _, plan, remaining = build_split_plan(db, user, available)
    block_reason = None
    if not user.is_kyc_verified:
        block_reason = "kyc_required"
    if block_reason:
        remaining = available
    return SplitPreviewResponse(
        eligible_amount_kobo=available,
        estimated_allocations=[{
            "rule_id": item["rule"].id,
            "rule_name": item["rule"].name,
            "priority": item["rule"].priority,
            "destination_name": item["destination_name"],
            "destination_detail": item["destination_detail"],
            "requested_amount_kobo": item["requested"],
            "available_amount_kobo": item["available"],
            "status": "blocked" if block_reason else ("skipped" if item["reason"] else "ready"),
            "reason": block_reason or item["reason"],
        } for item in plan],
        estimated_remaining_kobo=remaining,
        currency=wallet.currency,
        execution_allowed=block_reason is None,
        block_reason=block_reason,
    )


@router.post("/cycles/run-now", response_model=CycleReceipt, status_code=201)
def run_manual_split(
    body: ManualRunRequest,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_email_verified_user),
):
    if not user.is_kyc_verified:
        raise HTTPException(403, "KYC verification is required to execute a split")
    try:
        rows = create_manual_split_cycle(db, user, body.cycle_key)
        record_audit(db, user_id=user.id, action="split.run_now", resource_type="pay_cycle", resource_id=rows[0].cycle_id if rows else None)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Pay cycle has already been processed")
    for row in rows:
        db.refresh(row)
    cycle = db.scalar(select(PayCycle).where(
        PayCycle.user_id == user.id,
        PayCycle.cycle_key == body.cycle_key,
    ))
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id))
    pending_ids = [row.id for row in rows if row.direction == "transfer" and row.status == TransferStatus.PENDING]
    for entry_id in pending_ids:
        background_tasks.add_task(submit_pending_transfer, entry_id)
    return CycleReceipt(
        cycle_id=cycle.id,
        cycle_key=cycle.cycle_key,
        currency=wallet.currency if wallet else "NGN",
        amount_kobo=cycle.amount_kobo,
        status=cycle.status,
        execution_type=cycle.execution_type,
        created_at=cycle.created_at,
        entries=rows,
    )


@router.get("/transactions", response_model=list[LedgerResponse])
def transactions(
    response: Response,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    direction: str | None = Query(None, pattern="^(income|savings|transfer|skipped)$"),
    status: TransferStatus | None = None,
    cycle_id: int | None = Query(None, ge=1),
    from_date: date | None = None,
    to_date: date | None = None,
    q: str | None = Query(None, min_length=1, max_length=120),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if from_date and to_date and from_date > to_date:
        raise HTTPException(422, "from_date must be on or before to_date")
    statement = select(LedgerEntry).where(LedgerEntry.user_id == user.id)
    if direction:
        statement = statement.where(LedgerEntry.direction == direction)
    if status:
        statement = statement.where(LedgerEntry.status == status)
    if cycle_id:
        statement = statement.where(LedgerEntry.cycle_id == cycle_id)
    if from_date:
        statement = statement.where(LedgerEntry.created_at >= datetime.combine(from_date, time.min))
    if to_date:
        statement = statement.where(LedgerEntry.created_at < datetime.combine(to_date + timedelta(days=1), time.min))
    if q:
        pattern = f"%{q.strip()}%"
        statement = statement.where(or_(
            cast(LedgerEntry.id, SQLString).ilike(pattern),
            LedgerEntry.provider_reference.ilike(pattern),
            LedgerEntry.reason.ilike(pattern),
        ))

    total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    rows = db.scalars(statement.order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(limit).offset(offset)).all()
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)
    return rows


@router.get("/statements.csv", include_in_schema=True)
def download_statement(
    start_date: date,
    end_date: date,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if start_date > end_date:
        raise HTTPException(422, "start_date must be on or before end_date")
    entries = db.scalars(select(LedgerEntry).where(
        LedgerEntry.user_id == user.id,
        LedgerEntry.created_at >= datetime.combine(start_date, time.min),
        LedgerEntry.created_at < datetime.combine(end_date + timedelta(days=1), time.min),
    ).order_by(LedgerEntry.created_at, LedgerEntry.id)).all()
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("transaction_id", "cycle_id", "rule_id", "direction", "amount_kobo", "status",
                     "source_name", "source_detail", "destination_name", "destination_detail",
                     "provider_reference", "reason", "created_at"))
    for entry in entries:
        writer.writerow((entry.id, entry.cycle_id, entry.rule_id or "", entry.direction, entry.amount_kobo,
                         entry.status.value, _csv_cell(entry.source_name or ""), _csv_cell(entry.source_detail or ""),
                         _csv_cell(entry.destination_name or ""), _csv_cell(entry.destination_detail or ""),
                         _csv_cell(entry.provider_reference or ""),
                         _csv_cell(entry.reason or ""), entry.created_at.isoformat()))
    filename = f"paysplit-statement-{start_date.isoformat()}-{end_date.isoformat()}.csv"
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/statements.pdf")
def download_statement_pdf(
    start_date: date,
    end_date: date,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    if start_date > end_date:
        raise HTTPException(422, "start_date must be on or before end_date")
    entries = db.scalars(select(LedgerEntry).where(
        LedgerEntry.user_id == user.id,
        LedgerEntry.created_at >= datetime.combine(start_date, time.min),
        LedgerEntry.created_at < datetime.combine(end_date + timedelta(days=1), time.min),
    ).order_by(LedgerEntry.created_at, LedgerEntry.id)).all()
    rows = [{
        "id": entry.id,
        "created_at": entry.created_at.isoformat(),
        "direction": entry.direction,
        "amount_kobo": entry.amount_kobo,
        "status": entry.status.value,
        "source_name": entry.source_name,
        "destination_name": entry.destination_name,
        "provider_reference": _csv_cell(entry.provider_reference or ""),
    } for entry in entries]
    filename = f"paysplit-statement-{start_date.isoformat()}-{end_date.isoformat()}.pdf"
    return Response(
        content=render_statement_pdf(start_date, end_date, rows),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/transactions/{transaction_id}", response_model=LedgerResponse)
def transaction_detail(
    transaction_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    entry = db.scalar(select(LedgerEntry).where(
        LedgerEntry.id == transaction_id,
        LedgerEntry.user_id == user.id,
    ))
    if entry is None:
        raise HTTPException(404, "Transaction not found")
    return entry


@router.get("/transactions/{transaction_id}/receipt.csv")
def download_transaction_receipt(
    transaction_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    entry = db.scalar(select(LedgerEntry).where(
        LedgerEntry.id == transaction_id,
        LedgerEntry.user_id == user.id,
    ))
    if entry is None:
        raise HTTPException(404, "Transaction not found")
    if entry.status != TransferStatus.COMPLETED:
        raise HTTPException(409, "A downloadable receipt is available only for completed transactions")
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("field", "value"))
    writer.writerow(("transaction_id", entry.id))
    writer.writerow(("cycle_id", entry.cycle_id))
    writer.writerow(("direction", entry.direction))
    writer.writerow(("amount_kobo", entry.amount_kobo))
    writer.writerow(("currency", "NGN"))
    writer.writerow(("status", entry.status.value))
    writer.writerow(("source", _csv_cell(entry.source_name or "")))
    writer.writerow(("source_detail", _csv_cell(entry.source_detail or "")))
    writer.writerow(("destination", _csv_cell(entry.destination_name or "")))
    writer.writerow(("destination_detail", _csv_cell(entry.destination_detail or "")))
    writer.writerow(("provider_reference", _csv_cell(entry.provider_reference or "")))
    writer.writerow(("created_at", entry.created_at.isoformat()))
    return Response(
        content=output.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="paysplit-receipt-{entry.id}.csv"'},
    )


@router.get("/transactions/{transaction_id}/receipt.pdf")
def download_transaction_receipt_pdf(
    transaction_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    entry = db.scalar(select(LedgerEntry).where(
        LedgerEntry.id == transaction_id,
        LedgerEntry.user_id == user.id,
    ))
    if entry is None:
        raise HTTPException(404, "Transaction not found")
    if entry.status != TransferStatus.COMPLETED:
        raise HTTPException(409, "A downloadable receipt is available only for completed transactions")
    row = {
        "id": entry.id,
        "created_at": entry.created_at.isoformat(),
        "direction": entry.direction,
        "amount_kobo": entry.amount_kobo,
        "status": entry.status.value,
        "source_name": entry.source_name,
        "destination_name": entry.destination_name,
        "provider_reference": _csv_cell(entry.provider_reference or ""),
    }
    content = render_statement_pdf(
        entry.created_at.date(), entry.created_at.date(), [row], title="PaySplit Transaction Receipt",
    )
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="paysplit-receipt-{entry.id}.pdf"'},
    )


@router.get("/cycles/{cycle_id}/receipt", response_model=CycleReceipt)
def cycle_receipt(cycle_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    cycle = db.scalar(select(PayCycle).where(PayCycle.id == cycle_id, PayCycle.user_id == user.id))
    if cycle is None:
        raise HTTPException(404, "Pay cycle not found")
    wallet = db.scalar(select(Wallet).where(Wallet.user_id == user.id))
    entries = db.scalars(
        select(LedgerEntry).where(
            LedgerEntry.user_id == user.id,
            LedgerEntry.cycle_id == cycle.id,
        ).order_by(LedgerEntry.id)
    ).all()
    return CycleReceipt(
        cycle_id=cycle.id,
        cycle_key=cycle.cycle_key,
        currency=wallet.currency if wallet else "NGN",
        amount_kobo=cycle.amount_kobo,
        status=cycle.status,
        execution_type=cycle.execution_type,
        created_at=cycle.created_at,
        entries=entries,
    )
