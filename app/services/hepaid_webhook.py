import hashlib
import hmac
import re
import time


def verify_hepaid_signature(payload: bytes, signature_header: str | None, secret: str) -> bool:
    if not secret or not signature_header:
        return False
    fields = {}
    for part in signature_header.split(","):
        if "=" not in part:
            return False
        key, value = part.strip().split("=", 1)
        fields[key] = value
    timestamp, signature = fields.get("t"), fields.get("v1")
    if not timestamp or not re.fullmatch(r"[0-9a-fA-F]{64}", signature or ""):
        return False
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except ValueError:
        return False
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)
