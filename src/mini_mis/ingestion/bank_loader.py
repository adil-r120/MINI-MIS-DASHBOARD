"""Idempotent CSV loader for bank_statement.csv."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy.orm import Session

from mini_mis.database.models import BankTransaction
from mini_mis.ingestion.parsers import (
    BANK_DATE_FORMATS,
    IngestionParseError,
    parse_amount_paise,
    parse_date_explicit,
    require_non_empty,
    serialize_raw_payload,
)
from mini_mis.ingestion.validators import LoadStats, register_raw_record, validate_headers

REQUIRED_BANK_COLUMNS: tuple[str, ...] = (
    "Txn Date",
    "Value Date",
    "Description",
    "Ref / Cheque No",
    "Debit",
    "Credit",
    "Balance",
    "Txn ID",
)


def load_bank_statement(session: Session, csv_path: Path) -> LoadStats:
    """Ingest bank statement lines idempotently, preserving original statement order."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Bank statement file not found: {csv_path}")

    stats = LoadStats(source="bank")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        validate_headers(reader.fieldnames, REQUIRED_BANK_COLUMNS, source_file=csv_path.name)

        for row_num, row in enumerate(reader, start=2):
            stats.total_rows += 1
            txn_id = require_non_empty(
                row.get("Txn ID"),
                source="bank",
                row_number=row_num,
                record_id=f"row-{row_num}",
                field_name="Txn ID",
            )
            txn_date = parse_date_explicit(
                row.get("Txn Date"),
                BANK_DATE_FORMATS,
                source="bank",
                row_number=row_num,
                record_id=txn_id,
                field_name="Txn Date",
            )
            value_date = parse_date_explicit(
                row.get("Value Date"),
                BANK_DATE_FORMATS,
                source="bank",
                row_number=row_num,
                record_id=txn_id,
                field_name="Value Date",
            )
            description = require_non_empty(
                row.get("Description"),
                source="bank",
                row_number=row_num,
                record_id=txn_id,
                field_name="Description",
            )
            ref_cheque_no = (row.get("Ref / Cheque No") or "").strip() or None

            debit_paise = parse_amount_paise(
                row.get("Debit"),
                allow_blank=True,
                source="bank",
                row_number=row_num,
                record_id=txn_id,
                field_name="Debit",
            )
            credit_paise = parse_amount_paise(
                row.get("Credit"),
                allow_blank=True,
                source="bank",
                row_number=row_num,
                record_id=txn_id,
                field_name="Credit",
            )
            if (debit_paise is None) == (credit_paise is None):
                raise IngestionParseError(
                    f"[bank] Row {row_num} ({txn_id}): exactly one of Debit or Credit must be populated"
                )

            balance_paise = parse_amount_paise(
                row.get("Balance"),
                allow_blank=False,
                source="bank",
                row_number=row_num,
                record_id=txn_id,
                field_name="Balance",
            )

            payload, rec_hash = serialize_raw_payload(row)
            raw_rec, is_dup, is_conflict = register_raw_record(
                session,
                source="bank",
                source_id=txn_id,
                source_file=csv_path.name,
                row_number=row_num,
                raw_payload=payload,
                record_hash=rec_hash,
            )

            if is_conflict:
                stats.conflicts.append(
                    f"Bank Txn ID '{txn_id}' re-imported with modified payload; "
                    "existing normalized transaction preserved."
                )
                continue
            if is_dup:
                stats.unchanged += 1
                continue

            session.add(
                BankTransaction(
                    txn_id=txn_id,
                    source_row_order=row_num - 1,
                    txn_date=txn_date,
                    value_date=value_date,
                    description=description,
                    ref_cheque_no=ref_cheque_no,
                    debit_paise=debit_paise,
                    credit_paise=credit_paise,
                    balance_paise=balance_paise,  # type: ignore[arg-type]
                    resolved_party_id=None,
                    raw_record_id=raw_rec.id,
                )
            )
            stats.inserted += 1

    return stats
