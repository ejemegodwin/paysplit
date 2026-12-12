from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import LedgerAccount, LedgerEntry, LedgerPosting


def _account(db: Session, owner_user_id: int | None, account_type: str, wallet_id: int | None = None) -> LedgerAccount:
    account = db.scalar(select(LedgerAccount).where(
        LedgerAccount.owner_user_id == owner_user_id,
        LedgerAccount.account_type == account_type,
        LedgerAccount.wallet_id == wallet_id if wallet_id is not None else LedgerAccount.wallet_id.is_(None),
    ))
    if account is None:
        account = LedgerAccount(owner_user_id=owner_user_id, account_type=account_type, wallet_id=wallet_id, currency="NGN")
        db.add(account)
        db.flush()
    return account


def post_journal(
    db: Session,
    entry: LedgerEntry,
    event_key: str,
    debit_owner: int | None,
    debit_type: str,
    credit_owner: int | None,
    credit_type: str,
    amount_kobo: int,
    *,
    debit_wallet_id: int | None = None,
    credit_wallet_id: int | None = None,
) -> None:
    """Post one balanced double-entry event, idempotently, in integer kobo."""
    if amount_kobo <= 0:
        return
    if db.scalar(select(LedgerPosting.id).where(LedgerPosting.event_key == event_key)):
        return
    debit = _account(db, debit_owner, debit_type, debit_wallet_id)
    credit = _account(db, credit_owner, credit_type, credit_wallet_id)
    db.add_all([
        LedgerPosting(
            ledger_entry_id=entry.id, event_key=event_key, account_id=debit.id,
            side="debit", amount_kobo=amount_kobo,
        ),
        LedgerPosting(
            ledger_entry_id=entry.id, event_key=event_key, account_id=credit.id,
            side="credit", amount_kobo=amount_kobo,
        ),
    ])
    db.flush()


def user_balance(db: Session, user_id: int, account_type: str) -> int:
    """Liability balances are credits less debits; never read the wallet cache."""
    from sqlalchemy import case, func

    value = db.scalar(
        select(func.coalesce(func.sum(case(
            (LedgerPosting.side == "credit", LedgerPosting.amount_kobo),
            else_=-LedgerPosting.amount_kobo,
        )), 0))
        .join(LedgerAccount, LedgerAccount.id == LedgerPosting.account_id)
        .where(
            LedgerAccount.owner_user_id == user_id,
            LedgerAccount.account_type.in_(("savings", "wallet")) if account_type == "savings" else LedgerAccount.account_type == account_type,
        )
    )
    return int(value or 0)


def savings_wallet_balance(db: Session, wallet_id: int) -> int:
    from sqlalchemy import case, func
    value = db.scalar(
        select(func.coalesce(func.sum(case(
            (LedgerPosting.side == "credit", LedgerPosting.amount_kobo),
            else_=-LedgerPosting.amount_kobo,
        )), 0))
        .join(LedgerAccount, LedgerAccount.id == LedgerPosting.account_id)
        .where(LedgerAccount.wallet_id == wallet_id)
    )
    return int(value or 0)
