import hashlib
import hmac
import re

from app.core.config import settings


def verify_dojah_signature(
    payload: bytes,
    signature: str | None,
) -> bool:
    secret = settings.DOJAH_WEBHOOK_SECRET

    if not secret or not signature:
        return False

    if not re.fullmatch(r"[0-9a-fA-F]{64}", signature):
        return False

    expected_signature = hmac.new(
        secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).digest()

    received_signature = bytes.fromhex(signature)

    return hmac.compare_digest(
        expected_signature,
        received_signature,
    )