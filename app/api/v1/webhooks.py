import json

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.services.dojah_webhook import verify_dojah_signature
from app.services.kyc_webhook_service import process_kyc_event
from app.core.config import settings
from app.services.hepaid_events import apply_hepaid_event
from app.services.hepaid_transfers import submit_pending_transfer
from app.services.hepaid_webhook import verify_hepaid_signature
from app.models import KYCVerification, LedgerEntry, TransferStatus, User


router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.post("/dojah/kyc")
async def receive_dojah_kyc_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    payload = await request.body()

    signature = request.headers.get("x-dojah-signature")

    if not verify_dojah_signature(payload, signature):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature",
        )

    try:
        event = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        )

    if not isinstance(event, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload must be a JSON object",
        )

    processed = process_kyc_event(event, db)

    reference_id = event.get("reference_id")
    if processed and isinstance(reference_id, str):
        verification = db.scalar(select(KYCVerification).where(KYCVerification.provider_reference == reference_id))
        if verification:
            user = db.scalar(select(User).where(User.id == verification.user_id))
            if user and user.is_kyc_verified:
                pending_ids = db.scalars(select(LedgerEntry.id).where(
                    LedgerEntry.user_id == user.id,
                    LedgerEntry.direction == "transfer",
                    LedgerEntry.status == TransferStatus.PENDING,
                )).all()
                for entry_id in pending_ids:
                    background_tasks.add_task(submit_pending_transfer, entry_id)

    return {
        "received": True,
        "processed": processed,
    }


@router.post("/hepaid")
async def receive_hepaid_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
):
    if not settings.HEPAID_WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="HePaid webhook secret is not configured")
    payload = await request.body()
    signature = request.headers.get("HePaid-Signature")
    if not verify_hepaid_signature(payload, signature, settings.HEPAID_WEBHOOK_SECRET):
        raise HTTPException(status_code=401, detail="Invalid HePaid webhook signature")
    try:
        event = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    if not isinstance(event, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object")
    if event.get("mode") != "Test":
        raise HTTPException(status_code=400, detail="Only HePaid Test mode events are accepted")
    processed, transfer_ids = apply_hepaid_event(event, db)
    for entry_id in transfer_ids:
        background_tasks.add_task(submit_pending_transfer, entry_id)
    return {"received": True, "processed": processed}
