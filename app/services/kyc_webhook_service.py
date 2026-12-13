from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import KYCStatus, KYCVerification, User
from app.services.audit import record_audit
from app.services.notifications import queue_email


def process_kyc_event(event: dict, db: Session) -> bool:
    reference_id = event.get("reference_id")

    if not isinstance(reference_id, str) or not reference_id:
        return False

    verification = db.scalar(
        select(KYCVerification)
        .where(KYCVerification.provider_reference == reference_id)
        .with_for_update()
    )

    if verification is None:
        return False

    # Never overwrite a final KYC decision.
    if verification.status in (
        KYCStatus.VERIFIED,
        KYCStatus.REJECTED,
    ):
        return True

    verification_status = event.get("verification_status")

    if verification_status in ("Ongoing", "Pending"):
        return True

    if verification_status in ("Failed", "Abandoned"):
        verification.status = KYCStatus.REJECTED

    elif verification_status == "Completed":
        data = event.get("data")
        aml = event.get("aml")

        if not isinstance(data, dict):
            return False

        steps = [
            step for step in data.values()
            if isinstance(step, dict) and "status" in step
        ]
        liveness_steps = [
            step for name, step in data.items()
            if isinstance(name, str)
            and isinstance(step, dict)
            and ("liveness" in name.lower() or "liveness" in str(step.get("type", "")).lower())
        ]

        aml_passed = (
            aml is None
            or (
                isinstance(aml, dict)
                and aml.get("status") is True
            )
        )

        passed = (
            event.get("status") is True
            and bool(steps)
            and all(step.get("status") is True for step in steps)
            and bool(liveness_steps)
            and all(step.get("status") is True for step in liveness_steps)
            and aml_passed
        )

        verification.status = (
            KYCStatus.VERIFIED if passed else KYCStatus.REJECTED
        )

    else:
        return False

    if verification.status in (KYCStatus.VERIFIED, KYCStatus.REJECTED):
        verification.completed_at = datetime.now(timezone.utc)

        user = db.scalar(
            select(User).where(User.id == verification.user_id)
        )

        if user:
            user.is_kyc_verified = (
                verification.status == KYCStatus.VERIFIED
            )
            record_audit(
                db,
                user_id=user.id,
                actor_type="system",
                action="kyc.result",
                resource_type="kyc_verification",
                resource_id=verification.id,
                details={"provider": verification.provider, "status": verification.status.value},
            )
            queue_email(
                db,
                user_id=user.id,
                event_key=f"kyc-result:{verification.id}:{verification.status.value}",
                event_type="verification_result",
                payload={"status": verification.status.value},
            )

    db.commit()
    return True
