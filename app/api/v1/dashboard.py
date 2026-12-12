import calendar
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models import CollectionAccount, LedgerEntry, PayCycle, SavingsWallet, TransferStatus, User
from app.schemas.dashboard import DashboardResponse
from app.services.ledger import savings_wallet_balance, user_balance


router = APIRouter(prefix="/dashboard", tags=["Dashboard"])


def _next_expected_date(day: int | None, today: date) -> date | None:
    if day is None:
        return None
    year, month = today.year, today.month
    candidate = date(year, month, min(day, calendar.monthrange(year, month)[1]))
    if candidate < today:
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
        candidate = date(year, month, min(day, calendar.monthrange(year, month)[1]))
    return candidate


@router.get("/me", response_model=DashboardResponse)
def get_dashboard(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    now_local = datetime.now(ZoneInfo("Africa/Lagos"))
    month_start_utc = datetime.combine(date(now_local.year, now_local.month, 1), time.min, tzinfo=ZoneInfo("Africa/Lagos")).astimezone(timezone.utc).replace(tzinfo=None)
    salary_account = db.scalar(select(CollectionAccount).where(CollectionAccount.user_id == user.id))
    received = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
        LedgerEntry.user_id == user.id,
        LedgerEntry.direction == "income",
        LedgerEntry.status == TransferStatus.COMPLETED,
        LedgerEntry.created_at >= month_start_utc,
    )) or 0
    allocated = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
        LedgerEntry.user_id == user.id,
        LedgerEntry.direction.in_(("savings", "transfer")),
        LedgerEntry.status == TransferStatus.COMPLETED,
        LedgerEntry.created_at >= month_start_utc,
    )) or 0
    wallets = db.scalars(select(SavingsWallet).where(
        SavingsWallet.user_id == user.id,
        SavingsWallet.is_active.is_(True),
    ).order_by(SavingsWallet.id)).all()
    wallet_items = []
    for item in wallets:
        balance = savings_wallet_balance(db, item.id)
        progress = min(10000, balance * 10000 // item.target_amount_kobo) if item.target_amount_kobo else None
        wallet_items.append({
            "id": item.id, "name": item.name, "category": item.category,
            "balance_kobo": balance, "target_amount_kobo": item.target_amount_kobo,
            "target_progress_basis_points": progress,
        })
    cycles = db.scalars(select(PayCycle).where(PayCycle.user_id == user.id).order_by(
        PayCycle.created_at.desc(), PayCycle.id.desc()).limit(5)).all()
    transactions = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user.id).order_by(
        LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(10)).all()
    salary_day = user.expected_salary_day
    expected_date = _next_expected_date(salary_day, now_local.date())
    actions = []
    if not user.email_verified:
        actions.append("verify_email")
    if not user.country or not user.phone_number:
        actions.append("complete_profile")
    if not user.is_kyc_verified:
        actions.append("complete_kyc")
    if salary_account is None and user.is_kyc_verified:
        actions.append("provision_salary_account")
    return DashboardResponse(
        currency=salary_account.currency if salary_account else "NGN",
        salary_account=None if salary_account is None else {
            "account_number": salary_account.account_number,
            "bank_name": salary_account.bank_name,
            "account_name": salary_account.account_name,
            "status": "provisioned",
        },
        salary_balance_kobo=user_balance(db, user.id, "salary"),
        salary_received_this_month_kobo=int(received),
        allocated_this_month_kobo=int(allocated),
        wallet_balance_kobo=user_balance(db, user.id, "savings"),
        expected_salary_day=salary_day,
        next_expected_salary_date=expected_date,
        next_expected_split_date=expected_date,
        expected_dates_are_estimates=True,
        run_now_available=bool(user.is_kyc_verified and user_balance(db, user.id, "salary") > 0),
        onboarding_actions=actions,
        wallets=wallet_items,
        recent_cycles=[{
            "id": item.id, "cycle_key": item.cycle_key, "amount_kobo": item.amount_kobo,
            "status": item.status, "execution_type": item.execution_type, "created_at": item.created_at,
        } for item in cycles],
        recent_transactions=[{
            "id": item.id, "direction": item.direction, "amount_kobo": item.amount_kobo,
            "status": item.status.value, "description": item.destination_name or item.source_name or item.direction,
            "created_at": item.created_at,
        } for item in transactions],
    )
