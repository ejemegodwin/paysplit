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
