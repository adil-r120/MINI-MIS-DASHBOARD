"""SQLAlchemy 2.x ORM models for the Zenalyst Mini MIS Dashboard."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from mini_mis.config import paise_to_rupees


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


class RawRecord(Base):
    """Immutable raw CSV row storage for auditability and idempotent re-imports."""

    __tablename__ = "raw_records"
    __table_args__ = (
        CheckConstraint("source IN ('sap', 'tally', 'bank')", name="ck_raw_source"),
        UniqueConstraint("source", "source_id", "record_hash", name="uq_raw_source_id_hash"),
        Index("ix_raw_source_id", "source", "source_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    source_file: Mapped[str] = mapped_column(String(255), nullable=False)
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_payload: Mapped[str] = mapped_column(Text, nullable=False)
    record_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class OpeningBalance(Base):
    """Opening bank & Tally balance loaded from opening_balances.json."""

    __tablename__ = "opening_balances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    as_of_date: Mapped[date] = mapped_column(Date, unique=True, nullable=False)
    tally_opening_balance_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    bank_opening_balance_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_file: Mapped[str] = mapped_column(String(255), nullable=False)

    @property
    def bank_opening_balance(self) -> Decimal:
        """Return bank opening balance in Decimal rupees."""
        return paise_to_rupees(self.bank_opening_balance_paise)

    @property
    def tally_opening_balance(self) -> Decimal:
        """Return Tally opening balance in Decimal rupees."""
        return paise_to_rupees(self.tally_opening_balance_paise)


class Party(Base):
    """Master list of SAP customers and vendors."""

    __tablename__ = "parties"
    __table_args__ = (
        CheckConstraint("party_type IN ('customer', 'vendor')", name="ck_party_type"),
    )

    party_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    party_name: Mapped[str] = mapped_column(String(255), nullable=False)
    party_type: Mapped[str] = mapped_column(String(16), nullable=False)

    sap_invoices: Mapped[list[SapInvoice]] = relationship(back_populates="party")


class SapInvoice(Base):
    """Normalized SAP sales and purchase invoices."""

    __tablename__ = "sap_invoices"
    __table_args__ = (
        CheckConstraint("document_type IN ('Sales', 'Purchase')", name="ck_sap_doc_type"),
        Index("ix_sap_posting_date", "posting_date"),
        Index("ix_sap_party_id", "party_id"),
        Index("ix_sap_reference", "reference"),
        Index("ix_sap_document_type", "document_type"),
    )

    document_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    posting_date: Mapped[date] = mapped_column(Date, nullable=False)
    document_type: Mapped[str] = mapped_column(String(16), nullable=False)
    party_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("parties.party_id"), nullable=False
    )
    reference: Mapped[str] = mapped_column(String(64), nullable=False)
    net_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gst_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    gross_amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    raw_record_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("raw_records.id"), nullable=False, index=True
    )

    party: Mapped[Party] = relationship(back_populates="sap_invoices")

    @property
    def net_amount(self) -> Decimal:
        """Return net amount in Decimal rupees."""
        return paise_to_rupees(self.net_amount_paise)

    @property
    def gst_amount(self) -> Decimal:
        """Return GST amount in Decimal rupees."""
        return paise_to_rupees(self.gst_amount_paise)

    @property
    def gross_amount(self) -> Decimal:
        """Return gross amount in Decimal rupees."""
        return paise_to_rupees(self.gross_amount_paise)


class TallyVoucher(Base):
    """Normalized Tally current account vouchers (Receipt, Payment, Journal)."""

    __tablename__ = "tally_vouchers"
    __table_args__ = (
        CheckConstraint(
            "voucher_type IN ('Receipt', 'Payment', 'Journal')",
            name="ck_tally_voucher_type",
        ),
        CheckConstraint(
            "(debit_paise IS NOT NULL AND credit_paise IS NULL) "
            "OR (debit_paise IS NULL AND credit_paise IS NOT NULL)",
            name="ck_tally_single_side_amount",
        ),
        Index("ix_tally_voucher_date", "voucher_date"),
        Index("ix_tally_voucher_type", "voucher_type"),
        Index("ix_tally_resolved_party_id", "resolved_party_id"),
    )

    voucher_no: Mapped[str] = mapped_column(String(32), primary_key=True)
    voucher_date: Mapped[date] = mapped_column(Date, nullable=False)
    voucher_type: Mapped[str] = mapped_column(String(16), nullable=False)
    party_ledger: Mapped[str] = mapped_column(String(255), nullable=False)
    narration: Mapped[str] = mapped_column(Text, nullable=False)
    debit_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    credit_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    resolved_party_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("parties.party_id"), nullable=True
    )
    raw_record_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("raw_records.id"), nullable=False, index=True
    )

    @property
    def amount_paise(self) -> int:
        """Return positive voucher amount in paise regardless of Debit/Credit side."""
        return self.debit_paise if self.debit_paise is not None else (self.credit_paise or 0)

    @property
    def amount(self) -> Decimal:
        """Return positive voucher amount in Decimal rupees."""
        return paise_to_rupees(self.amount_paise)


class BankTransaction(Base):
    """Normalized bank statement lines preserving original statement order."""

    __tablename__ = "bank_transactions"
    __table_args__ = (
        CheckConstraint(
            "(debit_paise IS NOT NULL AND credit_paise IS NULL) "
            "OR (debit_paise IS NULL AND credit_paise IS NOT NULL)",
            name="ck_bank_single_side_amount",
        ),
        Index("ix_bank_txn_date", "txn_date"),
        Index("ix_bank_value_date", "value_date"),
        Index("ix_bank_ref_cheque_no", "ref_cheque_no"),
        Index("ix_bank_row_order", "source_row_order"),
    )

    txn_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source_row_order: Mapped[int] = mapped_column(Integer, nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False)
    value_date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    ref_cheque_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    debit_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    credit_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    balance_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    resolved_party_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("parties.party_id"), nullable=True
    )
    raw_record_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("raw_records.id"), nullable=False, index=True
    )

    @property
    def amount_paise(self) -> int:
        """Return positive transaction amount in paise."""
        return self.debit_paise if self.debit_paise is not None else (self.credit_paise or 0)

    @property
    def amount(self) -> Decimal:
        """Return positive transaction amount in Decimal rupees."""
        return paise_to_rupees(self.amount_paise)

    @property
    def balance(self) -> Decimal:
        """Return running balance in Decimal rupees."""
        return paise_to_rupees(self.balance_paise)


class ReconciliationLink(Base):
    """Schema for SAP-to-Tally and Tally-to-Bank reconciliation links (populated in Phases 3-4)."""

    __tablename__ = "reconciliation_links"
    __table_args__ = (
        CheckConstraint(
            "(left_source = 'sap' AND right_source = 'tally') "
            "OR (left_source = 'tally' AND right_source = 'bank')",
            name="ck_recon_link_direction",
        ),
        CheckConstraint(
            "match_type IN ('exact', 'fuzzy', 'review')",
            name="ck_recon_match_type",
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_recon_confidence_range",
        ),
        UniqueConstraint("left_source", "left_id", "right_source", "right_id", name="uq_recon_pair"),
        Index("ix_recon_left", "left_source", "left_id"),
        Index("ix_recon_right", "right_source", "right_id"),
        Index("ix_recon_match_id", "match_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[str] = mapped_column(String(16), nullable=False)
    left_source: Mapped[str] = mapped_column(String(16), nullable=False)
    left_id: Mapped[str] = mapped_column(String(64), nullable=False)
    right_source: Mapped[str] = mapped_column(String(16), nullable=False)
    right_id: Mapped[str] = mapped_column(String(64), nullable=False)
    match_type: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)


class PaymentAllocation(Base):
    """Internal allocation table for partial and combined settlements (populated in Phase 3)."""

    __tablename__ = "payment_allocations"
    __table_args__ = (
        UniqueConstraint("sap_document_no", "tally_voucher_no", name="uq_alloc_sap_tally"),
        Index("ix_alloc_sap", "sap_document_no"),
        Index("ix_alloc_tally", "tally_voucher_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sap_document_no: Mapped[str] = mapped_column(
        String(32), ForeignKey("sap_invoices.document_no"), nullable=False
    )
    tally_voucher_no: Mapped[str] = mapped_column(
        String(32), ForeignKey("tally_vouchers.voucher_no"), nullable=False
    )
    allocated_cash_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    allocated_tds_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    settled_gross_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ExceptionRecord(Base):
    """Schema for flagged reconciliation exceptions (populated in Phase 5)."""

    __tablename__ = "exceptions"
    __table_args__ = (
        CheckConstraint("source IN ('sap', 'tally', 'bank')", name="ck_exc_source"),
        CheckConstraint(
            "exception_type IN ('unmatched', 'duplicate', 'amount_mismatch', 'needs_review')",
            name="ck_exc_type",
        ),
        UniqueConstraint("source", "record_id", name="uq_exc_one_per_record"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    record_id: Mapped[str] = mapped_column(String(64), nullable=False)
    exception_type: Mapped[str] = mapped_column(String(32), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)


class RuleSet(Base):
    """Compiled and validated natural-language rule set version (Phase 9 bonus)."""

    __tablename__ = "rule_sets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rules_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
    compiled_rules_json: Mapped[str] = mapped_column(Text, nullable=False)
    validation_status: Mapped[str] = mapped_column(String(32), nullable=False)
    compiler_model: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)


class StandardRecord(Base):
    """Standardized SAP/Tally/Bank records produced by the rule engine (Phase 9 bonus)."""

    __tablename__ = "standard_records"
    __table_args__ = (
        CheckConstraint("source IN ('sap', 'tally', 'bank')", name="ck_std_source"),
        CheckConstraint("direction IN ('in', 'out')", name="ck_std_direction"),
        UniqueConstraint("rule_set_id", "source", "source_id", name="uq_std_ruleset_record"),
        Index("ix_std_txn_date", "txn_date"),
        Index("ix_std_ruleset", "rule_set_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_set_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("rule_sets.id"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False)
    party_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    amount_paise: Mapped[int] = mapped_column(BigInteger, nullable=False)
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    reference: Mapped[str] = mapped_column(Text, nullable=False, default="")
    flags: Mapped[str] = mapped_column(Text, nullable=False, default="")

    @property
    def amount(self) -> Decimal:
        """Return positive standardized amount in Decimal rupees."""
        return paise_to_rupees(self.amount_paise)


class RuleProvenance(Base):
    """Field-level provenance recording which rule produced each standardized value."""

    __tablename__ = "rule_provenance"
    __table_args__ = (
        Index("ix_prov_lookup", "rule_set_id", "source", "source_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_set_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("rule_sets.id"), nullable=False
    )
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_field: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
