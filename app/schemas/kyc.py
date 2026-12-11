from datetime import datetime

from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.models.kyc import KYCStatus


class KYCSubmission(BaseModel):
    verification_type: Literal["NIN", "BVN"]


class KYCResponse(BaseModel):
    id: int
    user_id: int
    provider: str
    verification_type: str
    provider_reference: str
    status: KYCStatus
    failure_reason: str | None
    submitted_at: datetime
    completed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)

class KYCStartResponse(BaseModel):
    id: int
    provider_reference: str
    verification_url: str
    status: KYCStatus

    model_config = ConfigDict(from_attributes=True)
