from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user, get_email_verified_user
from app.models import SavingsWallet, SplitRule, User, Wallet
from app.schemas.wallet import SavingsWalletCreate, SavingsWalletResponse, SavingsWalletUpdate, WalletResponse
from app.services.ledger import savings_wallet_balance, user_balance
from app.services.audit import record_audit


router = APIRouter(prefix="/wallets", tags=["Wallets"])


def _savings_wallet_response(db: Session, item: SavingsWallet) -> SavingsWalletResponse:
    balance = savings_wallet_balance(db, item.id)
    progress = None
    if item.target_amount_kobo:
        progress = min(10000, balance * 10000 // item.target_amount_kobo)
    return SavingsWalletResponse(
        **{key: getattr(item, key) for key in ("id", "name", "category", "description", "target_amount_kobo", "currency", "is_active", "created_at")},
        balance_kobo=balance,
        target_progress_basis_points=progress,
    )


@router.post("/savings", response_model=SavingsWalletResponse, status_code=201)
def create_savings_wallet(body: SavingsWalletCreate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = SavingsWallet(user_id=user.id, **body.model_dump())
    db.add(item)
    db.flush()
    record_audit(db, user_id=user.id, action="wallet.created", resource_type="savings_wallet", resource_id=item.id)
    db.commit()
    db.refresh(item)
    return _savings_wallet_response(db, item)


@router.get("/savings", response_model=list[SavingsWalletResponse])
def list_savings_wallets(db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    items = db.scalars(select(SavingsWallet).where(
        SavingsWallet.user_id == user.id,
        SavingsWallet.is_active.is_(True),
    ).order_by(SavingsWallet.created_at, SavingsWallet.id)).all()
    return [_savings_wallet_response(db, item) for item in items]


@router.get("/savings/{wallet_id}", response_model=SavingsWalletResponse)
def get_savings_wallet(wallet_id: int, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(SavingsWallet).where(SavingsWallet.id == wallet_id, SavingsWallet.user_id == user.id, SavingsWallet.is_active.is_(True)))
    if item is None:
        raise HTTPException(404, "Savings wallet not found")
    return _savings_wallet_response(db, item)


@router.patch("/savings/{wallet_id}", response_model=SavingsWalletResponse)
def update_savings_wallet(wallet_id: int, body: SavingsWalletUpdate, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(SavingsWallet).where(SavingsWallet.id == wallet_id, SavingsWallet.user_id == user.id, SavingsWallet.is_active.is_(True)))
    if item is None:
        raise HTTPException(404, "Savings wallet not found")
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(item, key, value)
    record_audit(db, user_id=user.id, action="wallet.updated", resource_type="savings_wallet", resource_id=item.id)
    db.commit()
    db.refresh(item)
    return _savings_wallet_response(db, item)


@router.delete("/savings/{wallet_id}", status_code=204)
def archive_savings_wallet(wallet_id: int, db: Session = Depends(get_db), user: User = Depends(get_email_verified_user)):
    item = db.scalar(select(SavingsWallet).where(SavingsWallet.id == wallet_id, SavingsWallet.user_id == user.id, SavingsWallet.is_active.is_(True)))
    if item is None:
        raise HTTPException(404, "Savings wallet not found")
    if savings_wallet_balance(db, item.id) != 0:
        raise HTTPException(409, "A wallet with a non-zero balance cannot be archived")
    if db.scalar(select(SplitRule.id).where(SplitRule.wallet_id == item.id, SplitRule.is_active.is_(True))):
        raise HTTPException(409, "Pause or delete this wallet's split rule before archiving it")
    item.is_active = False
    record_audit(db, user_id=user.id, action="wallet.archived", resource_type="savings_wallet", resource_id=item.id)
    db.commit()


@router.get("/me", response_model=WalletResponse)
def get_my_wallet(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    wallet = db.scalar(
        select(Wallet).where(Wallet.user_id == current_user.id)
    )

    if wallet is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Wallet not found",
        )

    return WalletResponse(
        id=wallet.id,
        user_id=wallet.user_id,
        currency=wallet.currency,
        balance_kobo=user_balance(db, current_user.id, "salary"),
        savings_balance_kobo=user_balance(db, current_user.id, "savings"),
        created_at=wallet.created_at,
    )
