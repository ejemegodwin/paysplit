
from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings
from app.core.database_url import normalize_database_url


# Configure database connection
database_url = normalize_database_url(settings.DATABASE_URL)
connect_args = {}

if database_url.startswith("sqlite"):
    connect_args = {"check_same_thread": False}


engine = create_engine(
    database_url,
    connect_args=connect_args,
    pool_pre_ping=True,
)


# Create database session factory
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
)


# Base class for all database models
class Base(DeclarativeBase):
    pass


# Provide a database session to API endpoints
def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()
