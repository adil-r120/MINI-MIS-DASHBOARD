"""Idempotent CSV loader for sap_invoices.csv and SAP party master."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy.orm import Session

from mini_mis.database.models import Party, SapInvoice
from mini_mis.ingestion.parsers import (
    SAP_DATE_FORMATS,
    IngestionParseError,
    parse_amount_paise,
    parse_date_explicit,
    require_non_empty,
    serialize_raw_payload,
)
from mini_mis.ingestion.validators import (
    IngestionValidationError,
    LoadStats,
    register_raw_record,
    validate_headers,
)

REQUIRED_SAP_COLUMNS: tuple[str, ...] = (
    "Posting Date",
    "Document No",
    "Document Type",
    "Customer/Vendor ID",
    "Customer/Vendor Name",
    "Reference",
    "Net Amount",
    "GST Amount",
    "Gross Amount",
    "Due Date",
)


def load_sap_invoices(session: Session, csv_path: Path) -> LoadStats:
    """Ingest SAP invoices and populate the Party master table idempotently."""
    if not csv_path.exists():
        raise FileNotFoundError(f"SAP invoices file not found: {csv_path}")

    stats = LoadStats(source="sap")
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        validate_headers(reader.fieldnames, REQUIRED_SAP_COLUMNS, source_file=csv_path.name)

        for row_num, row in enumerate(reader, start=2):
            stats.total_rows += 1
            doc_no = require_non_empty(
                row.get("Document No"),
                source="sap",
                row_number=row_num,
                record_id=f"row-{row_num}",
                field_name="Document No",
            )
            doc_type = require_non_empty(
                row.get("Document Type"),
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Document Type",
            )
            if doc_type not in ("Sales", "Purchase"):
                raise IngestionParseError(
                    f"[sap] Row {row_num} ({doc_no}): invalid Document Type '{doc_type}'"
                )

            party_id = require_non_empty(
                row.get("Customer/Vendor ID"),
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Customer/Vendor ID",
            )
            party_name = require_non_empty(
                row.get("Customer/Vendor Name"),
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Customer/Vendor Name",
            )
            party_type = "customer" if doc_type == "Sales" else "vendor"

            reference = require_non_empty(
                row.get("Reference"),
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Reference",
            )
            posting_date = parse_date_explicit(
                row.get("Posting Date"),
                SAP_DATE_FORMATS,
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Posting Date",
            )
            due_date = parse_date_explicit(
                row.get("Due Date"),
                SAP_DATE_FORMATS,
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Due Date",
            )
            net_paise = parse_amount_paise(
                row.get("Net Amount"),
                allow_blank=False,
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Net Amount",
            )
            gst_paise = parse_amount_paise(
                row.get("GST Amount"),
                allow_blank=False,
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="GST Amount",
            )
            gross_paise = parse_amount_paise(
                row.get("Gross Amount"),
                allow_blank=False,
                source="sap",
                row_number=row_num,
                record_id=doc_no,
                field_name="Gross Amount",
            )

            payload, rec_hash = serialize_raw_payload(row)
            raw_rec, is_dup, is_conflict = register_raw_record(
                session,
                source="sap",
                source_id=doc_no,
                source_file=csv_path.name,
                row_number=row_num,
                raw_payload=payload,
                record_hash=rec_hash,
            )

            if is_conflict:
                stats.conflicts.append(
                    f"SAP Document No '{doc_no}' re-imported with modified payload; "
                    "existing normalized invoice preserved."
                )
                continue
            if is_dup:
                stats.unchanged += 1
                continue

            existing_party = session.get(Party, party_id)
            if existing_party is None:
                session.add(
                    Party(party_id=party_id, party_name=party_name, party_type=party_type)
                )
            elif existing_party.party_name != party_name or existing_party.party_type != party_type:
                raise IngestionValidationError(
                    f"[sap] Party '{party_id}' inconsistent across rows: "
                    f"({existing_party.party_name}, {existing_party.party_type}) vs "
                    f"({party_name}, {party_type})"
                )

            session.add(
                SapInvoice(
                    document_no=doc_no,
                    posting_date=posting_date,
                    document_type=doc_type,
                    party_id=party_id,
                    reference=reference,
                    net_amount_paise=net_paise,  # type: ignore[arg-type]
                    gst_amount_paise=gst_paise,  # type: ignore[arg-type]
                    gross_amount_paise=gross_paise,  # type: ignore[arg-type]
                    due_date=due_date,
                    raw_record_id=raw_rec.id,
                )
            )
            stats.inserted += 1

    return stats
