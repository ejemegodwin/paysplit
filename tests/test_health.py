
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app import main
from app.main import app


client = TestClient(app)


def test_root_endpoint():
    response = client.get("/")

    assert response.status_code == 200
    assert response.json() == {
        "message": "Welcome to PaySplit API",
        "status": "running",
    }


def test_health_endpoint():
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "healthy"
    assert response.json()["environment"] == "development"


def test_readiness_endpoint_checks_database():
    response = client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "dependencies": {"database": "available"},
    }


def test_readiness_endpoint_returns_unavailable_without_database(monkeypatch):
    def fail_connect():
        raise OperationalError("SELECT 1", {}, Exception("database unavailable"))

    monkeypatch.setattr(main.engine, "connect", fail_connect)
    response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {
        "status": "not_ready",
        "dependencies": {"database": "unavailable"},
    }
