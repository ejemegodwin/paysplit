from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import get_db
from app.core.dependencies import get_current_user
from app.integrations.hepaid import HePaidClient, HePaidError
from app.models import CollectionAccount, PayCycle, User
from app.schemas.payments import CollectionAccountResponse
from app.models import LedgerEntry, TransferStatus
from app.services.hepaid_transfers import submit_pending_transfer

router = APIRouter(prefix="/payments", tags=["Payments"])


@router.post("/collection-account", response_model=CollectionAccountResponse, status_code=201)
def create_collection_account(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    existing = db.scalar(select(CollectionAccount).where(CollectionAccount.user_id == user.id))
    if existing:
        return existing
    if not user.email_verified:
        raise HTTPException(403, "Verify your email before provisioning a salary collection account")
    if not user.is_kyc_verified:
        raise HTTPException(403, "KYC verification is required before provisioning a salary collection account")
    if not settings.HEPAID_SECRET_KEY:
        raise HTTPException(503, "Payment provider is not configured")
    identity_type = settings.HEPAID_TEST_IDENTITY_TYPE
    identity_number = settings.HEPAID_TEST_IDENTITY_NUMBER
    if identity_type not in {"BVN", "NIN"} or not identity_number.isdigit() or len(identity_number) != 11:
        raise HTTPException(503, "Configure a provider-approved synthetic HePaid sandbox identity")

    reference = f"paysplit-user-{user.id}"
    test_name = f"PaySplit Test User {user.id}"
    provider_body = {
        "reference": reference,
        "customer": {"email": f"paysplit-test-{user.id}@example.test", "name": test_name, "externalId": str(user.id)},
        "accountName": test_name,
        "currency": "NGN",
        "identity": {
            "type": "Bvn" if identity_type == "BVN" else "Nin",
            "number": identity_number,
        },
        "metadata": {"paysplitUserId": str(user.id)},
    }
    try:
        result = HePaidClient().create_virtual_account(provider_body, f"collection-account-user-{user.id}")
    except HePaidError as exc:
        raise HTTPException(502, str(exc)) from exc

    accounts = result.get("accounts")
    if not isinstance(accounts, list) or not accounts or not isinstance(accounts[0], dict):
        raise HTTPException(502, "HePaid response did not include a collection account")
    provider_account = accounts[0]
    required = (result.get("id"), provider_account.get("accountNumber"), provider_account.get("bankCode"), provider_account.get("bankName"))
    if any(not value for value in required):
        raise HTTPException(502, "HePaid response was missing collection account details")

    item = CollectionAccount(
        user_id=user.id,
        provider_reference=reference,
        provider_account_id=result["id"],
        account_number=provider_account["accountNumber"],
        bank_code=provider_account["bankCode"],
        bank_name=provider_account["bankName"],
        account_name=provider_account.get("accountName") or test_name,
        currency=result.get("currency") or "NGN",
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


@router.get("/collection-account", response_model=CollectionAccountResponse)
def get_collection_account(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    item = db.scalar(select(CollectionAccount).where(CollectionAccount.user_id == user.id))
    if item is None:
        raise HTTPException(404, "Collection account not found")
    return item


@router.post("/transfers/{ledger_id}/retry", status_code=202)
def retry_pending_transfer(
    ledger_id: int,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    entry = db.scalar(select(LedgerEntry).where(
        LedgerEntry.id == ledger_id,
        LedgerEntry.user_id == user.id,
        LedgerEntry.direction == "transfer",
    ))
    if entry is None:
        raise HTTPException(404, "Transfer allocation not found")
    if entry.status != TransferStatus.PENDING:
        raise HTTPException(409, "Only pending transfers can be retried")
    cycle = db.scalar(select(PayCycle).where(PayCycle.id == entry.cycle_id))
    if cycle is not None and cycle.execution_type == "simulation":
        raise HTTPException(409, "Simulated allocations cannot be submitted for provider payout")
    if not user.is_kyc_verified:
        raise HTTPException(403, "KYC verification is required for beneficiary transfers")
    background_tasks.add_task(submit_pending_transfer, entry.id)
    return {"queued": True, "ledger_entry_id": entry.id}
