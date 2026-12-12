from app.core.database_url import normalize_database_url


def test_normalize_host_provided_postgres_urls_for_psycopg():
    assert normalize_database_url("postgres://user:pass@db.example/app") == "postgresql+psycopg://user:pass@db.example/app"
    assert normalize_database_url("postgresql://user:pass@db.example/app") == "postgresql+psycopg://user:pass@db.example/app"


def test_preserve_explicit_driver_and_sqlite_urls():
    explicit = "postgresql+psycopg://user:pass@db.example/app"
    assert normalize_database_url(explicit) == explicit
    assert normalize_database_url("sqlite:///./paysplit.db") == "sqlite:///./paysplit.db"
