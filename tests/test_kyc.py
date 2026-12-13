import pytest

from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models import User, KYCStatus, KYCVerification
from app.core.security import hash_password


TEST_DATABASE_URL = "sqlite://"

test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)

TestingSessionLocal = sessionmaker(
    bind=test_engine,
    autoflush=False,
    autocommit=False,
)


@pytest.fixture
def db_session():
    Base.metadata.create_all(bind=test_engine)
    db = TestingSessionLocal()

    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=test_engine)


def create_test_user(db):
    user = User(
        email="kyc_test@example.com",
        hashed_password=hash_password("TestPassword123!"),
    )

    db.add(user)
    db.commit()
    db.refresh(user)

    return user


def test_create_pending_kyc_verification(db_session):
    user = create_test_user(db_session)

    verification = KYCVerification(
        user_id=user.id,
        provider="TestProvider",
        verification_type="NIN",
        provider_reference="test-ref-001",
    )

    db_session.add(verification)
    db_session.commit()
    db_session.refresh(verification)

    assert verification.status == KYCStatus.PENDING
    assert verification.user_id == user.id


def test_duplicate_provider_reference_rejected(db_session):
    user = create_test_user(db_session)

    first = KYCVerification(
        user_id=user.id,
        provider="TestProvider",
        verification_type="NIN",
        provider_reference="duplicate-ref",
    )

    second = KYCVerification(
        user_id=user.id,
        provider="TestProvider",
        verification_type="BVN",
        provider_reference="duplicate-ref",
    )

    db_session.add(first)
    db_session.commit()

    db_session.add(second)

    with pytest.raises(IntegrityError):
        db_session.commit()

    db_session.rollback()


def test_mark_kyc_as_verified(db_session):
    user = create_test_user(db_session)

    verification = KYCVerification(
        user_id=user.id,
        provider="TestProvider",
        verification_type="NIN",
        provider_reference="test-ref-002",
    )

    db_session.add(verification)
    db_session.commit()

    verification.status = KYCStatus.VERIFIED

    db_session.commit()
    db_session.refresh(verification)

    assert verification.status == KYCStatus.VERIFIED

from app.services.kyc_webhook_service import process_kyc_event


def create_test_verification(db, user, reference="webhook-ref-001"):
    verification = KYCVerification(
        user_id=user.id,
        provider="Dojah",
        verification_type="NIN",
        provider_reference=reference,
    )

    db.add(verification)
    db.commit()
    db.refresh(verification)

    return verification


def test_successful_kyc_webhook_verifies_user(db_session):
    user = create_test_user(db_session)
    verification = create_test_verification(db_session, user)

    event = {
        "reference_id": verification.provider_reference,
        "verification_status": "Completed",
        "status": True,
        "data": {
            "nin": {"status": True},
            "liveness": {"status": True},
        },
    }

    result = process_kyc_event(event, db_session)

    db_session.refresh(user)
    db_session.refresh(verification)

    assert result is True
    assert verification.status == KYCStatus.VERIFIED
    assert user.is_kyc_verified is True
    assert verification.completed_at is not None


def test_completed_kyc_without_liveness_is_rejected(db_session):
    user = create_test_user(db_session)
    verification = create_test_verification(db_session, user)

    event = {
        "reference_id": verification.provider_reference,
        "verification_status": "Completed",
        "status": True,
        "data": {
            "nin": {"status": True},
        },
    }

    result = process_kyc_event(event, db_session)

    db_session.refresh(user)
    db_session.refresh(verification)

    assert result is True
    assert verification.status == KYCStatus.REJECTED
    assert user.is_kyc_verified is False


def test_failed_kyc_webhook_rejects_user(db_session):
    user = create_test_user(db_session)
    verification = create_test_verification(db_session, user)

    event = {
        "reference_id": verification.provider_reference,
        "verification_status": "Failed",
    }

    result = process_kyc_event(event, db_session)

    db_session.refresh(user)
    db_session.refresh(verification)

    assert result is True
    assert verification.status == KYCStatus.REJECTED
    assert user.is_kyc_verified is False
    assert verification.completed_at is not None


def test_pending_kyc_webhook_does_not_verify_user(db_session):
    user = create_test_user(db_session)
    verification = create_test_verification(db_session, user)

    event = {
        "reference_id": verification.provider_reference,
        "verification_status": "Ongoing",
    }

    result = process_kyc_event(event, db_session)

    db_session.refresh(user)
    db_session.refresh(verification)

    assert result is True
    assert verification.status == KYCStatus.PENDING
    assert user.is_kyc_verified is False


def test_unknown_kyc_reference_is_not_processed(db_session):
    user = create_test_user(db_session)

    event = {
        "reference_id": "unknown-reference",
        "verification_status": "Completed",
        "status": True,
        "data": {"nin": {"status": True}},
    }

    result = process_kyc_event(event, db_session)

    db_session.refresh(user)

    assert result is False
    assert user.is_kyc_verified is False


def test_completed_kyc_decision_cannot_be_overwritten(db_session):
    user = create_test_user(db_session)
    verification = create_test_verification(db_session, user)

    verification.status = KYCStatus.VERIFIED
    user.is_kyc_verified = True
    db_session.commit()

    event = {
        "reference_id": verification.provider_reference,
        "verification_status": "Failed",
    }

    result = process_kyc_event(event, db_session)

    db_session.refresh(user)
    db_session.refresh(verification)

    assert result is True
    assert verification.status == KYCStatus.VERIFIED
    assert user.is_kyc_verified is True
