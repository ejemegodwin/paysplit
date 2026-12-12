from datetime import datetime
from enum import Enum

from sqlalchemy import CheckConstraint, DateTime, Enum as SQLEnum, ForeignKey, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class RuleKind(str, Enum):
    FIXED = "fixed"
    PERCENTAGE = "percentage"


class TransferStatus(str, Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"
    REVERSED = "reversed"
    SKIPPED = "skipped"


class Beneficiary(Base):
    __tablename__ = "beneficiaries"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(24), nullable=False, default="Other", server_default="Other")
    bank_code: Mapped[str] = mapped_column(String(20), nullable=False)
    bank_name: Mapped[str | None] = mapped_column(String(120))
    account_number: Mapped[str] = mapped_column(String(20), nullable=False)
    narration: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class CollectionAccount(Base):
    __tablename__ = "collection_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    provider_reference: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    provider_account_id: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    account_number: Mapped[str] = mapped_column(String(30), nullable=False)
    bank_code: Mapped[str] = mapped_column(String(20), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(120), nullable=False)
    account_name: Mapped[str] = mapped_column(String(120), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class WebhookReceipt(Base):
    __tablename__ = "webhook_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    provider_event_id: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class SplitRule(Base):
    __tablename__ = "split_rules"
    __table_args__ = (
        Index(
            "uq_split_rule_wallet_destination", "wallet_id", unique=True,
            sqlite_where=text("wallet_id IS NOT NULL AND is_savings = 1 AND is_active = 1"),
            postgresql_where=text("wallet_id IS NOT NULL AND is_savings IS TRUE AND is_active IS TRUE"),
        ),
        Index(
            "uq_split_rule_beneficiary_destination", "beneficiary_id", unique=True,
            sqlite_where=text("beneficiary_id IS NOT NULL AND is_savings = 0 AND is_active = 1"),
            postgresql_where=text("beneficiary_id IS NOT NULL AND is_savings IS FALSE AND is_active IS TRUE"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    beneficiary_id: Mapped[int | None] = mapped_column(ForeignKey("beneficiaries.id", ondelete="SET NULL"))
    wallet_id: Mapped[int | None] = mapped_column(ForeignKey("savings_wallets.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[RuleKind] = mapped_column(SQLEnum(RuleKind, name="rule_kind"), nullable=False)
    amount: Mapped[int] = mapped_column(Integer, nullable=False)  # kobo or basis points
    priority: Mapped[int] = mapped_column(Integer, default=10, server_default="10", nullable=False)
    is_savings: Mapped[bool] = mapped_column(default=False, nullable=False)
    is_active: Mapped[bool] = mapped_column(default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class PayCycle(Base):
    __tablename__ = "pay_cycles"
    __table_args__ = (UniqueConstraint("user_id", "cycle_key", name="uq_cycle_user_key"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    cycle_key: Mapped[str] = mapped_column(String(80), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(Integer, nullable=False)
    execution_type: Mapped[str] = mapped_column(String(20), default="automatic", server_default="automatic", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="completed", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    cycle_id: Mapped[int] = mapped_column(ForeignKey("pay_cycles.id", ondelete="CASCADE"), index=True)
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("split_rules.id", ondelete="SET NULL"))
    amount_kobo: Mapped[int] = mapped_column(Integer, nullable=False)
    available_amount_kobo: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str | None] = mapped_column(String(120))
    direction: Mapped[str] = mapped_column(String(20), nullable=False)
    source_name: Mapped[str | None] = mapped_column(String(120))
    source_detail: Mapped[str | None] = mapped_column(String(160))
    destination_name: Mapped[str | None] = mapped_column(String(120))
    destination_detail: Mapped[str | None] = mapped_column(String(160))
    status: Mapped[TransferStatus] = mapped_column(SQLEnum(TransferStatus, name="transfer_status"), default=TransferStatus.PENDING, nullable=False)
    provider_reference: Mapped[str | None] = mapped_column(String(120), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class LedgerAccount(Base):
    __tablename__ = "ledger_accounts"
    __table_args__ = (UniqueConstraint("owner_user_id", "account_type", "wallet_id", name="uq_ledger_account_owner_type_wallet"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    wallet_id: Mapped[int | None] = mapped_column(ForeignKey("savings_wallets.id", ondelete="CASCADE"), index=True)
    account_type: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)


class LedgerPosting(Base):
    __tablename__ = "ledger_postings"
    __table_args__ = (
        UniqueConstraint("event_key", "side", name="uq_ledger_posting_event_side"),
        CheckConstraint("side IN ('debit', 'credit')", name="ck_ledger_posting_side"),
        CheckConstraint("amount_kobo > 0", name="ck_ledger_posting_amount_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ledger_entry_id: Mapped[int] = mapped_column(ForeignKey("ledger_entries.id", ondelete="CASCADE"), index=True, nullable=False)
    event_key: Mapped[str] = mapped_column(String(160), nullable=False)
    account_id: Mapped[int] = mapped_column(ForeignKey("ledger_accounts.id"), index=True, nullable=False)
    side: Mapped[str] = mapped_column(String(6), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
