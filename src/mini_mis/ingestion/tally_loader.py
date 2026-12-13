"""Idempotent CSV loader for tally_vouchers.csv."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy.orm import Session

from mini_mis.database.models import TallyVoucher
from mini_mis.ingestion.parsers import (
    TALLY_DATE_FORMATS,
    IngestionParseError,
    parse_amount_paise,
    parse_date_explicit,
    require_non_empty,
    serialize_raw_payload,
)
from mini_mis.ingestion.validators import LoadStats, register_raw_record, validate_headers

REQUIRED_TALLY_COLUMNS: tuple[str, ...] = (
    "Date",
    "Voucher Type",
    "Voucher No",
    "Party Ledger",
    "Narration",
    "Debit",
    "Credit",
)


def load_tally_vouchers(session: Session, csv_path: Path) -> LoadStats:
    """Ingest Tally vouchers idempotently without deleting potential business duplicates."""
    if not csv_path.exists():
        raise FileNotFoundError(f"Tally vouchers file not found: {csv_path}")

    stats = LoadStats(source="tally")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        validate_headers(reader.fieldnames, REQUIRED_TALLY_COLUMNS, source_file=csv_path.name)

        for row_num, row in enumerate(reader, start=2):
            stats.total_rows += 1
            voucher_no = require_non_empty(
                row.get("Voucher No"),
                source="tally",
                row_number=row_num,
                record_id=f"row-{row_num}",
                field_name="Voucher No",
            )
            voucher_type = require_non_empty(
                row.get("Voucher Type"),
                source="tally",
                row_number=row_num,
                record_id=voucher_no,
                field_name="Voucher Type",
            )
            if voucher_type not in ("Receipt", "Payment", "Journal"):
                raise IngestionParseError(
                    f"[tally] Row {row_num} ({voucher_no}): invalid Voucher Type '{voucher_type}'"
                )

            voucher_date = parse_date_explicit(
                row.get("Date"),
                TALLY_DATE_FORMATS,
                source="tally",
                row_number=row_num,
                record_id=voucher_no,
                field_name="Date",
            )
            party_ledger = require_non_empty(
                row.get("Party Ledger"),
                source="tally",
                row_number=row_num,
                record_id=voucher_no,
                field_name="Party Ledger",
            )
            narration = (row.get("Narration") or "").strip()

            debit_paise = parse_amount_paise(
                row.get("Debit"),
                allow_blank=True,
                source="tally",
                row_number=row_num,
                record_id=voucher_no,
                field_name="Debit",
            )
            credit_paise = parse_amount_paise(
                row.get("Credit"),
                allow_blank=True,
                source="tally",
                row_number=row_num,
                record_id=voucher_no,
                field_name="Credit",
            )
            if (debit_paise is None) == (credit_paise is None):
                raise IngestionParseError(
                    f"[tally] Row {row_num} ({voucher_no}): exactly one of Debit or Credit must be populated"
                )

            payload, rec_hash = serialize_raw_payload(row)
            raw_rec, is_dup, is_conflict = register_raw_record(
                session,
                source="tally",
                source_id=voucher_no,
                source_file=csv_path.name,
                row_number=row_num,
                raw_payload=payload,
                record_hash=rec_hash,
            )

            if is_conflict:
                stats.conflicts.append(
                    f"Tally Voucher No '{voucher_no}' re-imported with modified payload; "
                    "existing normalized voucher preserved."
                )
                continue
            if is_dup:
                stats.unchanged += 1
                continue

            session.add(
                TallyVoucher(
                    voucher_no=voucher_no,
                    voucher_date=voucher_date,
                    voucher_type=voucher_type,
                    party_ledger=party_ledger,
                    narration=narration,
                    debit_paise=debit_paise,
                    credit_paise=credit_paise,
                    resolved_party_id=None,
                    raw_record_id=raw_rec.id,
                )
            )
            stats.inserted += 1

    return stats
