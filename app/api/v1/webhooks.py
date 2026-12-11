import json

from fastapi import APIRouter, HTTPException, Request, status

from app.services.dojah_webhook import verify_dojah_signature


router = APIRouter(prefix="/webhooks", tags=["Webhooks"])


@router.post("/dojah/kyc")
async def receive_dojah_kyc_webhook(request: Request):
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

    return {
        "received": True,
        "reference_id": event.get("reference_id"),
    }
