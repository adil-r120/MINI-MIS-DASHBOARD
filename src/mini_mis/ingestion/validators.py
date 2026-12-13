"""Schema, header, idempotency, and post-ingestion financial integrity validators."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from mini_mis.database.models import BankTransaction, OpeningBalance, RawRecord, SapInvoice


@dataclass
class LoadStats:
    """Tracks inserted, unchanged, and conflicting records for a single CSV load."""

    source: str
    total_rows: int = 0
    inserted: int = 0
    unchanged: int = 0
    conflicts: list[str] = field(default_factory=list)


class IngestionValidationError(ValueError):
    """Raised when required files, headers, or structural invariants fail."""


def validate_headers(
    fieldnames: Sequence[str] | None,
    required_columns: tuple[str, ...],
    *,
    source_file: str,
) -> None:
    """Verify that all required CSV headers are present."""
    if not fieldnames:
        raise IngestionValidationError(f"Empty or missing header row in {source_file}")
    missing = [col for col in required_columns if col not in fieldnames]
    if missing:
        raise IngestionValidationError(
            f"Missing required columns in {source_file}: {missing}"
        )


def register_raw_record(
    session: Session,
    *,
    source: str,
    source_id: str,
    source_file: str,
    row_number: int,
    raw_payload: str,
    record_hash: str,
) -> tuple[RawRecord, bool, bool]:
    """Insert a raw record if unseen; detect exact duplicates vs. conflicting payloads.

    Returns (raw_record, is_exact_duplicate, is_conflict).
    """
    existing_rows = session.scalars(
        select(RawRecord).where(
            RawRecord.source == source,
            RawRecord.source_id == source_id,
        )
    ).all()

    for existing in existing_rows:
        if existing.record_hash == record_hash:
            return existing, True, False

    raw_rec = RawRecord(
        source=source,
        source_id=source_id,
        source_file=source_file,
        row_number=row_number,
        raw_payload=raw_payload,
        record_hash=record_hash,
    )
    session.add(raw_rec)
    session.flush()
    return raw_rec, False, bool(existing_rows)


def validate_sap_arithmetic(session: Session) -> list[dict[str, object]]:
    """Verify Net Amount + GST Amount == Gross Amount (in paise) for every SAP invoice."""
    discrepancies: list[dict[str, object]] = []
    invoices = session.scalars(select(SapInvoice)).all()
    for inv in invoices:
        expected = inv.net_amount_paise + inv.gst_amount_paise
        if expected != inv.gross_amount_paise:
            discrepancies.append(
                {
                    "document_no": inv.document_no,
                    "net_paise": inv.net_amount_paise,
                    "gst_paise": inv.gst_amount_paise,
                    "gross_paise": inv.gross_amount_paise,
                    "diff_paise": inv.gross_amount_paise - expected,
                }
            )
    return discrepancies


def validate_bank_running_balance(session: Session) -> list[dict[str, object]]:
    """Verify running balance across all bank transactions from the opening balance."""
    opening = session.scalars(select(OpeningBalance).order_by(OpeningBalance.as_of_date)).first()
    if opening is None:
        raise IngestionValidationError("Cannot validate bank balance: no opening balance loaded")

    running_paise = opening.bank_opening_balance_paise
    discrepancies: list[dict[str, object]] = []
    txns = session.scalars(
        select(BankTransaction).order_by(BankTransaction.source_row_order)
    ).all()
    for txn in txns:
        credit = txn.credit_paise or 0
        debit = txn.debit_paise or 0
        running_paise = running_paise + credit - debit
        if running_paise != txn.balance_paise:
            discrepancies.append(
                {
                    "txn_id": txn.txn_id,
                    "row_order": txn.source_row_order,
                    "expected_paise": running_paise,
                    "actual_paise": txn.balance_paise,
                }
            )
    return discrepancies
