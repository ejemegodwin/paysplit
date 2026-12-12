from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models import Beneficiary, LedgerEntry, PayCycle, SplitRule, User, Wallet
from app.schemas.finance import BeneficiaryCreate, BeneficiaryResponse, CycleReceipt, CycleRequest, LedgerResponse, RuleCreate, RuleResponse
from app.services.split_engine import create_split_cycle

router = APIRouter(tags=["Money movement"])


def _ensure_destination_has_no_rule(db: Session, user_id: int, body: RuleCreate, exclude_id: int | None = None):
    query = select(SplitRule.id).where(SplitRule.user_id == user_id)
    if body.is_savings:
        query = query.where(SplitRule.is_savings.is_(True))
    else:
        query = query.where(SplitRule.beneficiary_id == body.beneficiary_id)
    if exclude_id is not None:
        query = query.where(SplitRule.id != exclude_id)
    if db.scalar(query):
        raise HTTPException(409, "A split rule already exists for this destination; update that rule instead")


@router.post("/beneficiaries", response_model=BeneficiaryResponse, status_code=201)
def create_beneficiary(body: BeneficiaryCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = Beneficiary(user_id=user.id, **body.model_dump()); db.add(item); db.commit(); db.refresh(item); return item


@router.get("/beneficiaries", response_model=list[BeneficiaryResponse])
def list_beneficiaries(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id).order_by(Beneficiary.id)).all()


@router.put("/beneficiaries/{item_id}", response_model=BeneficiaryResponse)
def update_beneficiary(item_id: int, body: BeneficiaryCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(Beneficiary).where(Beneficiary.id == item_id, Beneficiary.user_id == user.id))
    if item is None: raise HTTPException(404, "Beneficiary not found")
    for key, value in body.model_dump().items(): setattr(item, key, value)
    db.commit(); db.refresh(item); return item


@router.delete("/beneficiaries/{item_id}", status_code=204)
def delete_beneficiary(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(Beneficiary).where(Beneficiary.id == item_id, Beneficiary.user_id == user.id))
    if item is None: raise HTTPException(404, "Beneficiary not found")
    db.delete(item); db.commit()


@router.post("/rules", response_model=RuleResponse, status_code=201)
def create_rule(body: RuleCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if body.beneficiary_id is not None and db.scalar(select(Beneficiary.id).where(Beneficiary.id == body.beneficiary_id, Beneficiary.user_id == user.id)) is None:
        raise HTTPException(404, "Beneficiary not found")
    _ensure_destination_has_no_rule(db, user.id, body)
    item = SplitRule(user_id=user.id, **body.model_dump()); db.add(item); db.commit(); db.refresh(item); return item


@router.get("/rules", response_model=list[RuleResponse])
def list_rules(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return db.scalars(select(SplitRule).where(SplitRule.user_id == user.id).order_by(SplitRule.priority, SplitRule.id)).all()


@router.put("/rules/{item_id}", response_model=RuleResponse)
def update_rule(item_id: int, body: RuleCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(SplitRule).where(SplitRule.id == item_id, SplitRule.user_id == user.id))
    if item is None: raise HTTPException(404, "Split rule not found")
    if body.beneficiary_id is not None and db.scalar(select(Beneficiary.id).where(Beneficiary.id == body.beneficiary_id, Beneficiary.user_id == user.id)) is None:
        raise HTTPException(404, "Beneficiary not found")
    _ensure_destination_has_no_rule(db, user.id, body, exclude_id=item.id)
    for key, value in body.model_dump().items(): setattr(item, key, value)
    db.commit(); db.refresh(item); return item


@router.delete("/rules/{item_id}", status_code=204)
def delete_rule(item_id: int, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(SplitRule).where(SplitRule.id == item_id, SplitRule.user_id == user.id))
    if item is None: raise HTTPException(404, "Split rule not found")
    db.delete(item); db.commit()


@router.post(
    "/cycles/execute",
    response_model=list[LedgerResponse],
    status_code=201,
    summary="Run a local salary-cycle simulation",
    description="Development-only shortcut. Production salary cycles are created from confirmed provider credits.",
)
def execute_cycle(body: CycleRequest, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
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
    for row in rows: db.refresh(row)
    return rows


@router.get("/transactions", response_model=list[LedgerResponse])
def transactions(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user.id).order_by(LedgerEntry.id.desc())).all()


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
        created_at=cycle.created_at,
        entries=entries,
    )
