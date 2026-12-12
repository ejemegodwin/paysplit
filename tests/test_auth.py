import pytest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.models import LedgerPosting, User, Wallet


# Create a separate in-memory database for testing.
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


def override_get_db():
    db = TestingSessionLocal()

    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def client():
    Base.metadata.create_all(bind=test_engine)
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=test_engine)


def test_register_user(client):
    response = client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "password": "TestPassword123!",
        },
    )

    assert response.status_code == 201
    assert response.json()["email"] == "test@example.com"
    assert "hashed_password" not in response.json()

    # Verify that registration automatically created a wallet.
    db = TestingSessionLocal()

    try:
        wallet = db.query(Wallet).first()

        assert wallet is not None
        assert wallet.currency == "NGN"
    finally:
        db.close()

def test_duplicate_email_registration(client):
    user_data = {
        "email": "test@example.com",
        "password": "TestPassword123!",
    }

    client.post("/api/v1/auth/register", json=user_data)

    response = client.post(
        "/api/v1/auth/register",
        json=user_data,
    )

    assert response.status_code == 409


def test_login_user(client):
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "password": "TestPassword123!",
        },
    )

    response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "test@example.com",
            "password": "TestPassword123!",
        },
    )

    assert response.status_code == 200
    assert "access_token" in response.json()
    assert response.json()["token_type"] == "bearer"


def test_login_with_wrong_password(client):
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "password": "TestPassword123!",
        },
    )

    response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "test@example.com",
            "password": "WrongPassword123!",
        },
    )

    assert response.status_code == 401


def test_access_profile_with_token(client):
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "test@example.com",
            "password": "TestPassword123!",
        },
    )

    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "test@example.com",
            "password": "TestPassword123!",
        },
    )

    token = login_response.json()["access_token"]

    response = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["email"] == "test@example.com"


def test_access_profile_without_token(client):
    response = client.get("/api/v1/auth/me")

    assert response.status_code == 401


def test_split_cycle_obeys_priority_and_skips_unaffordable_rules(client):
    client.post("/api/v1/auth/register", json={
        "email": "split@example.com",
        "password": "TestPassword123!",
    })
    token = client.post("/api/v1/auth/login", json={
        "email": "split@example.com",
        "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    db = TestingSessionLocal()
    try:
        db.query(User).filter(User.email == "split@example.com").update({User.is_kyc_verified: True})
        db.commit()
    finally:
        db.close()

    first_beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "First recipient", "bank_code": "001", "account_number": "1234567890",
    }).json()
    last_beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "Last recipient", "bank_code": "002", "account_number": "0987654321",
    }).json()

    # Create rules out of priority order to prove priority controls execution.
    last_rule = client.post("/api/v1/rules", headers=headers, json={
        "name": "Last recipient", "kind": "fixed", "amount": 30000,
        "priority": 3, "beneficiary_id": last_beneficiary["id"],
    }).json()
    savings_rule = client.post("/api/v1/rules", headers=headers, json={
        "name": "Savings", "kind": "fixed", "amount": 80000,
        "priority": 2, "is_savings": True,
    }).json()
    first_rule = client.post("/api/v1/rules", headers=headers, json={
        "name": "First recipient", "kind": "fixed", "amount": 50000,
        "priority": 1, "beneficiary_id": first_beneficiary["id"],
    }).json()

    response = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "priority-insufficient-funds",
        "amount_kobo": 100000,
    })

    assert response.status_code == 201
    rows = response.json()
    assert rows[0]["provider_reference"].startswith("local-simulation:user-")
    assert rows[0]["provider_reference"].endswith(":priority-insufficient-funds")
    assert [row["rule_id"] for row in rows[1:]] == [
        first_rule["id"], savings_rule["id"], last_rule["id"],
    ]
    assert [row["status"] for row in rows] == [
        "completed", "pending", "skipped", "pending",
    ]
    assert rows[1]["destination_name"] == "First recipient"
    assert rows[1]["destination_detail"].endswith("account ending 7890")
    assert "1234567890" not in rows[1]["destination_detail"]
    assert rows[2]["amount_kobo"] == 80000
    assert rows[2]["available_amount_kobo"] == 50000
    assert rows[2]["reason"] == "insufficient_funds"

    wallet = client.get("/api/v1/wallets/me", headers=headers).json()
    assert wallet["balance_kobo"] == 20000
    assert wallet["savings_balance_kobo"] == 0

    skipped = client.get("/api/v1/transactions", headers=headers, params={
        "direction": "skipped", "status": "skipped", "q": "insufficient_funds", "limit": 1,
    })
    assert skipped.status_code == 200
    assert len(skipped.json()) == 1
    assert skipped.headers["X-Total-Count"] == "1"
    assert skipped.json()[0]["reason"] == "insufficient_funds"

    income_id = rows[0]["id"]
    detail = client.get(f"/api/v1/transactions/{income_id}", headers=headers)
    assert detail.status_code == 200
    receipt = client.get(f"/api/v1/transactions/{income_id}/receipt.csv", headers=headers)
    assert receipt.status_code == 200
    assert "text/csv" in receipt.headers["content-type"]
    assert "Salary account" in receipt.text

    day = rows[0]["created_at"][:10]
    statement = client.get("/api/v1/statements.csv", headers=headers, params={
        "start_date": day, "end_date": day,
    })
    assert statement.status_code == 200
    assert "local-simulation" in statement.text
    pdf_statement = client.get("/api/v1/statements.pdf", headers=headers, params={
        "start_date": day, "end_date": day,
    })
    assert pdf_statement.status_code == 200
    assert pdf_statement.content.startswith(b"%PDF-1.4")

    client.post("/api/v1/auth/register", json={
        "email": "other-user@example.com",
        "password": "TestPassword123!",
    })
    other_token = client.post("/api/v1/auth/login", json={
        "email": "other-user@example.com",
        "password": "TestPassword123!",
    }).json()["access_token"]
    other_detail = client.get(
        f"/api/v1/transactions/{income_id}",
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert other_detail.status_code == 404

    deleted = client.delete(f"/api/v1/beneficiaries/{first_beneficiary['id']}", headers=headers)
    assert deleted.status_code == 204
    historical_detail = client.get(f"/api/v1/transactions/{rows[1]['id']}", headers=headers)
    assert historical_detail.status_code == 200
    assert historical_detail.json()["destination_name"] == "First recipient"

    db = TestingSessionLocal()
    try:
        by_event = {}
        for posting in db.query(LedgerPosting).all():
            by_event.setdefault(posting.event_key, []).append(posting)
        assert by_event
        for legs in by_event.values():
            assert len(legs) == 2
            assert sum(row.amount_kobo for row in legs if row.side == "debit") == sum(
                row.amount_kobo for row in legs if row.side == "credit"
            )
    finally:
        db.close()


def test_unverified_cycle_skips_external_transfer_for_kyc(client):
    client.post("/api/v1/auth/register", json={
        "email": "unverified-split@example.com",
        "password": "TestPassword123!",
    })
    token = client.post("/api/v1/auth/login", json={
        "email": "unverified-split@example.com",
        "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "Recipient", "bank_code": "001", "account_number": "1234567890",
    }).json()
    client.post("/api/v1/rules", headers=headers, json={
        "name": "KYC gated transfer", "kind": "fixed", "amount": 50000,
        "beneficiary_id": beneficiary["id"],
    })

    response = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "unverified-beneficiary-skip",
        "amount_kobo": 100000,
    })

    assert response.status_code == 201
    allocation = response.json()[1]
    assert allocation["status"] == "skipped"
    assert allocation["reason"] == "kyc_required"
    assert client.get("/api/v1/wallets/me", headers=headers).json()["balance_kobo"] == 100000

def test_get_my_wallet(client):
    # Register a user (wallet should be created automatically).
    client.post(
        "/api/v1/auth/register",
        json={
            "email": "wallet@example.com",
            "password": "TestPassword123!",
        },
    )

    # Log in to obtain an access token.
    login_response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "wallet@example.com",
            "password": "TestPassword123!",
        },
    )

    token = login_response.json()["access_token"]

    # Retrieve the authenticated user's wallet.
    response = client.get(
        "/api/v1/wallets/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.json()["currency"] == "NGN"
    assert response.json()["balance_kobo"] == 0
    assert response.json()["user_id"] > 0
