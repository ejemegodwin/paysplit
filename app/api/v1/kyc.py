import secrets
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.models import KYCStatus, KYCVerification, User
from app.schemas.kyc import KYCSubmission, KYCStartResponse


router = APIRouter(prefix="/kyc", tags=["KYC"])


@router.post(
    "/start",
    response_model=KYCStartResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_kyc_verification(
    submission: KYCSubmission,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    if not settings.DOJAH_WIDGET_ID:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="KYC provider is not configured",
        )

    reference_id = secrets.token_urlsafe(24)

    verification = KYCVerification(
        user_id=current_user.id,
        provider="Dojah",
        verification_type=submission.verification_type,
        provider_reference=reference_id,
        status=KYCStatus.PENDING,
    )

    db.add(verification)
    db.commit()
    db.refresh(verification)

    query = urlencode({
        "widget_id": settings.DOJAH_WIDGET_ID,
        "reference_id": reference_id,
    })

    verification_url = f"https://identity.dojah.io/?{query}"

    return {
        "id": verification.id,
        "provider_reference": reference_id,
        "verification_url": verification_url,
        "status": verification.status,
    }
