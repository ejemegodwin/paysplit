import hashlib
import logging
import secrets
import calendar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import json
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.core.security import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.models import AuthActionToken, Beneficiary, CollectionAccount, KYCVerification, LedgerEntry, PayCycle, SavingsWallet, SplitRule, User, Wallet
from app.services.audit import record_audit
from app.models import AuthThrottle
from app.services.auth_throttle import is_login_blocked, login_bucket, record_login_failure
from app.services.ledger import savings_wallet_balance, user_balance
from app.services.email_delivery import EmailDeliveryError, send_email
from app.schemas.auth import (
    EmailRequest,
    EmailChangeRequest,
    PasswordResetRequest,
    ProfileUpdate,
    RegistrationResponse,
    SalaryScheduleResponse,
    TokenResponse,
    TokenRequest,
    UserLogin,
    UserRegister,
    UserResponse,
)


router = APIRouter(prefix="/auth", tags=["Authentication"])
logger = logging.getLogger(__name__)
EMAIL_VERIFY_TTL = timedelta(hours=24)
PASSWORD_RESET_TTL = timedelta(hours=1)
ACTION_EMAIL_LIMIT = 3


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _issue_token(db: Session, user: User, purpose: str, ttl: timedelta) -> str:
    now = datetime.now(timezone.utc)
    for prior in db.scalars(select(AuthActionToken).where(
        AuthActionToken.user_id == user.id,
        AuthActionToken.purpose == purpose,
        AuthActionToken.consumed_at.is_(None),
    )).all():
        prior.consumed_at = now
    token = secrets.token_urlsafe(32)
    db.add(AuthActionToken(
        user_id=user.id,
        token_hash=_token_hash(token),
        purpose=purpose,
        expires_at=now + ttl,
    ))
    db.flush()
    return token


def _within_email_limit(db: Session, user: User, purpose: str) -> bool:
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    count = db.scalar(select(func.count(AuthActionToken.id)).where(
        AuthActionToken.user_id == user.id,
        AuthActionToken.purpose == purpose,
        AuthActionToken.created_at >= since,
    )) or 0
    return count < ACTION_EMAIL_LIMIT


def _consume_token(db: Session, token: str, purpose: str) -> AuthActionToken | None:
    item = db.scalar(select(AuthActionToken).where(
        AuthActionToken.token_hash == _token_hash(token),
        AuthActionToken.purpose == purpose,
    ).with_for_update())
    if item is None or item.consumed_at is not None:
        return None
    expires_at = item.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        return None
    item.consumed_at = datetime.now(timezone.utc)
    return item


def _send_action_email(email: str, purpose: str, raw_token: str) -> None:
    if purpose == "verify_email":
        subject = "Verify your PaySplit email"
        action = "POST the token to /api/v1/auth/verify-email within 24 hours."
    else:
        subject = "Reset your PaySplit password"
        action = "POST the token and your new password to /api/v1/auth/password-reset/confirm within 1 hour."
    send_email(email, subject, f"{action}\n\nOne-time token: {raw_token}\n")


def _next_expected_salary_date(day_of_month: int | None, today: date) -> date | None:
    if day_of_month is None:
        return None
    year, month = today.year, today.month
    last_day = calendar.monthrange(year, month)[1]
    candidate = date(year, month, min(day_of_month, last_day))
    if candidate < today:
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
        last_day = calendar.monthrange(year, month)[1]
        candidate = date(year, month, min(day_of_month, last_day))
    return candidate


@router.post(
    "/register",
    response_model=RegistrationResponse,
    status_code=status.HTTP_201_CREATED,
)
def register_user(
    user_data: UserRegister,
    db: Session = Depends(get_db),
):
    existing_user = db.scalar(
        select(User).where(User.email == user_data.email)
    )

    if existing_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already registered",
        )

    new_user = User(
        first_name=user_data.first_name.strip(),
        last_name=user_data.last_name.strip(),
        email=user_data.email,
        hashed_password=hash_password(user_data.password),
    )

    db.add(new_user)
    db.flush()

    new_wallet = Wallet(
        user_id=new_user.id,
        currency="NGN",
    )

    db.add(new_wallet)
    db.add(SavingsWallet(user_id=new_user.id, name="Savings", category="Savings"))
    raw_token = _issue_token(db, new_user, "verify_email", EMAIL_VERIFY_TTL)
    db.commit()
    db.refresh(new_user)

    email_sent = True
    try:
        _send_action_email(new_user.email, "verify_email", raw_token)
    except EmailDeliveryError:
        logger.warning("Verification email delivery failed")
        email_sent = False

    return {**UserResponse.model_validate(new_user).model_dump(), "verification_email_sent": email_sent}


@router.post("/login", response_model=TokenResponse)
def login_user(
    user_data: UserLogin,
    request: Request,
    db: Session = Depends(get_db),
):
    client_address = request.client.host if request.client else "unknown"
    bucket_key = login_bucket(user_data.email, client_address)
    if is_login_blocked(db, bucket_key):
        raise HTTPException(status_code=429, detail="Too many failed sign-in attempts; try again in 15 minutes")
    user = db.scalar(
        select(User).where(User.email == user_data.email)
    )

    if not user or not verify_password(
        user_data.password,
        user.hashed_password,
    ):
        record_login_failure(db, bucket_key)
        if user is not None:
            record_audit(db, user_id=user.id, actor_type="system", action="auth.login_failed", resource_type="user", resource_id=user.id)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )

    access_token = create_access_token(str(user.id), user.token_version)
    db.execute(delete(AuthThrottle).where(AuthThrottle.bucket_key == bucket_key))
    record_audit(db, user_id=user.id, action="auth.login", resource_type="user", resource_id=user.id)
    db.commit()

    return {
        "access_token": access_token,
        "token_type": "bearer",
        "email_verified": user.email_verified,
    }


@router.post("/verify-email")
def verify_email(body: TokenRequest, db: Session = Depends(get_db)):
    action_token = _consume_token(db, body.token, "verify_email")
    if action_token is None:
        db.rollback()
        raise HTTPException(400, "Verification token is invalid, expired, or already used")
    user = db.scalar(select(User).where(User.id == action_token.user_id))
    if user is None:
        db.rollback()
        raise HTTPException(400, "Verification token is invalid, expired, or already used")
    user.email_verified = True
    db.commit()
    return {"email_verified": True}


@router.post("/resend-verification", status_code=202)
def resend_verification(body: EmailRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email))
    if user is not None and not user.email_verified and _within_email_limit(db, user, "verify_email"):
        raw_token = _issue_token(db, user, "verify_email", EMAIL_VERIFY_TTL)
        db.commit()
        try:
            _send_action_email(user.email, "verify_email", raw_token)
        except EmailDeliveryError:
            logger.warning("Verification email delivery failed")
    return {"message": "If the account needs verification, a message will be sent to its email address."}


@router.post("/email/change")
def change_email(
    body: EmailChangeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not verify_password(body.current_password, current_user.hashed_password):
        raise HTTPException(401, "Current password is incorrect")
    existing = db.scalar(select(User.id).where(User.email == body.new_email, User.id != current_user.id))
    if existing is not None:
        raise HTTPException(409, "Email address is already in use")

    current_user.email = body.new_email
    current_user.email_verified = False
    current_user.token_version += 1
    now = datetime.now(timezone.utc)
    for prior in db.scalars(select(AuthActionToken).where(
        AuthActionToken.user_id == current_user.id,
        AuthActionToken.consumed_at.is_(None),
    )).all():
        prior.consumed_at = now
    raw_token = _issue_token(db, current_user, "verify_email", EMAIL_VERIFY_TTL)
    record_audit(db, user_id=current_user.id, action="auth.email_change_requested", resource_type="user", resource_id=current_user.id)
    db.commit()

    email_sent = True
    try:
        _send_action_email(current_user.email, "verify_email", raw_token)
    except EmailDeliveryError:
        logger.warning("Verification email delivery failed")
        email_sent = False
    return {
        "email": current_user.email,
        "email_verified": False,
        "verification_email_sent": email_sent,
        "reauthentication_required": True,
    }


@router.post("/password-reset/request", status_code=202)
def request_password_reset(body: EmailRequest, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email))
    if user is not None and _within_email_limit(db, user, "password_reset"):
        raw_token = _issue_token(db, user, "password_reset", PASSWORD_RESET_TTL)
        db.commit()
        try:
            _send_action_email(user.email, "password_reset", raw_token)
        except EmailDeliveryError:
            logger.warning("Password reset email delivery failed")
    return {"message": "If the account exists, password reset instructions will be sent."}


@router.post("/password-reset/confirm")
def confirm_password_reset(body: PasswordResetRequest, db: Session = Depends(get_db)):
    action_token = _consume_token(db, body.token, "password_reset")
    if action_token is None:
        db.rollback()
        raise HTTPException(400, "Reset token is invalid, expired, or already used")
    user = db.scalar(select(User).where(User.id == action_token.user_id))
    if user is None:
        db.rollback()
        raise HTTPException(400, "Reset token is invalid, expired, or already used")
    user.hashed_password = hash_password(body.new_password)
    user.token_version += 1
    now = datetime.now(timezone.utc)
    for active_token in db.scalars(select(AuthActionToken).where(
        AuthActionToken.user_id == user.id,
        AuthActionToken.consumed_at.is_(None),
    )).all():
        active_token.consumed_at = now
    db.commit()
    return {"password_reset": True}


@router.post("/logout")
def logout(current_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    record_audit(db, user_id=current_user.id, action="auth.logout", resource_type="user", resource_id=current_user.id)
    current_user.token_version += 1
    db.commit()
    return {"logged_out": True}


@router.get("/me", response_model=UserResponse)
def get_my_profile(
    current_user: User = Depends(get_current_user),
):
    return current_user


@router.get("/export")
def export_my_data(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    account = db.scalar(select(CollectionAccount).where(CollectionAccount.user_id == current_user.id))
    verifications = db.scalars(select(KYCVerification).where(KYCVerification.user_id == current_user.id).order_by(KYCVerification.id)).all()
    wallets = db.scalars(select(SavingsWallet).where(SavingsWallet.user_id == current_user.id).order_by(SavingsWallet.id)).all()
    beneficiaries = db.scalars(select(Beneficiary).where(Beneficiary.user_id == current_user.id).order_by(Beneficiary.id)).all()
    rules = db.scalars(select(SplitRule).where(SplitRule.user_id == current_user.id).order_by(SplitRule.priority, SplitRule.id)).all()
    cycles = db.scalars(select(PayCycle).where(PayCycle.user_id == current_user.id).order_by(PayCycle.id)).all()
    transactions = db.scalars(select(LedgerEntry).where(LedgerEntry.user_id == current_user.id).order_by(LedgerEntry.id)).all()
    payload = {
        "exported_at": datetime.now(timezone.utc),
        "profile": {
            "id": current_user.id,
            "first_name": current_user.first_name,
            "last_name": current_user.last_name,
            "email": current_user.email,
            "email_verified": current_user.email_verified,
            "country": current_user.country,
            "phone_number": current_user.phone_number,
            "expected_salary_day": current_user.expected_salary_day,
            "kyc_verified": current_user.is_kyc_verified,
            "created_at": current_user.created_at,
        },
        "salary_account": None if account is None else {
            "account_number": account.account_number,
            "bank_code": account.bank_code,
            "bank_name": account.bank_name,
            "account_name": account.account_name,
            "currency": account.currency,
            "created_at": account.created_at,
        },
        "verification_history": [{
            "provider": item.provider,
            "verification_type": item.verification_type,
            "status": item.status.value,
            "submitted_at": item.submitted_at,
            "completed_at": item.completed_at,
        } for item in verifications],
        "wallets": [{
            "id": item.id,
            "name": item.name,
            "category": item.category,
            "description": item.description,
            "target_amount_kobo": item.target_amount_kobo,
            "balance_kobo": savings_wallet_balance(db, item.id),
            "currency": item.currency,
            "is_active": item.is_active,
            "created_at": item.created_at,
        } for item in wallets],
        "salary_balance_kobo": user_balance(db, current_user.id, "salary"),
        "beneficiaries": [{
            "id": item.id,
            "name": item.name,
            "category": item.category,
            "bank_code": item.bank_code,
            "bank_name": item.bank_name,
            "account_number": item.account_number,
            "narration": item.narration,
            "created_at": item.created_at,
        } for item in beneficiaries],
        "split_rules": [{
            "id": item.id,
            "wallet_id": item.wallet_id,
            "beneficiary_id": item.beneficiary_id,
            "name": item.name,
            "kind": item.kind.value,
            "amount": item.amount,
            "priority": item.priority,
            "is_savings": item.is_savings,
            "is_active": item.is_active,
            "created_at": item.created_at,
        } for item in rules],
        "pay_cycles": [{
            "id": item.id,
            "cycle_key": item.cycle_key,
            "amount_kobo": item.amount_kobo,
            "execution_type": item.execution_type,
            "status": item.status,
            "created_at": item.created_at,
        } for item in cycles],
        "transactions": [{
            "id": item.id,
            "cycle_id": item.cycle_id,
            "rule_id": item.rule_id,
            "amount_kobo": item.amount_kobo,
            "direction": item.direction,
            "status": item.status.value,
            "reason": item.reason,
            "source_name": item.source_name,
            "source_detail": item.source_detail,
            "destination_name": item.destination_name,
            "destination_detail": item.destination_detail,
            "provider_reference": item.provider_reference,
            "created_at": item.created_at,
        } for item in transactions],
    }
    record_audit(db, user_id=current_user.id, action="user.data_exported", resource_type="user", resource_id=current_user.id)
    db.commit()
    return Response(
        content=json.dumps(jsonable_encoder(payload), ensure_ascii=False, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="paysplit-data-export-{current_user.id}.json"'},
    )


@router.put("/profile", response_model=UserResponse)
def update_profile(
    body: ProfileUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not current_user.email_verified:
        raise HTTPException(403, "Verify your email before completing profile setup")
    current_user.country = body.country.upper()
    current_user.phone_number = body.phone_number
    current_user.expected_salary_day = body.expected_salary_day
    record_audit(db, user_id=current_user.id, action="profile.updated", resource_type="user", resource_id=current_user.id)
    db.commit()
    db.refresh(current_user)
    return current_user


@router.get("/salary-schedule", response_model=SalaryScheduleResponse)
def get_salary_schedule(current_user: User = Depends(get_current_user)):
    local_today = datetime.now(ZoneInfo("Africa/Lagos")).date()
    next_date = _next_expected_salary_date(current_user.expected_salary_day, local_today)
    return SalaryScheduleResponse(
        expected_salary_day=current_user.expected_salary_day,
        next_expected_salary_date=next_date,
        next_expected_split_date=next_date,
        is_estimate=True,
    )
