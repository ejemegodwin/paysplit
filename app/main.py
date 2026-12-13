from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.v1.auth import router as auth_router
from app.core.config import settings
from app.core.database import engine

from app.api.v1.webhooks import router as webhook_router
from app.api.v1.kyc import router as kyc_router
from app.api.v1.wallets import router as wallets_router
from app.api.v1.finance import router as finance_router
from app.api.v1.payments import router as payments_router
from app.api.v1.audit import router as audit_router
from app.api.v1.reconciliation import router as reconciliation_router
from app.api.v1.admin import router as admin_router
from app.api.v1.dashboard import router as dashboard_router


app = FastAPI(
    title=settings.APP_NAME,
    description="Secure salary splitting and automated payment API.",
    version="1.0.0",
)

cors_origins = [
    origin.strip()
    for origin in settings.CORS_ORIGINS.split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
)


app.include_router(auth_router, prefix="/api/v1")
app.include_router(webhook_router, prefix="/api/v1")
app.include_router(kyc_router, prefix="/api/v1")
app.include_router(wallets_router, prefix="/api/v1")
app.include_router(finance_router, prefix="/api/v1")
app.include_router(payments_router, prefix="/api/v1")
app.include_router(audit_router, prefix="/api/v1")
app.include_router(reconciliation_router, prefix="/api/v1")
app.include_router(admin_router, prefix="/api/v1")
app.include_router(dashboard_router, prefix="/api/v1")


@app.get("/", tags=["Health"])
def root():
    return {
        "message": "Welcome to PaySplit API",
        "status": "running",
    }


@app.get("/health", tags=["Health"])
def health_check():
    return {
        "status": "healthy",
        "environment": settings.APP_ENV,
    }


@app.get(
    "/ready",
    tags=["Health"],
    responses={503: {"description": "Database is unavailable"}},
)
def readiness_check():
    """Report ready only when the API can reach its configured database."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "dependencies": {"database": "unavailable"}},
        )
    return {"status": "ready", "dependencies": {"database": "available"}}
