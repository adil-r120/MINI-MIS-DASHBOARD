"""Automated tests for Phase 5 exception classification and CSV exports."""

from __future__ import annotations

import csv
import hashlib
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import func, select

from mini_mis.database.connection import create_db_engine, get_session_factory, init_db
from mini_mis.database.models import (
    BankTransaction,
    ExceptionRecord,
    Party,
    RawRecord,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.exceptions.classifier import ExceptionCandidate, resolve_exception_precedence
from mini_mis.exceptions.pipeline import run_exception_detection
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.reconciliation.pipeline import run_full_reconciliation
from mini_mis.reporting.csv_export import (
    EXCEPTIONS_COLUMNS,
    MATCHES_COLUMNS,
    export_exceptions_csv,
    export_matches_csv,
)

COMPANY_DATA_DIR = Path(__file__).resolve().parents[1] / "Zenalyst_MIS_Assignment_Data"
JULY_EXCEPTIONS_CSV = COMPANY_DATA_DIR / "answer_key_july" / "exceptions.csv"
JULY_MATCHES_CSV = COMPANY_DATA_DIR / "answer_key_july" / "matches.csv"


def test_exception_precedence_one_per_record() -> None:
    cands = [
        ExceptionCandidate("tally", "PMT-1", "unmatched", "No bank"),
        ExceptionCandidate("tally", "PMT-1", "needs_review", "Ambiguous"),
        ExceptionCandidate("tally", "PMT-1", "duplicate", "Duplicate of PMT-0"),
        ExceptionCandidate("bank", "B-1", "unmatched", "Charge"),
        ExceptionCandidate("bank", "B-1", "needs_review", "Review"),
    ]
    resolved = resolve_exception_precedence(cands)
    assert [(r.source, r.record_id, r.exception_type) for r in resolved] == [
        ("bank", "B-1", "needs_review"),
        ("tally", "PMT-1", "duplicate"),
    ]


def test_empty_csv_exports_have_exact_headers(tmp_path: Path) -> None:
    db_path = tmp_path / "empty.db"
    init_db(db_path).dispose()
    m_path = export_matches_csv(tmp_path, db_path=db_path)
    e_path = export_exceptions_csv(tmp_path, db_path=db_path)

    with m_path.open("r", encoding="utf-8") as f:
        assert tuple(next(csv.reader(f))) == MATCHES_COLUMNS
        assert list(csv.reader(f)) == []

    with e_path.open("r", encoding="utf-8") as f:
        assert tuple(next(csv.reader(f))) == EXCEPTIONS_COLUMNS
        assert list(csv.reader(f)) == []


def test_unpaid_sap_invoice_and_matched_operating_not_flagged(tmp_path: Path) -> None:
    db_path = tmp_path / "op.db"
    engine = init_db(db_path)
    try:
        with get_session_factory(engine)() as s:
            with s.begin():
                raw = RawRecord(
                    source="sap", source_id="1", source_file="s.csv", row_number=2,
                    raw_payload="{}", record_hash="h1",
                )
                s.add(raw)
                s.flush()
                s.add(Party(party_id="C1", party_name="Cust", party_type="customer"))
                # Unpaid SAP invoice
                s.add(
                    SapInvoice(
                        document_no="9001", posting_date=date(2026, 7, 1), document_type="Sales",
                        party_id="C1", reference="INV-1", net_amount_paise=10000,
                        gst_amount_paise=1800, gross_amount_paise=11800,
                        due_date=date(2026, 7, 31), raw_record_id=raw.id,
                    )
                )
                # Matched operating voucher + bank
                s.add(
                    TallyVoucher(
                        voucher_no="PMT-1", voucher_date=date(2026, 7, 6), voucher_type="Payment",
                        party_ledger="Rent - Office", narration="Rent Jul",
                        debit_paise=None, credit_paise=500000, raw_record_id=raw.id,
                    )
                )
                s.add(
                    BankTransaction(
                        txn_id="B-1", source_row_order=1, txn_date=date(2026, 7, 6),
                        value_date=date(2026, 7, 6), description="NEFT DR-LANDLORD RENT JUL",
                        ref_cheque_no="R1", debit_paise=500000, credit_paise=None,
                        balance_paise=1000000, raw_record_id=raw.id,
                    )
                )
    finally:
        engine.dispose()

    run_full_reconciliation(tmp_path, db_path=db_path)
    rep = run_exception_detection(tmp_path, db_path=db_path)
    assert rep.total_exceptions == 0


def test_synthetic_duplicate_and_csv_export_determinism(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    ing = run_ingestion(synthetic_input_dir, out)
    run_full_reconciliation(out, db_path=ing.db_path)
    exc_rep = run_exception_detection(out, db_path=ing.db_path)

    # PMT-0002 in synthetic_input_dir is a duplicate of PMT-0001
    assert exc_rep.total_exceptions == 1
    assert exc_rep.by_type == {"duplicate": 1}

    m1 = export_matches_csv(out, db_path=ing.db_path).read_bytes()
    e1 = export_exceptions_csv(out, db_path=ing.db_path).read_bytes()

    # Rerun everything and verify byte-identical CSVs
    run_ingestion(synthetic_input_dir, out)
    run_full_reconciliation(out, db_path=ing.db_path)
    run_exception_detection(out, db_path=ing.db_path)
    m2 = export_matches_csv(out, db_path=ing.db_path).read_bytes()
    e2 = export_exceptions_csv(out, db_path=ing.db_path).read_bytes()
    assert m1 == m2
    assert e1 == e2

    with (out / "exceptions.csv").open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 1
    assert rows[0]["source"] == "tally"
    assert rows[0]["record_id"] == "PMT-0002"
    assert rows[0]["exception_type"] == "duplicate"
    assert "PMT-0001" in rows[0]["note"]


@pytest.mark.skipif(
    not (COMPANY_DATA_DIR.exists() and JULY_EXCEPTIONS_CSV.exists() and JULY_MATCHES_CSV.exists()),
    reason="Company dataset or July answer key not present",
)
def test_full_dataset_july_exceptions_and_csv_determinism(tmp_path: Path) -> None:
    tracked_files = sorted(p for p in COMPANY_DATA_DIR.rglob("*") if p.is_file())
    before_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}

    out = tmp_path / "full_out"
    ing = run_ingestion(COMPANY_DATA_DIR, out)
    run_full_reconciliation(out, db_path=ing.db_path)
    run_exception_detection(out, db_path=ing.db_path)
    m_path = export_matches_csv(out, db_path=ing.db_path)
    e_path = export_exceptions_csv(out, db_path=ing.db_path)

    m_hash1 = hashlib.sha256(m_path.read_bytes()).hexdigest()
    e_hash1 = hashlib.sha256(e_path.read_bytes()).hexdigest()

    # Rerun and compare exact file hashes
    run_ingestion(COMPANY_DATA_DIR, out)
    run_full_reconciliation(out, db_path=ing.db_path)
    run_exception_detection(out, db_path=ing.db_path)
    m_hash2 = hashlib.sha256(export_matches_csv(out, db_path=ing.db_path).read_bytes()).hexdigest()
    e_hash2 = hashlib.sha256(export_exceptions_csv(out, db_path=ing.db_path).read_bytes()).hexdigest()
    assert m_hash1 == m_hash2
    assert e_hash1 == e_hash2

    # Evaluate July exceptions against answer key
    with JULY_EXCEPTIONS_CSV.open("r", encoding="utf-8-sig") as f:
        expected_july = {
            (r["source"], r["record_id"], r["exception_type"])
            for r in csv.DictReader(f)
        }

    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as session:
            vouchers = {v.voucher_no: v for v in session.scalars(select(TallyVoucher)).all()}
            banks = {b.txn_id: b for b in session.scalars(select(BankTransaction)).all()}
            assert session.scalar(select(func.count(ExceptionRecord.id))) == 25
    finally:
        engine.dispose()

    with e_path.open("r", encoding="utf-8") as f:
        pred_rows = list(csv.DictReader(f))
        assert tuple(pred_rows[0].keys()) == EXCEPTIONS_COLUMNS

    def is_july(src: str, rid: str) -> bool:
        d = vouchers[rid].voucher_date if src == "tally" else banks[rid].txn_date
        return date(2026, 7, 1) <= d <= date(2026, 7, 31)

    pred_july = {
        (r["source"], r["record_id"], r["exception_type"])
        for r in pred_rows
        if is_july(r["source"], r["record_id"])
    }
    assert pred_july == expected_july

    after_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}
    assert before_hashes == after_hashes
