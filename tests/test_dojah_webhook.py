import hashlib
import hmac

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


client = TestClient(app)


def create_signature(payload: bytes, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()


def test_valid_dojah_signature(monkeypatch):
    secret = "test-webhook-secret"
    payload = b'{"reference_id": "test-ref-123"}'

    monkeypatch.setattr(
        settings,
        "DOJAH_WEBHOOK_SECRET",
        secret,
    )

    signature = create_signature(payload, secret)

    response = client.post(
        "/api/v1/webhooks/dojah/kyc",
        content=payload,
        headers={
            "x-dojah-signature": signature,
            "Content-Type": "application/json",
        },
    )

    assert response.status_code == 200
    assert response.json()["received"] is True
    assert response.json()["reference_id"] == "test-ref-123"


def test_invalid_dojah_signature(monkeypatch):
    monkeypatch.setattr(
        settings,
        "DOJAH_WEBHOOK_SECRET",
        "test-webhook-secret",
    )

    response = client.post(
        "/api/v1/webhooks/dojah/kyc",
        content=b'{"reference_id": "test-ref-123"}',
        headers={"x-dojah-signature": "invalid-signature"},
    )

    assert response.status_code == 401


def test_missing_dojah_signature(monkeypatch):
    monkeypatch.setattr(
        settings,
        "DOJAH_WEBHOOK_SECRET",
        "test-webhook-secret",
    )

    response = client.post(
        "/api/v1/webhooks/dojah/kyc",
        json={"reference_id": "test-ref-123"},
    )

    assert response.status_code == 401


def test_missing_webhook_secret(monkeypatch):
    monkeypatch.setattr(
        settings,
        "DOJAH_WEBHOOK_SECRET",
        "",
    )

    response = client.post(
        "/api/v1/webhooks/dojah/kyc",
        json={"reference_id": "test-ref-123"},
        headers={"x-dojah-signature": "a" * 64},
    )

    assert response.status_code == 401


def test_invalid_json_with_valid_signature(monkeypatch):
    secret = "test-webhook-secret"
    payload = b"not-valid-json"

    monkeypatch.setattr(
        settings,
        "DOJAH_WEBHOOK_SECRET",
        secret,
    )

    signature = create_signature(payload, secret)

    response = client.post(
        "/api/v1/webhooks/dojah/kyc",
        content=payload,
        headers={"x-dojah-signature": signature},
    )

    assert response.status_code == 400
