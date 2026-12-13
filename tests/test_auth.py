import pytest
import re
import calendar
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.exc import IntegrityError as SQLIntegrityError

from app.core.database import Base, get_db
from app.main import app
from app.models import AdminActionToken, AdminUser, AuthActionToken, CollectionAccount, LedgerEntry, LedgerPosting, PayCycle, RuleKind, SplitRule, TransferStatus, User, Wallet
from app.core.security import hash_password
from app.models import NotificationOutbox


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
TEST_EMAILS = []


def _registration_payload(email, password="TestPassword123!"):
    return {
        "first_name": "Test",
        "last_name": "User",
        "email": email,
        "password": password,
    }


def _register(client, email, password="TestPassword123!"):
    return client.post("/api/v1/auth/register", json=_registration_payload(email, password))


def _verification_token(email, purpose="Verify"):
    message = next(item for item in reversed(TEST_EMAILS) if item["recipient"] == email and purpose in item["subject"])
    return re.search(r"One-time token: ([A-Za-z0-9_-]+)", message["body"]).group(1)


def _verify_email(client, email):
    token = _verification_token(email)
    response = client.post("/api/v1/auth/verify-email", json={"token": token})
    assert response.status_code == 200
    return response


def override_get_db():
    db = TestingSessionLocal()

    try:
        yield db
    finally:
        db.close()


def test_simulated_transfer_cannot_be_retried(client):
    email = "simulation-payout-block@example.com"
    _register(client, email)
    _verify_email(client, email)
    token = client.post("/api/v1/auth/login", json={
        "email": email,
        "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == email).one()
        user.is_kyc_verified = True
        db.commit()
    finally:
        db.close()

    beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "Simulation Recipient",
        "bank_code": "001",
        "account_number": "1234567890",
    })
    assert beneficiary.status_code == 201
    rule = client.post("/api/v1/rules", headers=headers, json={
        "name": "Simulation transfer",
        "kind": "fixed",
        "amount": 50000,
        "beneficiary_id": beneficiary.json()["id"],
    })
    assert rule.status_code == 201

    cycle = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "simulation-payout-block",
        "amount_kobo": 100000,
    })
    assert cycle.status_code == 201
    pending = next(
        row for row in cycle.json()
        if row["direction"] == "transfer" and row["status"] == "pending"
    )

    retry = client.post(
        f"/api/v1/payments/transfers/{pending['id']}/retry",
        headers=headers,
    )
    assert retry.status_code == 409

@pytest.fixture
def client(monkeypatch):
    TEST_EMAILS.clear()
    monkeypatch.setattr(
        "app.api.v1.auth.send_email",
        lambda recipient, subject, body: TEST_EMAILS.append({"recipient": recipient, "subject": subject, "body": body}),
    )
    Base.metadata.create_all(bind=test_engine)
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=test_engine)


def test_register_user(client):
    response = _register(client, "test@example.com")

    assert response.status_code == 201
    assert response.json()["email"] == "test@example.com"
    assert response.json()["first_name"] == "Test"
    assert response.json()["email_verified"] is False
    assert response.json()["verification_email_sent"] is True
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
    user_data = _registration_payload("test@example.com")

    client.post("/api/v1/auth/register", json=user_data)

    response = client.post(
        "/api/v1/auth/register",
        json=user_data,
    )

    assert response.status_code == 409


def test_login_user(client):
    _register(client, "test@example.com")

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
    assert response.json()["email_verified"] is False


def test_login_limits_repeated_failures_without_storing_email(client):
    _register(client, "throttled@example.com")
    for _ in range(5):
        response = client.post("/api/v1/auth/login", json={
            "email": "throttled@example.com", "password": "WrongPassword123!",
        })
        assert response.status_code == 401
    blocked = client.post("/api/v1/auth/login", json={
        "email": "throttled@example.com", "password": "TestPassword123!",
    })
    assert blocked.status_code == 429
    db = TestingSessionLocal()
    try:
        from app.models import AuthThrottle
        bucket = db.query(AuthThrottle).one()
        assert len(bucket.bucket_key) == 64
        assert "throttled@example.com" not in bucket.bucket_key
        assert bucket.failures == 5
    finally:
        db.close()


def test_dashboard_combines_income_balances_schedule_and_onboarding(client):
    _register(client, "dashboard@example.com")
    _verify_email(client, "dashboard@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "dashboard@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    profile = client.put("/api/v1/auth/profile", headers=headers, json={
        "country": "NG", "phone_number": "+2348012345678", "expected_salary_day": 31,
    })
    assert profile.status_code == 200
    run = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "dashboard-salary", "amount_kobo": 100000,
    })
    assert run.status_code == 201

    dashboard = client.get("/api/v1/dashboard/me", headers=headers)
    assert dashboard.status_code == 200
    body = dashboard.json()
    assert body["salary_balance_kobo"] == 100000
    assert body["salary_received_this_month_kobo"] == 100000
    assert body["allocated_this_month_kobo"] == 0
    assert body["wallet_balance_kobo"] == 0
    assert body["expected_salary_day"] == 31
    assert body["expected_dates_are_estimates"] is True
    assert body["run_now_available"] is False
    assert "complete_kyc" in body["onboarding_actions"]


def test_user_data_export_is_scoped_and_excludes_credentials(client):
    _register(client, "export-me@example.com")
    _register(client, "export-other@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "export-me@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    response = client.get("/api/v1/auth/export", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert "application/json" in response.headers["content-type"]
    assert "attachment" in response.headers["content-disposition"]
    exported = response.json()
    assert exported["profile"]["email"] == "export-me@example.com"
    assert exported["transactions"] == []
    assert "hashed_password" not in response.text
    assert "export-other@example.com" not in response.text


def test_beneficiary_lookup_uses_hepaid_adapter_without_saving(client, monkeypatch):
    _register(client, "lookup@example.com")
    _verify_email(client, "lookup@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "lookup@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    class FakeHePaidClient:
        def resolve_bank_account(self, bank_code, account_number):
            assert bank_code == "001"
            assert account_number == "0123456789"
            return {"accountName": "Jane Doe", "bankName": "Sandbox Bank"}

    monkeypatch.setattr("app.api.v1.finance.HePaidClient", FakeHePaidClient)
    response = client.post("/api/v1/beneficiaries/lookup", headers=headers, json={
        "bank_code": "001", "account_number": "0123456789",
    })
    assert response.status_code == 200
    assert response.json() == {"account_name": "Jane Doe", "bank_name": "Sandbox Bank"}
    assert client.get("/api/v1/beneficiaries", headers=headers).json() == []


def test_email_verification_and_profile_setup(client):
    _register(client, "verify@example.com")
    token = _verification_token("verify@example.com")

    db = TestingSessionLocal()
    try:
        stored = db.query(AuthActionToken).first()
        assert stored is not None
        assert stored.token_hash != token
    finally:
        db.close()

    verified = client.post("/api/v1/auth/verify-email", json={"token": token})
    assert verified.status_code == 200
    assert verified.json()["email_verified"] is True
    assert client.post("/api/v1/auth/verify-email", json={"token": token}).status_code == 400

    access = client.post("/api/v1/auth/login", json={
        "email": "verify@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    profile = client.put("/api/v1/auth/profile", headers={"Authorization": f"Bearer {access}"}, json={
        "country": "ng", "phone_number": "+2348012345678", "expected_salary_day": 31,
    })
    assert profile.status_code == 200
    assert profile.json()["country"] == "NG"
    assert profile.json()["expected_salary_day"] == 31
    schedule = client.get("/api/v1/auth/salary-schedule", headers={"Authorization": f"Bearer {access}"})
    assert schedule.status_code == 200
    assert schedule.json()["is_estimate"] is True
    assert schedule.json()["next_expected_salary_date"] == schedule.json()["next_expected_split_date"]
    expected_date = date.fromisoformat(schedule.json()["next_expected_salary_date"])
    assert expected_date.day == min(31, calendar.monthrange(expected_date.year, expected_date.month)[1])


def test_email_change_reauthenticates_and_verifies_new_address(client):
    _register(client, "placeholder@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "placeholder@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    changed = client.post("/api/v1/auth/email/change", headers={
        "Authorization": f"Bearer {token}",
    }, json={
        "new_email": "real-inbox@example.com",
        "current_password": "TestPassword123!",
    })
    assert changed.status_code == 200
    assert changed.json()["verification_email_sent"] is True
    assert changed.json()["reauthentication_required"] is True
    assert TEST_EMAILS[-1]["recipient"] == "real-inbox@example.com"
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401

    new_token = client.post("/api/v1/auth/login", json={
        "email": "real-inbox@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"}).json()["email_verified"] is False
    assert client.post("/api/v1/auth/verify-email", json={
        "token": _verification_token("real-inbox@example.com"),
    }).json()["email_verified"] is True


def test_password_reset_uses_one_time_token(client):
    _register(client, "reset@example.com")
    old_access_token = client.post("/api/v1/auth/login", json={
        "email": "reset@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    request = client.post("/api/v1/auth/password-reset/request", json={"email": "reset@example.com"})
    assert request.status_code == 202
    token = _verification_token("reset@example.com", purpose="Reset")

    reset = client.post("/api/v1/auth/password-reset/confirm", json={
        "token": token, "new_password": "NewPassword456!",
    })
    assert reset.status_code == 200
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access_token}"}).status_code == 401
    assert client.post("/api/v1/auth/password-reset/confirm", json={
        "token": token, "new_password": "NewPassword456!",
    }).status_code == 400
    assert client.post("/api/v1/auth/login", json={
        "email": "reset@example.com", "password": "TestPassword123!",
    }).status_code == 401
    assert client.post("/api/v1/auth/login", json={
        "email": "reset@example.com", "password": "NewPassword456!",
    }).status_code == 200


def test_logout_revokes_current_access_token(client):
    _register(client, "logout@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "logout@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 200
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401


def test_unverified_email_cannot_edit_profile_or_create_financial_configuration(client):
    _register(client, "pending-email@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "pending-email@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    profile = client.put("/api/v1/auth/profile", headers=headers, json={
        "country": "NG", "phone_number": "+2348012345678", "expected_salary_day": 25,
    })
    beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "Recipient", "bank_code": "001", "account_number": "1234567890",
    })
    kyc = client.post("/api/v1/kyc/start", headers=headers, json={"verification_type": "NIN"})
    assert profile.status_code == 403
    assert beneficiary.status_code == 403
    assert kyc.status_code == 403


def test_registration_reports_email_delivery_failure_without_losing_account(client, monkeypatch):
    from app.services.email_delivery import EmailDeliveryError

    def fail_delivery(*_args, **_kwargs):
        raise EmailDeliveryError("unavailable")

    monkeypatch.setattr("app.api.v1.auth.send_email", fail_delivery)
    response = _register(client, "mail-failure@example.com")
    assert response.status_code == 201
    assert response.json()["verification_email_sent"] is False
    login = client.post("/api/v1/auth/login", json={
        "email": "mail-failure@example.com", "password": "TestPassword123!",
    })
    assert login.status_code == 200


def test_login_with_wrong_password(client):
    _register(client, "test@example.com")

    response = client.post(
        "/api/v1/auth/login",
        json={
            "email": "test@example.com",
            "password": "WrongPassword123!",
        },
    )

    assert response.status_code == 401


def test_access_profile_with_token(client):
    _register(client, "test@example.com")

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
    _register(client, "split@example.com")
    _verify_email(client, "split@example.com")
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
    pdf_receipt = client.get(f"/api/v1/transactions/{income_id}/receipt.pdf", headers=headers)
    assert pdf_receipt.status_code == 200
    assert pdf_receipt.content.startswith(b"%PDF-1.4")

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
        **_registration_payload("other-user@example.com"),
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

    assert client.delete(f"/api/v1/beneficiaries/{first_beneficiary['id']}", headers=headers).status_code == 409
    assert client.delete(f"/api/v1/rules/{first_rule['id']}", headers=headers).status_code == 204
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
    _register(client, "unverified-split@example.com")
    _verify_email(client, "unverified-split@example.com")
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
    preview = client.get("/api/v1/cycles/preview", headers=headers)
    assert preview.status_code == 200
    assert preview.json()["execution_allowed"] is False
    assert preview.json()["block_reason"] == "kyc_required"


def test_manual_run_uses_unallocated_ledger_funds_without_new_income(client):
    _register(client, "manual-run@example.com")
    _verify_email(client, "manual-run@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "manual-run@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    db = TestingSessionLocal()
    try:
        db.query(User).filter(User.email == "manual-run@example.com").update({User.is_kyc_verified: True})
        db.commit()
    finally:
        db.close()

    salary = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "manual-source-salary", "amount_kobo": 100000,
    })
    assert salary.status_code == 201
    client.post("/api/v1/rules", headers=headers, json={
        "name": "Emergency savings", "kind": "fixed", "amount": 40000,
        "priority": 1, "is_savings": True,
    })

    preview = client.get("/api/v1/cycles/preview", headers=headers)
    assert preview.status_code == 200
    assert preview.json()["eligible_amount_kobo"] == 100000
    assert preview.json()["estimated_allocations"][0]["requested_amount_kobo"] == 40000
    assert preview.json()["estimated_remaining_kobo"] == 60000

    run = client.post("/api/v1/cycles/run-now", headers=headers, json={"cycle_key": "manual-run-1"})
    assert run.status_code == 201
    assert run.json()["execution_type"] == "manual"
    assert all(item["direction"] != "income" for item in run.json()["entries"])
    assert client.get("/api/v1/wallets/me", headers=headers).json()["balance_kobo"] == 60000
    assert client.get("/api/v1/wallets/me", headers=headers).json()["savings_balance_kobo"] == 40000
    assert client.post("/api/v1/cycles/run-now", headers=headers, json={
        "cycle_key": "manual-run-1",
    }).status_code == 409

def test_get_my_wallet(client):
    # Register a user (wallet should be created automatically).
    _register(client, "wallet@example.com")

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


def test_savings_wallet_crud_target_progress_and_rule_link(client):
    _register(client, "goals@example.com")
    _verify_email(client, "goals@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "goals@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    created = client.post("/api/v1/wallets/savings", headers=headers, json={
        "name": "Emergency fund", "category": "Emergency",
        "description": "Unexpected expenses", "target_amount_kobo": 200000,
    })
    assert created.status_code == 201
    wallet = created.json()
    assert wallet["balance_kobo"] == 0
    assert wallet["target_progress_basis_points"] == 0

    rule = client.post("/api/v1/rules", headers=headers, json={
        "name": "Emergency fund allocation", "kind": "fixed", "amount": 50000,
        "priority": 1, "is_savings": True, "wallet_id": wallet["id"],
    })
    assert rule.status_code == 201
    assert rule.json()["wallet_id"] == wallet["id"]

    duplicate = client.post("/api/v1/rules", headers=headers, json={
        "name": "Duplicate rule", "kind": "fixed", "amount": 10000,
        "priority": 2, "is_savings": True, "wallet_id": wallet["id"],
    })
    assert duplicate.status_code == 409

    db = TestingSessionLocal()
    try:
        db.query(User).filter(User.email == "goals@example.com").update({User.is_kyc_verified: True})
        db.commit()
    finally:
        db.close()
    cycle = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "wallet-goal-funding", "amount_kobo": 100000,
    })
    assert cycle.status_code == 201

    details = client.get(f"/api/v1/wallets/savings/{wallet['id']}", headers=headers)
    assert details.status_code == 200
    assert details.json()["balance_kobo"] == 50000
    assert details.json()["target_progress_basis_points"] == 2500
    assert client.get("/api/v1/wallets/savings", headers=headers).status_code == 200
    assert client.delete(f"/api/v1/wallets/savings/{wallet['id']}", headers=headers).status_code == 409


def test_database_rejects_concurrent_duplicate_active_wallet_rules(client):
    _register(client, "unique-rule@example.com")
    _verify_email(client, "unique-rule@example.com")
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == "unique-rule@example.com").one()
        from app.models import SavingsWallet
        wallet = db.query(SavingsWallet).filter(SavingsWallet.user_id == user.id).one()
        db.add(SplitRule(user_id=user.id, wallet_id=wallet.id, name="first", kind=RuleKind.FIXED,
                         amount=100, is_savings=True, is_active=True))
        db.commit()
        db.add(SplitRule(user_id=user.id, wallet_id=wallet.id, name="duplicate", kind=RuleKind.FIXED,
                         amount=200, is_savings=True, is_active=True))
        with pytest.raises(SQLIntegrityError):
            db.commit()
        db.rollback()
    finally:
        db.close()


def test_beneficiary_details_rule_pause_and_safe_removal(client):
    _register(client, "beneficiary-details@example.com")
    _verify_email(client, "beneficiary-details@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "beneficiary-details@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "Mother", "category": "Family", "bank_code": "001",
        "bank_name": "Demo Bank", "account_number": "1234567890", "narration": "Monthly support",
    }).json()
    rule = client.post("/api/v1/rules", headers=headers, json={
        "name": "Family support", "kind": "fixed", "amount": 10000,
        "priority": 2, "beneficiary_id": beneficiary["id"],
    }).json()
    detail = client.get(f"/api/v1/beneficiaries/{beneficiary['id']}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["category"] == "Family"
    assert detail.json()["account_number_masked"].endswith("7890")
    assert detail.json()["split_rule"]["id"] == rule["id"]
    assert client.delete(f"/api/v1/beneficiaries/{beneficiary['id']}", headers=headers).status_code == 409

    paused = client.patch(f"/api/v1/rules/{rule['id']}/status", headers=headers, json={"is_active": False})
    assert paused.status_code == 200
    assert paused.json()["is_active"] is False
    resumed = client.patch(f"/api/v1/rules/{rule['id']}/status", headers=headers, json={"is_active": True})
    assert resumed.status_code == 200
    assert resumed.json()["is_active"] is True
    assert client.delete(f"/api/v1/rules/{rule['id']}", headers=headers).status_code == 204
    assert client.delete(f"/api/v1/beneficiaries/{beneficiary['id']}", headers=headers).status_code == 204


def test_savings_wallet_isolation_and_validation(client):
    _register(client, "wallet-owner@example.com")
    _register(client, "wallet-other@example.com")
    _verify_email(client, "wallet-owner@example.com")
    _verify_email(client, "wallet-other@example.com")
    owner_token = client.post("/api/v1/auth/login", json={
        "email": "wallet-owner@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    other_token = client.post("/api/v1/auth/login", json={
        "email": "wallet-other@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}
    other_headers = {"Authorization": f"Bearer {other_token}"}
    made = client.post("/api/v1/wallets/savings", headers=owner_headers, json={
        "name": "Travel", "category": "Travel",
    })
    assert made.status_code == 201
    wallet_id = made.json()["id"]
    assert client.get(f"/api/v1/wallets/savings/{wallet_id}", headers=other_headers).status_code == 404
    assert client.post("/api/v1/wallets/savings", headers=owner_headers, json={
        "name": "Invalid", "category": "Crypto",
    }).status_code == 422


def test_audit_log_records_safe_user_events_and_is_scoped(client):
    _register(client, "audit-user@example.com")
    _verify_email(client, "audit-user@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "audit-user@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    made = client.post("/api/v1/wallets/savings", headers=headers, json={
        "name": "Rainy day", "category": "Emergency", "target_amount_kobo": 100000,
    })
    assert made.status_code == 201
    events = client.get("/api/v1/audit/me", headers=headers)
    assert events.status_code == 200
    actions = {event["action"] for event in events.json()}
    assert "auth.login" in actions
    assert "wallet.created" in actions
    assert all("email" not in event and "password" not in event for event in events.json())
    assert client.get("/api/v1/audit/me", params={"limit": 101}, headers=headers).status_code == 422


def test_reconciliation_reports_pending_transfer_and_ledger_mismatch(client):
    _register(client, "reconcile@example.com")
    _verify_email(client, "reconcile@example.com")
    token = client.post("/api/v1/auth/login", json={
        "email": "reconcile@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    db = TestingSessionLocal()
    try:
        db.query(User).filter(User.email == "reconcile@example.com").update({User.is_kyc_verified: True})
        db.commit()
    finally:
        db.close()
    beneficiary = client.post("/api/v1/beneficiaries", headers=headers, json={
        "name": "Test recipient", "bank_code": "001", "account_number": "1234567890",
    }).json()
    client.post("/api/v1/rules", headers=headers, json={
        "name": "Transfer rule", "kind": "fixed", "amount": 20000,
        "beneficiary_id": beneficiary["id"],
    })
    cycle = client.post("/api/v1/cycles/execute", headers=headers, json={
        "cycle_key": "reconciliation-cycle", "amount_kobo": 50000,
    })
    assert cycle.status_code == 201
    transfer = next(row for row in cycle.json() if row["direction"] == "transfer")

    report = client.get("/api/v1/reconciliation/me", headers=headers)
    assert report.status_code == 200
    assert report.json()["status"] == "awaiting_provider_confirmation"
    assert report.json()["pending_transfer_count"] == 1
    assert report.json()["pending_transfers"][0]["transaction_id"] == transfer["id"]

    db = TestingSessionLocal()
    try:
        posting = db.query(LedgerPosting).filter(
            LedgerPosting.event_key == f"ledger-entry:{transfer['id']}:allocation",
            LedgerPosting.side == "debit",
        ).one()
        posting.amount_kobo -= 1
        db.commit()
    finally:
        db.close()
    mismatched = client.get("/api/v1/reconciliation/me", headers=headers)
    assert mismatched.json()["status"] == "attention_required"
    assert mismatched.json()["discrepancy_count"] == 1


def test_admin_auth_is_separate_and_admin_overview_is_protected(client):
    _register(client, "customer@example.com")
    _verify_email(client, "customer@example.com")
    db = TestingSessionLocal()
    try:
        db.add(AdminUser(
            email="operator@example.com", first_name="Ops", last_name="Admin",
            hashed_password=hash_password("AdminPassword123!"),
        ))
        db.commit()
    finally:
        db.close()

    bad_login = client.post("/api/v1/admin/auth/login", json={
        "email": "operator@example.com", "password": "wrong-password",
    })
    assert bad_login.status_code == 401
    login = client.post("/api/v1/admin/auth/login", json={
        "email": "operator@example.com", "password": "AdminPassword123!",
    })
    assert login.status_code == 200
    admin_token = login.json()["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    overview = client.get("/api/v1/admin/overview", headers=admin_headers)
    assert overview.status_code == 200
    assert overview.json()["registered_users"] == 1
    listed_users = client.get("/api/v1/admin/users", headers=admin_headers)
    assert listed_users.status_code == 200
    assert listed_users.json()[0]["salary_payin_eligible"] is False
    assert listed_users.json()[0]["salary_payin_blockers"] == [
        "kyc_required", "salary_account_not_provisioned",
    ]
    user_detail = client.get("/api/v1/admin/users/1", headers=admin_headers)
    assert user_detail.status_code == 200
    assert user_detail.json()["user"]["email"] == "customer@example.com"
    admin_audit = client.get("/api/v1/admin/audit-events", headers=admin_headers, params={
        "action": "admin.user_detail_viewed",
    })
    assert admin_audit.status_code == 200
    assert admin_audit.json()[0]["resource_id"] == "1"

    ineligible = client.post("/api/v1/admin/simulated-payins", headers=admin_headers, json={
        "user_id": 1, "cycle_key": "admin-pay-in-unprovisioned", "amount_kobo": 80000,
    })
    assert ineligible.status_code == 409
    db = TestingSessionLocal()
    try:
        customer = db.query(User).filter(User.id == 1).one()
        customer.is_kyc_verified = True
        db.add(CollectionAccount(
            user_id=customer.id,
            provider_reference="test-collection-ref",
            provider_account_id="test-provider-account",
            account_number="0123456789",
            bank_code="001",
            bank_name="Test Bank",
            account_name="Test User",
        ))
        db.commit()
    finally:
        db.close()
    listed_users = client.get("/api/v1/admin/users", headers=admin_headers)
    assert listed_users.json()[0]["salary_payin_eligible"] is True
    assert listed_users.json()[0]["salary_payin_blockers"] == []
    simulated = client.post("/api/v1/admin/simulated-payins", headers=admin_headers, json={
        "user_id": 1, "cycle_key": "admin-pay-in-simulated", "amount_kobo": 80000,
    })
    assert simulated.status_code == 201
    assert simulated.json()["execution_type"] == "simulation"
    assert simulated.json()["entries"][0]["direction"] == "income"

    customer_token = client.post("/api/v1/auth/login", json={
        "email": "customer@example.com", "password": "TestPassword123!",
    }).json()["access_token"]
    salary = client.post("/api/v1/cycles/execute", headers={"Authorization": f"Bearer {customer_token}"}, json={
        "cycle_key": "admin-visible-salary", "amount_kobo": 50000,
    })
    assert salary.status_code == 201
    salary_rows = client.get("/api/v1/admin/salary-transactions", headers=admin_headers, params={"user_id": 1})
    assert salary_rows.status_code == 200
    assert salary_rows.json()["total"] == 2
    assert salary_rows.json()["items"][0]["amount_kobo"] == 50000
    assert client.get("/api/v1/admin/salary-transactions", headers=admin_headers, params={
        "from_date": "2026-12-15", "to_date": "2026-12-01",
    }).status_code == 422
    assert client.get("/api/v1/wallets/me", headers=admin_headers).status_code == 401

    assert client.get("/api/v1/admin/overview", headers={
        "Authorization": f"Bearer {customer_token}",
    }).status_code == 401
    assert client.post("/api/v1/admin/auth/logout", headers=admin_headers).status_code == 200
    assert client.get("/api/v1/admin/overview", headers=admin_headers).status_code == 401


def test_admin_password_reset_is_one_time_and_revokes_sessions(client, monkeypatch):
    db = TestingSessionLocal()
    try:
        db.add(AdminUser(
            email="reset-admin@example.com", first_name="Reset", last_name="Admin",
            hashed_password=hash_password("AdminPassword123!"),
        ))
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr(
        "app.api.v1.admin.send_email",
        lambda recipient, subject, body: TEST_EMAILS.append({"recipient": recipient, "subject": subject, "body": body}),
    )
    generic = client.post("/api/v1/admin/auth/password-reset/request", json={"email": "unknown-admin@example.com"})
    requested = client.post("/api/v1/admin/auth/password-reset/request", json={"email": "reset-admin@example.com"})
    assert generic.status_code == requested.status_code == 202
    assert generic.json() == requested.json()
    token = _verification_token("reset-admin@example.com", purpose="Reset")
    db = TestingSessionLocal()
    try:
        stored = db.query(AdminActionToken).one()
        assert stored.token_hash != token
    finally:
        db.close()

    old_login = client.post("/api/v1/admin/auth/login", json={
        "email": "reset-admin@example.com", "password": "AdminPassword123!",
    })
    old_token = old_login.json()["access_token"]
    reset = client.post("/api/v1/admin/auth/password-reset/confirm", json={
        "token": token, "new_password": "NewAdminPassword123!",
    })
    assert reset.status_code == 200
    assert client.get("/api/v1/admin/overview", headers={"Authorization": f"Bearer {old_token}"}).status_code == 401
    assert client.post("/api/v1/admin/auth/password-reset/confirm", json={
        "token": token, "new_password": "AnotherAdminPassword123!",
    }).status_code == 400
    assert client.post("/api/v1/admin/auth/login", json={
        "email": "reset-admin@example.com", "password": "NewAdminPassword123!",
    }).status_code == 200


def test_notification_outbox_sends_and_deduplicates(client, monkeypatch):
    _register(client, "notify@example.com")
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == "notify@example.com").one()
        user_id = user.id
        from app.services.notifications import queue_email
        queue_email(db, user_id=user_id, event_key="test-salary-1", event_type="salary_received", payload={"amount_kobo": 120050})
        queue_email(db, user_id=user_id, event_key="test-salary-1", event_type="salary_received", payload={"amount_kobo": 120050})
        db.commit()
        assert db.query(NotificationOutbox).count() == 1
    finally:
        db.close()
    delivered = []
    monkeypatch.setattr("app.workers.notification_sender.SessionLocal", TestingSessionLocal)
    monkeypatch.setattr("app.workers.notification_sender.send_email", lambda recipient, subject, body: delivered.append((recipient, subject, body)))
    from app.workers.notification_sender import deliver_once
    assert deliver_once() == {"claimed": 1, "sent": 1, "failed": 0}
    assert delivered[0][0] == "notify@example.com"
    assert "NGN 1,200.50" in delivered[0][2]
    db = TestingSessionLocal()
    try:
        event = db.query(NotificationOutbox).one()
        assert event.status == "sent"
        assert event.attempts == 1
        assert event.sent_at is not None
    finally:
        db.close()


def test_notification_outbox_retries_failed_delivery(client, monkeypatch):
    _register(client, "notify-retry@example.com")
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == "notify-retry@example.com").one()
        from app.services.notifications import queue_email
        queue_email(db, user_id=user.id, event_key="failed-then-retry", event_type="transfer_failed", payload={"amount_kobo": 7500})
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr("app.workers.notification_sender.SessionLocal", TestingSessionLocal)
    from app.services.email_delivery import EmailDeliveryError
    monkeypatch.setattr("app.workers.notification_sender.send_email", lambda *_: (_ for _ in ()).throw(EmailDeliveryError("smtp-secret-must-not-leak")))
    from app.workers.notification_sender import deliver_once
    assert deliver_once() == {"claimed": 1, "sent": 0, "failed": 1}
    db = TestingSessionLocal()
    try:
        event = db.query(NotificationOutbox).one()
        assert event.status == "failed"
        assert event.last_error == "delivery_failed"
        assert "smtp-secret" not in event.last_error
        event.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    finally:
        db.close()
    monkeypatch.setattr("app.workers.notification_sender.send_email", lambda *_: None)
    assert deliver_once() == {"claimed": 1, "sent": 1, "failed": 0}
    db = TestingSessionLocal()
    try:
        event = db.query(NotificationOutbox).one()
        assert event.status == "sent"
        assert event.attempts == 2
    finally:
        db.close()


def test_scheduled_email_jobs_queue_upcoming_and_monthly_summaries(client):
    _register(client, "scheduled-email@example.com")
    db = TestingSessionLocal()
    try:
        user = db.query(User).filter(User.email == "scheduled-email@example.com").one()
        user.email_verified = True
        user.expected_salary_day = 1
        cycle = PayCycle(user_id=user.id, cycle_key="previous-month", amount_kobo=100000, status="completed")
        db.add(cycle)
        db.flush()
        db.add_all([
            LedgerEntry(user_id=user.id, cycle_id=cycle.id, amount_kobo=100000, direction="income",
                        source_name="Salary payer", status=TransferStatus.COMPLETED,
                        provider_reference="scheduled-income", created_at=datetime(2026, 12, 10, 12)),
            LedgerEntry(user_id=user.id, cycle_id=cycle.id, amount_kobo=25000, direction="savings",
                        status=TransferStatus.COMPLETED, created_at=datetime(2026, 12, 10, 12)),
        ])
        db.commit()
        from app.workers.notification_sender import enqueue_scheduled_notifications
        fake_now = datetime(2027, 1, 1, 8, tzinfo=ZoneInfo("Africa/Lagos"))
        enqueue_scheduled_notifications(db, fake_now)
        db.commit()
        enqueue_scheduled_notifications(db, fake_now)
        db.commit()
        events = db.query(NotificationOutbox).filter(NotificationOutbox.user_id == user.id).all()
        event_by_type = {event.event_type: event for event in events}
        assert set(event_by_type) == {"upcoming_split", "monthly_summary"}
        assert event_by_type["monthly_summary"].payload["received_kobo"] == 100000
        assert event_by_type["monthly_summary"].payload["allocated_kobo"] == 25000
        assert event_by_type["upcoming_split"].payload["expected_date"] == "2027-01-01"
    finally:
        db.close()
