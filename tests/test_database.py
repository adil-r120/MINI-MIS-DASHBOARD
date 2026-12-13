"""Database integrity tests: PKs, FKs, check constraints, and raw preservation."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from mini_mis.database.connection import get_session_factory, init_db
from mini_mis.database.models import (
    Party,
    RawRecord,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)


def test_sqlite_foreign_keys_enabled(tmp_path: Path) -> None:
    engine = init_db(tmp_path / "fk_test.db")
    try:
        with engine.connect() as conn:
            fk_status = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
            assert fk_status == 1
    finally:
        engine.dispose()


def test_sap_invoice_requires_valid_party_fk(tmp_path: Path) -> None:
    engine = init_db(tmp_path / "fk_enforce.db")
    session_factory = get_session_factory(engine)
    try:
        with session_factory() as session:
            raw = RawRecord(
                source="sap",
                source_id="9001",
                source_file="sap.csv",
                row_number=2,
                raw_payload="{}",
                record_hash="abc",
            )
            session.add(raw)
            session.flush()
            session.add(
                SapInvoice(
                    document_no="9001",
                    posting_date=date(2026, 7, 1),
                    document_type="Sales",
                    party_id="NON_EXISTENT",
                    reference="INV-1",
                    net_amount_paise=10000,
                    gst_amount_paise=1800,
                    gross_amount_paise=11800,
                    due_date=date(2026, 7, 31),
                    raw_record_id=raw.id,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
    finally:
        engine.dispose()


def test_primary_key_and_check_constraints(tmp_path: Path) -> None:
    engine = init_db(tmp_path / "constraints.db")
    session_factory = get_session_factory(engine)
    try:
        with session_factory() as session:
            session.add(Party(party_id="C1", party_name="Cust 1", party_type="customer"))
            raw = RawRecord(
                source="tally",
                source_id="V1",
                source_file="tally.csv",
                row_number=2,
                raw_payload="{}",
                record_hash="h1",
            )
            session.add(raw)
            session.flush()
            # Both debit and credit populated must fail check constraint
            session.add(
                TallyVoucher(
                    voucher_no="V1",
                    voucher_date=date(2026, 7, 1),
                    voucher_type="Receipt",
                    party_ledger="Cust 1",
                    narration="Test",
                    debit_paise=100,
                    credit_paise=100,
                    raw_record_id=raw.id,
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Invalid reconciliation direction (sap -> bank) must fail
            session.add(
                ReconciliationLink(
                    match_id="M1",
                    left_source="sap",
                    left_id="9001",
                    right_source="bank",
                    right_id="T1",
                    match_type="exact",
                    confidence=1.0,
                    reason="Disallowed direct link",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
    finally:
        engine.dispose()
