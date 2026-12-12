import secrets
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_email_verified_user
from app.models import KYCStatus, KYCVerification, User
from app.services.audit import record_audit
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
    current_user: User = Depends(get_email_verified_user),
):
    if not settings.DOJAH_FLOW_URL:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dojah EasyOnboard flow URL is not configured",
        )

    parsed_flow = urlsplit(settings.DOJAH_FLOW_URL)
    flow_host = parsed_flow.hostname.lower() if parsed_flow.hostname else ""
    if (
        parsed_flow.scheme != "https"
        or not flow_host
        or not (flow_host == "dojah.io" or flow_host.endswith(".dojah.io"))
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configured Dojah flow URL must be an HTTPS Dojah URL",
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
    db.flush()
    record_audit(db, user_id=current_user.id, action="kyc.started", resource_type="kyc_verification", resource_id=verification.id, details={"provider": "Dojah", "status": "pending"})
    db.commit()
    db.refresh(verification)

    query = dict(parse_qsl(parsed_flow.query, keep_blank_values=True))
    query["reference_id"] = reference_id
    verification_url = urlunsplit((
        parsed_flow.scheme,
        parsed_flow.netloc,
        parsed_flow.path,
        urlencode(query),
        parsed_flow.fragment,
    ))

    return {
        "id": verification.id,
        "provider_reference": reference_id,
        "verification_url": verification_url,
        "status": verification.status,
    }
