from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class WalletResponse(BaseModel):
    id: int
    user_id: int
    currency: str
    balance_kobo: int
    savings_balance_kobo: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SavingsWalletCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    category: str = Field(pattern=r"^(Savings|Emergency|Rent|Bills|Education|Travel|Investment|Other)$")
    description: str | None = Field(default=None, max_length=500)
    target_amount_kobo: int | None = Field(default=None, gt=0)


class SavingsWalletUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    category: str | None = Field(default=None, pattern=r"^(Savings|Emergency|Rent|Bills|Education|Travel|Investment|Other)$")
    description: str | None = Field(default=None, max_length=500)
    target_amount_kobo: int | None = Field(default=None, gt=0)


class SavingsWalletResponse(SavingsWalletCreate):
    id: int
    currency: str
    balance_kobo: int
    target_progress_basis_points: int | None
    is_active: bool
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)
