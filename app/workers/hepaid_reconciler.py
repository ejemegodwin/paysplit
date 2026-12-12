"""Poll HePaid Test for authoritative account credits and transfer outcomes.

Run as a separate process: python -m app.workers.hepaid_reconciler
"""
import argparse
import logging
import time

from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.integrations.hepaid import HePaidClient, HePaidError
from app.models import CollectionAccount, LedgerEntry, TransferStatus
from app.services.hepaid_events import apply_hepaid_event
from app.services.hepaid_transfers import submit_pending_transfer

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("paysplit.hepaid_reconciler")
PAGE_SIZE = 100
MAX_PAGES_PER_ACCOUNT = 100


def reconcile_once() -> dict[str, int]:
    client = HePaidClient()
    counts = {"accounts": 0, "credits_seen": 0, "credits_processed": 0, "transfers_checked": 0, "transfers_updated": 0}
    with SessionLocal() as db:
        accounts = db.scalars(select(CollectionAccount).order_by(CollectionAccount.id)).all()
        counts["accounts"] = len(accounts)
        for account in accounts:
            for page in range(1, MAX_PAGES_PER_ACCOUNT + 1):
                try:
                    result = client.list_virtual_account_transactions(account.provider_reference, page, PAGE_SIZE)
                except HePaidError:
                    logger.exception("HePaid credit poll failed for collection account id=%s", account.id)
                    break
                items = result.get("items")
                if not isinstance(items, list):
                    logger.error("HePaid returned an invalid credit list for collection account id=%s", account.id)
                    break
                for transaction in items:
                    if not isinstance(transaction, dict) or transaction.get("status") != "Succeeded":
                        continue
                    counts["credits_seen"] += 1
                    provider_tx_id = transaction.get("id")
                    if not isinstance(provider_tx_id, str) or not provider_tx_id:
                        continue
                    event = {
                        "id": f"poll-credit-{provider_tx_id}",
                        "type": "virtual_account.credited",
                        "mode": transaction.get("mode", "Test"),
                        "data": {
                            "transaction": transaction,
                            "virtualAccount": {"id": account.provider_account_id},
                        },
                    }
                    try:
                        processed, transfer_ids = apply_hepaid_event(event, db)
                        counts["credits_processed"] += int(processed)
                    except Exception:
                        db.rollback()
                        logger.exception("Could not process HePaid credit id=%s", provider_tx_id)
                        continue
                    for entry_id in transfer_ids:
                        submit_pending_transfer(entry_id)
                if len(items) < PAGE_SIZE:
                    break

        pending = db.scalars(select(LedgerEntry).where(
            LedgerEntry.direction == "transfer",
            LedgerEntry.status == TransferStatus.PENDING,
            LedgerEntry.provider_reference.is_not(None),
        )).all()
        references = [row.provider_reference for row in pending]
        for reference in references:
            counts["transfers_checked"] += 1
            try:
                transfer = client.get_transfer(reference)
            except HePaidError as exc:
                if exc.code != "not_found":
                    logger.info("HePaid transfer still unavailable reference=%s", reference)
                continue
            status_to_event = {
                "Succeeded": "transfer.succeeded",
                "Failed": "transfer.failed",
                "Reversed": "transfer.reversed",
            }.get(transfer.get("status"))
            if status_to_event:
                event = {
                    "id": f"poll-transfer-{transfer.get('id')}-{transfer.get('status')}",
                    "type": status_to_event,
                    "mode": transfer.get("mode", "Test"),
                    "data": transfer,
                }
                try:
                    apply_hepaid_event(event, db)
                    counts["transfers_updated"] += 1
                except Exception:
                    db.rollback()
                    logger.exception("Could not reconcile HePaid transfer reference=%s", reference)
    logger.info("HePaid reconciliation pass complete: %s", counts)
    return counts


def main() -> None:
    if not settings.HEPAID_SECRET_KEY:
        raise SystemExit("HEPAID_SECRET_KEY is required to run the reconciler")
    parser = argparse.ArgumentParser(description="Poll HePaid Test for credits and transfer statuses")
    parser.add_argument("--once", action="store_true", help="run one reconciliation pass and exit")
    parser.add_argument("--interval-seconds", type=int, default=60, help="poll interval (default: 60 seconds)")
    args = parser.parse_args()
    if args.interval_seconds < 5:
        raise SystemExit("--interval-seconds must be at least 5")
    logger.info("HePaid reconciler started; mode=%s", "single-pass" if args.once else "continuous")
    if args.once:
        reconcile_once()
        return
    while True:
        try:
            reconcile_once()
        except Exception:
            logger.exception("HePaid reconciliation cycle failed")
        time.sleep(args.interval_seconds)


if __name__ == "__main__":
    main()
