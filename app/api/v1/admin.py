import hashlib
import logging
import secrets
from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_admin
from app.core.security import create_access_token, hash_password, verify_password
from app.models import AdminActionToken, AdminUser, AuditEvent, Beneficiary, CollectionAccount, KYCVerification, LedgerEntry, PayCycle, SavingsWallet, SplitRule, TransferStatus, User
from app.services.audit import record_audit
from app.schemas.admin import AdminPasswordResetConfirm, AdminPasswordResetRequest, AdminProfileUpdate, AdminPasswordChange
from app.schemas.finance import CycleReceipt
from app.services.split_engine import create_split_cycle
from app.services.email_delivery import EmailDeliveryError, send_email
from app.models import AuthThrottle
from app.services.auth_throttle import is_login_blocked, login_bucket, record_login_failure
from sqlalchemy import delete


router = APIRouter(prefix="/admin", tags=["Administration"])
logger = logging.getLogger(__name__)
ADMIN_RESET_TTL = timedelta(hours=1)
ADMIN_RESET_LIMIT = 3


def _admin_token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AdminLogin(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AdminSimulationRequest(BaseModel):
    user_id: int = Field(gt=0)
    cycle_key: str = Field(min_length=1, max_length=80)
    amount_kobo: int = Field(gt=0, le=10_000_000_000)


@router.post("/auth/login")
def admin_login(body: AdminLogin, request: Request, db: Session = Depends(get_db)):
    client_address = request.client.host if request.client else "unknown"
    bucket_key = login_bucket(f"admin:{body.email}", client_address)
    if is_login_blocked(db, bucket_key):
        raise HTTPException(429, "Too many failed sign-in attempts; try again in 15 minutes")
    admin = db.scalar(select(AdminUser).where(func.lower(AdminUser.email) == body.email.lower()))
    if admin is None or not admin.is_active or not verify_password(body.password, admin.hashed_password):
        record_login_failure(db, bucket_key)
        if admin is not None:
            record_audit(db, user_id=None, actor_type="admin", action="admin.login_failed", resource_type="admin_user", resource_id=admin.id, details={"admin_id": admin.id})
        db.commit()
        raise HTTPException(401, "Invalid admin email or password", headers={"WWW-Authenticate": "Bearer"})
    db.execute(delete(AuthThrottle).where(AuthThrottle.bucket_key == bucket_key))
    token = create_access_token(f"admin:{admin.id}", admin.token_version, role="admin")
    record_audit(db, user_id=None, actor_type="admin", action="admin.login", resource_type="admin_user", resource_id=admin.id, details={"admin_id": admin.id})
    db.commit()
    return {"access_token": token, "token_type": "bearer", "admin": {
        "id": admin.id, "email": admin.email, "first_name": admin.first_name, "last_name": admin.last_name,
    }}


@router.post("/auth/password-reset/request", status_code=202)
def request_admin_password_reset(body: AdminPasswordResetRequest, db: Session = Depends(get_db)):
    admin = db.scalar(select(AdminUser).where(func.lower(AdminUser.email) == body.email.strip().lower()))
    now = datetime.now(timezone.utc)
    if admin is not None and admin.is_active:
        sent_count = db.scalar(select(func.count(AdminActionToken.id)).where(
            AdminActionToken.admin_id == admin.id,
            AdminActionToken.created_at >= now - timedelta(hours=1),
        )) or 0
        if sent_count < ADMIN_RESET_LIMIT:
            token = secrets.token_urlsafe(32)
            db.add(AdminActionToken(admin_id=admin.id, token_hash=_admin_token_hash(token), expires_at=now + ADMIN_RESET_TTL))
            db.commit()
            try:
                send_email(admin.email, "Reset your PaySplit admin password",
                           "POST the one-time token to /api/v1/admin/auth/password-reset/confirm within one hour.\n\n"
                           f"One-time token: {token}\n")
            except EmailDeliveryError:
                logger.warning("Admin password reset email delivery failed")
    return {"message": "If the admin account exists, reset instructions will be sent."}


@router.post("/auth/password-reset/confirm")
def confirm_admin_password_reset(body: AdminPasswordResetConfirm, db: Session = Depends(get_db)):
    action = db.scalar(select(AdminActionToken).where(
        AdminActionToken.token_hash == _admin_token_hash(body.token),
    ).with_for_update())
    if action is None or action.consumed_at is not None:
        db.rollback()
        raise HTTPException(400, "Reset token is invalid, expired, or already used")
    expires_at = action.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        db.rollback()
        raise HTTPException(400, "Reset token is invalid, expired, or already used")
    admin = db.scalar(select(AdminUser).where(AdminUser.id == action.admin_id))
    if admin is None or not admin.is_active:
        db.rollback()
        raise HTTPException(400, "Reset token is invalid, expired, or already used")
    now = datetime.now(timezone.utc)
    action.consumed_at = now
    for pending in db.scalars(select(AdminActionToken).where(
        AdminActionToken.admin_id == admin.id,
        AdminActionToken.consumed_at.is_(None),
    )).all():
        pending.consumed_at = now
    admin.hashed_password = hash_password(body.new_password)
    admin.token_version += 1
    record_audit(db, user_id=None, actor_type="admin", action="admin.password_reset", resource_type="admin_user", resource_id=admin.id, details={"admin_id": admin.id})
    db.commit()
    return {"password_reset": True, "reauthentication_required": True}


@router.post("/auth/logout")
def admin_logout(admin: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    admin.token_version += 1
    record_audit(db, user_id=None, actor_type="admin", action="admin.logout", resource_type="admin_user", resource_id=admin.id, details={"admin_id": admin.id})
    db.commit()
    return {"logged_out": True}


@router.get("/profile")
def admin_profile(admin: AdminUser = Depends(get_current_admin)):
    return {"id": admin.id, "email": admin.email, "first_name": admin.first_name,
            "last_name": admin.last_name, "phone_number": admin.phone_number}


@router.patch("/profile")
def update_admin_profile(body: AdminProfileUpdate, admin: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    for key, value in body.model_dump(exclude_unset=True).items():
        setattr(admin, key, value)
    record_audit(db, user_id=None, actor_type="admin", action="admin.profile_updated", resource_type="admin_user", resource_id=admin.id, details={"admin_id": admin.id})
    db.commit()
    return admin_profile(admin)


@router.post("/password")
def change_admin_password(body: AdminPasswordChange, admin: AdminUser = Depends(get_current_admin), db: Session = Depends(get_db)):
    if not verify_password(body.current_password, admin.hashed_password):
        raise HTTPException(401, "Current password is incorrect")
    admin.hashed_password = hash_password(body.new_password)
    admin.token_version += 1
    record_audit(db, user_id=None, actor_type="admin", action="admin.password_changed", resource_type="admin_user", resource_id=admin.id, details={"admin_id": admin.id})
    db.commit()
    return {"password_changed": True, "reauthentication_required": True}


@router.get("/overview")
def admin_overview(db: Session = Depends(get_db), _: AdminUser = Depends(get_current_admin)):
    total_users = db.scalar(select(func.count(User.id))) or 0
    verified = db.scalar(select(func.count(User.id)).where(User.is_kyc_verified.is_(True))) or 0
    confirmed_salary = db.scalar(select(func.coalesce(func.sum(LedgerEntry.amount_kobo), 0)).where(
        LedgerEntry.direction == "income",
        LedgerEntry.status == TransferStatus.COMPLETED,
        ~LedgerEntry.source_name.like("Local%"),
    )) or 0
    return {
        "registered_users": total_users,
        "verified_users": verified,
        "unverified_users": total_users - verified,
        "confirmed_salary_total_kobo": int(confirmed_salary),
        "currency": "NGN",
    }


@router.post("/simulated-payins", response_model=CycleReceipt, status_code=201)
def admin_simulated_payin(body: AdminSimulationRequest, db: Session = Depends(get_db), admin: AdminUser = Depends(get_current_admin)):
    if settings.APP_ENV.lower() not in {"development", "dev", "test"}:
        raise HTTPException(403, "Admin pay-in simulation is disabled outside development")
    user = db.scalar(select(User).where(User.id == body.user_id))
    if user is None:
        raise HTTPException(404, "User not found")
    account = db.scalar(select(CollectionAccount).where(CollectionAccount.user_id == user.id))
    if account is None:
        raise HTTPException(409, "User has no provisioned salary collection account")
    if not user.is_kyc_verified:
        raise HTTPException(403, "KYC verification is required for an admin salary pay-in")
    try:
        reference = f"local-simulation:admin-{admin.id}:user-{user.id}:{body.cycle_key}"
        rows = create_split_cycle(db, user, body.cycle_key, body.amount_kobo, provider_reference=reference)
        cycle = db.scalar(select(PayCycle).where(PayCycle.user_id == user.id, PayCycle.cycle_key == body.cycle_key))
        record_audit(db, user_id=user.id, actor_type="admin", action="admin.salary_payin_simulated",
                     resource_type="pay_cycle", resource_id=cycle.id,
                     details={"admin_id": admin.id, "amount_kobo": body.amount_kobo, "mode": "local_simulation"})
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Pay cycle has already been processed")
    for row in rows:
        db.refresh(row)
    return CycleReceipt(
        cycle_id=cycle.id,
        cycle_key=cycle.cycle_key,
        currency=account.currency,
        amount_kobo=cycle.amount_kobo,
        status=cycle.status,
        execution_type=cycle.execution_type,
        created_at=cycle.created_at,
        entries=rows,
    )


@router.get("/users")
def admin_users(
    q: str | None = Query(default=None, min_length=1, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: AdminUser = Depends(get_current_admin),
):
    statement = select(User)
    if q:
        pattern = f"%{q.strip()}%"
        statement = statement.where(or_(User.email.ilike(pattern), User.first_name.ilike(pattern), User.last_name.ilike(pattern)))
    users = db.scalars(statement.order_by(User.created_at.desc(), User.id.desc()).limit(limit).offset(offset)).all()
    accounts = db.scalars(select(CollectionAccount).where(
        CollectionAccount.user_id.in_([user.id for user in users]),
    )).all() if users else []
    account_user_ids = {account.user_id for account in accounts}
    return [{
        "id": user.id,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "email_verified": user.email_verified,
        "kyc_verified": user.is_kyc_verified,
        "created_at": user.created_at,
        "salary_account_provisioned": user.id in account_user_ids,
        "salary_payin_eligible": user.is_kyc_verified and user.id in account_user_ids,
        "salary_payin_blockers": [
            blocker for condition, blocker in (
                (not user.is_kyc_verified, "kyc_required"),
                (user.id not in account_user_ids, "salary_account_not_provisioned"),
            ) if condition
        ],
    } for user in users]


@router.get("/salary-transactions")
def admin_salary_transactions(
    user_id: int | None = Query(default=None, ge=1),
    from_date: date | None = None,
    to_date: date | None = None,
    status: TransferStatus | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: AdminUser = Depends(get_current_admin),
):
    if from_date and to_date and from_date > to_date:
        raise HTTPException(422, "from_date must be on or before to_date")
    query = select(LedgerEntry).where(LedgerEntry.direction == "income")
    if user_id is not None:
        query = query.where(LedgerEntry.user_id == user_id)
    if status is not None:
        query = query.where(LedgerEntry.status == status)
    if from_date:
        query = query.where(LedgerEntry.created_at >= datetime.combine(from_date, time.min))
    if to_date:
        query = query.where(LedgerEntry.created_at < datetime.combine(to_date + timedelta(days=1), time.min))
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = db.scalars(query.order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(limit).offset(offset)).all()
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [{
            "id": row.id,
            "user_id": row.user_id,
            "cycle_id": row.cycle_id,
            "amount_kobo": row.amount_kobo,
            "status": row.status.value,
            "source_name": row.source_name,
            "provider_reference": row.provider_reference,
            "created_at": row.created_at,
        } for row in rows],
    }


@router.get("/audit-events")
def admin_audit_events(
    user_id: int | None = Query(default=None, ge=1),
    action: str | None = Query(default=None, min_length=1, max_length=80),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _: AdminUser = Depends(get_current_admin),
):
    query = select(AuditEvent)
    if user_id is not None:
        query = query.where(AuditEvent.user_id == user_id)
    if action:
        query = query.where(AuditEvent.action == action)
    rows = db.scalars(query.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(limit).offset(offset)).all()
    return [{
        "id": row.id,
        "user_id": row.user_id,
        "actor_type": row.actor_type,
        "action": row.action,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "details": row.details,
        "created_at": row.created_at,
    } for row in rows]


@router.get("/users/{user_id}")
def admin_user_detail(user_id: int, db: Session = Depends(get_db), admin: AdminUser = Depends(get_current_admin)):
    user = db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise HTTPException(404, "User not found")
    record_audit(db, user_id=None, actor_type="admin", action="admin.user_detail_viewed", resource_type="user", resource_id=user.id, details={"admin_id": admin.id})
    account = db.scalar(select(CollectionAccount).where(CollectionAccount.user_id == user.id))
    verifications = db.scalars(select(KYCVerification).where(KYCVerification.user_id == user.id).order_by(KYCVerification.id.desc())).all()
    wallets = db.scalars(select(SavingsWallet).where(SavingsWallet.user_id == user.id).order_by(SavingsWallet.id)).all()
    beneficiaries = db.scalars(select(Beneficiary).where(Beneficiary.user_id == user.id).order_by(Beneficiary.id)).all()
    rules = db.scalars(select(SplitRule).where(SplitRule.user_id == user.id).order_by(SplitRule.priority, SplitRule.id)).all()
    cycles = db.scalars(select(PayCycle).where(PayCycle.user_id == user.id).order_by(PayCycle.created_at.desc()).limit(50)).all()
    transactions = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == user.id).order_by(LedgerEntry.created_at.desc()).limit(100)).all()
    response = {
        "user": {"id": user.id, "first_name": user.first_name, "last_name": user.last_name,
                 "email": user.email, "email_verified": user.email_verified,
                 "kyc_verified": user.is_kyc_verified, "country": user.country,
                 "phone_number": user.phone_number, "created_at": user.created_at},
        "verification_statuses": [{"provider": item.provider, "type": item.verification_type,
                                    "status": item.status.value, "submitted_at": item.submitted_at,
                                    "completed_at": item.completed_at} for item in verifications],
        "salary_account": None if account is None else {
            "account_number_masked": f"••••{account.account_number[-4:]}",
            "bank_name": account.bank_name, "account_name": account.account_name,
            "currency": account.currency,
        },
        "wallets": [{"id": item.id, "name": item.name, "category": item.category,
                     "target_amount_kobo": item.target_amount_kobo, "is_active": item.is_active} for item in wallets],
        "beneficiaries": [{"id": item.id, "name": item.name, "category": item.category,
                           "bank_code": item.bank_code, "bank_name": item.bank_name,
                           "account_number_masked": f"••••{item.account_number[-4:]}",
                           "narration": item.narration} for item in beneficiaries],
        "split_rules": [{"id": item.id, "name": item.name, "kind": item.kind.value,
                         "amount": item.amount, "priority": item.priority,
                         "is_active": item.is_active, "wallet_id": item.wallet_id,
                         "beneficiary_id": item.beneficiary_id} for item in rules],
        "pay_cycles": [{"id": item.id, "cycle_key": item.cycle_key, "amount_kobo": item.amount_kobo,
                        "status": item.status, "execution_type": item.execution_type,
                        "created_at": item.created_at} for item in cycles],
        "transactions": [{"id": item.id, "direction": item.direction, "amount_kobo": item.amount_kobo,
                          "status": item.status.value, "reason": item.reason,
                          "provider_reference": item.provider_reference,
                          "created_at": item.created_at} for item in transactions],
    }
    db.commit()
    return response
