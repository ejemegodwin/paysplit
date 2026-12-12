from datetime import datetime
from pydantic import BaseModel, ConfigDict, Field


class CollectionAccountResponse(BaseModel):
    id: int
    user_id: int
    provider_reference: str
    provider_account_id: str
    account_number: str
    bank_code: str
    bank_name: str
    account_name: str
    currency: str
    created_at: datetime
    model_config = ConfigDict(from_attributes=True)
