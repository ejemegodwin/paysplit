from fastapi import FastAPI

from app.api.v1.auth import router as auth_router
from app.core.config import settings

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
