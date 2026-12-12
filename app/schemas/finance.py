from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.models.finance import RuleKind, TransferStatus


class BeneficiaryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    category: str = Field(default="Other", pattern=r"^(Family|Personal|Rent|Utilities|Education|Bills|Other)$")
    bank_code: str = Field(min_length=1, max_length=20)
    bank_name: str | None = Field(default=None, max_length=120)
    account_number: str = Field(min_length=6, max_length=20, pattern=r"^[0-9]+$")
    narration: str | None = Field(default=None, max_length=120)


class BeneficiaryResponse(BeneficiaryCreate):
    id: int
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class BeneficiaryLookupRequest(BaseModel):
    bank_code: str = Field(min_length=1, max_length=20)
    account_number: str = Field(min_length=6, max_length=20, pattern=r"^[0-9]+$")


class BeneficiaryLookupResponse(BaseModel):
    account_name: str
    bank_name: str | None = None


class BeneficiaryDetailResponse(BaseModel):
    id: int
    name: str
    category: str
    bank_code: str
    bank_name: str | None
    account_number_masked: str
    narration: str | None
    created_at: datetime
    split_rule: dict | None
    recent_transfers: list[dict]


class RuleCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: RuleKind
    amount: int = Field(gt=0)  # fixed: kobo; percentage: basis points
    priority: int = Field(default=10, ge=1, le=10)
    beneficiary_id: int | None = None
    wallet_id: int | None = None
    is_savings: bool = False

    @model_validator(mode="after")
    def valid_target(self):
        if self.kind == RuleKind.PERCENTAGE and self.amount > 10000:
            raise ValueError("Percentage uses basis points; maximum is 10000")
        if self.is_savings and self.beneficiary_id is not None:
            raise ValueError("Savings rules cannot have a beneficiary")
        if not self.is_savings and self.wallet_id is not None:
            raise ValueError("Transfer rules cannot have a savings wallet")
        if not self.is_savings and self.beneficiary_id is None:
            raise ValueError("Transfer rules require a beneficiary")
        return self


class RuleResponse(RuleCreate):
    id: int
    is_active: bool
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class RuleStatusUpdate(BaseModel):
    is_active: bool


class CycleRequest(BaseModel):
    cycle_key: str = Field(min_length=1, max_length=80)
    amount_kobo: int = Field(gt=0, le=10_000_000_000)


class ManualRunRequest(BaseModel):
    cycle_key: str = Field(min_length=1, max_length=80)


class SplitPreviewItem(BaseModel):
    rule_id: int
    rule_name: str
    priority: int
    destination_name: str
    destination_detail: str
    requested_amount_kobo: int
    available_amount_kobo: int
    status: str
    reason: str | None = None


class SplitPreviewResponse(BaseModel):
    eligible_amount_kobo: int
    estimated_allocations: list[SplitPreviewItem]
    estimated_remaining_kobo: int
    currency: str = "NGN"
    execution_allowed: bool
    block_reason: str | None = None


class LedgerResponse(BaseModel):
    id: int
    cycle_id: int
    rule_id: int | None
    amount_kobo: int
    available_amount_kobo: int | None
    reason: str | None
    direction: str
    source_name: str | None
    source_detail: str | None
    destination_name: str | None
    destination_detail: str | None
    status: TransferStatus
    provider_reference: str | None
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)


class CycleReceipt(BaseModel):
    cycle_id: int
    cycle_key: str
    currency: str
    amount_kobo: int
    status: str
    execution_type: str
    created_at: datetime
    entries: list[LedgerResponse]
