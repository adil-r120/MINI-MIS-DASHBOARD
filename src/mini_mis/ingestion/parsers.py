"""Explicit date and monetary parsers for SAP, Tally, and Bank CSV formats."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from mini_mis.config import rupees_to_paise

SAP_DATE_FORMATS: tuple[str, ...] = ("%d.%m.%Y",)
TALLY_DATE_FORMATS: tuple[str, ...] = ("%d-%b-%y", "%Y-%m-%d")
BANK_DATE_FORMATS: tuple[str, ...] = ("%d/%m/%Y",)

_VALID_NUMBER_RE = re.compile(r"^\d[\d,]*(\.\d{1,2})?$")


class IngestionParseError(ValueError):
    """Raised when a source row contains an invalid date, amount, or missing required field."""


def parse_date_explicit(
    raw_value: str | None,
    allowed_formats: tuple[str, ...],
    *,
    source: str,
    row_number: int,
    record_id: str,
    field_name: str,
) -> date:
    """Parse a date string using only the explicitly allowed formats."""
    text = (raw_value or "").strip()
    if not text:
        raise IngestionParseError(
            f"[{source}] Row {row_number} ({record_id}): blank date in '{field_name}'"
        )

    for fmt in allowed_formats:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue

    raise IngestionParseError(
        f"[{source}] Row {row_number} ({record_id}): invalid date '{text}' in '{field_name}' "
        f"(expected one of {allowed_formats})"
    )


def parse_amount_paise(
    raw_value: str | None,
    *,
    allow_blank: bool,
    source: str,
    row_number: int,
    record_id: str,
    field_name: str,
) -> int | None:
    """Parse a standard or Indian-grouped rupee string into exact integer paise."""
    text = (raw_value or "").strip()
    if not text:
        if allow_blank:
            return None
        raise IngestionParseError(
            f"[{source}] Row {row_number} ({record_id}): blank amount in '{field_name}'"
        )

    if not _VALID_NUMBER_RE.match(text):
        raise IngestionParseError(
            f"[{source}] Row {row_number} ({record_id}): malformed amount '{text}' in '{field_name}'"
        )

    cleaned = text.replace(",", "")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise IngestionParseError(
            f"[{source}] Row {row_number} ({record_id}): invalid decimal '{text}' in '{field_name}'"
        ) from exc

    try:
        return rupees_to_paise(dec)
    except ValueError as exc:
        raise IngestionParseError(
            f"[{source}] Row {row_number} ({record_id}): {exc} in '{field_name}'"
        ) from exc


def require_non_empty(
    raw_value: str | None,
    *,
    source: str,
    row_number: int,
    record_id: str,
    field_name: str,
) -> str:
    """Ensure a mandatory text field is present and non-empty."""
    text = (raw_value or "").strip()
    if not text:
        raise IngestionParseError(
            f"[{source}] Row {row_number} ({record_id}): missing required field '{field_name}'"
        )
    return text


def serialize_raw_payload(row: dict[str, str | None]) -> tuple[str, str]:
    """Return canonical JSON payload string and its SHA-256 hex digest."""
    normalized = {k: (v if v is not None else "") for k, v in row.items()}
    payload = json.dumps(normalized, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return payload, digest
