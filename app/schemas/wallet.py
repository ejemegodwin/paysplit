from datetime import datetime

from pydantic import BaseModel, ConfigDict


class WalletResponse(BaseModel):
    id: int
    user_id: int
    currency: str
    balance_kobo: int
    savings_balance_kobo: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
