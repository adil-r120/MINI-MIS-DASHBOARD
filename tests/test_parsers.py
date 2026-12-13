"""Unit tests for explicit date and monetary parsers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from mini_mis.config import paise_to_rupees, rupees_to_paise
from mini_mis.ingestion.parsers import (
    BANK_DATE_FORMATS,
    SAP_DATE_FORMATS,
    TALLY_DATE_FORMATS,
    IngestionParseError,
    parse_amount_paise,
    parse_date_explicit,
)


def test_date_parsing_all_supported_formats() -> None:
    assert parse_date_explicit(
        "21.05.2026", SAP_DATE_FORMATS, source="sap", row_number=2, record_id="1", field_name="Posting Date"
    ) == date(2026, 5, 21)
    assert parse_date_explicit(
        "4-Jul-26", TALLY_DATE_FORMATS, source="tally", row_number=2, record_id="1", field_name="Date"
    ) == date(2026, 7, 4)
    assert parse_date_explicit(
        "2026-07-04", TALLY_DATE_FORMATS, source="tally", row_number=3, record_id="2", field_name="Date"
    ) == date(2026, 7, 4)
    assert parse_date_explicit(
        "04/07/2026", BANK_DATE_FORMATS, source="bank", row_number=2, record_id="1", field_name="Txn Date"
    ) == date(2026, 7, 4)


def test_date_parsing_month_year_boundaries() -> None:
    assert parse_date_explicit(
        "31.12.2026", SAP_DATE_FORMATS, source="sap", row_number=2, record_id="1", field_name="Posting Date"
    ) == date(2026, 12, 31)
    assert parse_date_explicit(
        "01/01/2027", BANK_DATE_FORMATS, source="bank", row_number=2, record_id="1", field_name="Txn Date"
    ) == date(2027, 1, 1)


def test_date_parsing_rejects_invalid_and_ambiguous_formats() -> None:
    with pytest.raises(IngestionParseError, match="invalid date"):
        parse_date_explicit(
            "2026-07-04", SAP_DATE_FORMATS, source="sap", row_number=2, record_id="1", field_name="Posting Date"
        )
    with pytest.raises(IngestionParseError, match="invalid date"):
        parse_date_explicit(
            "31/02/2026", BANK_DATE_FORMATS, source="bank", row_number=2, record_id="1", field_name="Txn Date"
        )
    with pytest.raises(IngestionParseError, match="blank date"):
        parse_date_explicit(
            "", SAP_DATE_FORMATS, source="sap", row_number=2, record_id="1", field_name="Posting Date"
        )


def test_monetary_parsing_indian_and_standard_formats() -> None:
    assert parse_amount_paise(
        "16,11,944.26", allow_blank=False, source="tally", row_number=2, record_id="1", field_name="Debit"
    ) == 161194426
    assert parse_amount_paise(
        "590.00", allow_blank=False, source="bank", row_number=2, record_id="1", field_name="Debit"
    ) == 59000
    assert parse_amount_paise(
        "0.00", allow_blank=False, source="sap", row_number=2, record_id="1", field_name="GST Amount"
    ) == 0
    assert parse_amount_paise(
        "", allow_blank=True, source="tally", row_number=2, record_id="1", field_name="Credit"
    ) is None


def test_monetary_parsing_rejects_invalid_and_extra_decimals() -> None:
    with pytest.raises(IngestionParseError, match="blank amount"):
        parse_amount_paise(
            "  ", allow_blank=False, source="sap", row_number=2, record_id="1", field_name="Net Amount"
        )
    with pytest.raises(IngestionParseError, match="malformed amount"):
        parse_amount_paise(
            "12,34.567", allow_blank=False, source="sap", row_number=2, record_id="1", field_name="Net Amount"
        )
    with pytest.raises(IngestionParseError, match="malformed amount"):
        parse_amount_paise(
            "Rs 500", allow_blank=False, source="tally", row_number=2, record_id="1", field_name="Debit"
        )


def test_paise_rupee_roundtrip_precision() -> None:
    val = Decimal("1611944.26")
    paise = rupees_to_paise(val)
    assert paise == 161194426
    assert paise_to_rupees(paise) == val
