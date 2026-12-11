import json

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.services.dojah_webhook import verify_dojah_signature
from app.services.kyc_webhook_service import process_kyc_event


router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.post("/dojah/kyc")
async def receive_dojah_kyc_webhook(
    request: Request,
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

    return {
        "received": True,
        "processed": processed,
    }