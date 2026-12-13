"""Ingestion, idempotency, error handling, and full-dataset integration tests."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from sqlalchemy import func, select

from mini_mis.cli import main as cli_main
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import (
    BankTransaction,
    Party,
    RawRecord,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.ingestion.parsers import IngestionParseError
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.ingestion.validators import IngestionValidationError

COMPANY_DATA_DIR = Path(__file__).resolve().parents[1] / "Zenalyst_MIS_Assignment_Data"


def test_synthetic_ingestion_and_idempotency(synthetic_input_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "output"
    first = run_ingestion(synthetic_input_dir, out)
    assert first.sap_stats.inserted == 2
    assert first.tally_stats.inserted == 4  # Includes business-level duplicate PMT-0002
    assert first.bank_stats.inserted == 3
    assert first.sap_arithmetic_discrepancies == []
    assert first.bank_balance_discrepancies == []

    # Second import must be idempotent
    second = run_ingestion(synthetic_input_dir, out)
    assert second.sap_stats.inserted == 0
    assert second.sap_stats.unchanged == 2
    assert second.tally_stats.inserted == 0
    assert second.tally_stats.unchanged == 4
    assert second.bank_stats.inserted == 0
    assert second.bank_stats.unchanged == 3

    engine = create_db_engine(first.db_path)
    try:
        with get_session_factory(engine)() as session:
            assert session.scalar(select(func.count(SapInvoice.document_no))) == 2
            assert session.scalar(select(func.count(TallyVoucher.voucher_no))) == 4
            assert session.scalar(select(func.count(BankTransaction.txn_id))) == 3
            assert session.scalar(select(func.count(RawRecord.id))) == 9
    finally:
        engine.dispose()


def test_conflicting_source_id_is_reported_not_overwritten(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "output"
    run_ingestion(synthetic_input_dir, out)

    # Modify an existing SAP row's Gross Amount and re-import
    sap_file = synthetic_input_dir / "sap_invoices.csv"
    text = sap_file.read_text(encoding="utf-8")
    sap_file.write_text(text.replace("11800.00", "11801.00"), encoding="utf-8")

    second = run_ingestion(synthetic_input_dir, out)
    assert len(second.sap_stats.conflicts) == 1
    assert "9000000001" in second.sap_stats.conflicts[0]

    engine = create_db_engine(second.db_path)
    try:
        with get_session_factory(engine)() as session:
            inv = session.get(SapInvoice, "9000000001")
            assert inv is not None
            assert inv.gross_amount_paise == 1180000  # Original preserved
            assert session.scalar(select(func.count(RawRecord.id))) == 10  # Conflict raw row saved
    finally:
        engine.dispose()


def test_missing_file_and_missing_column_errors(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "output"
    (synthetic_input_dir / "bank_statement.csv").unlink()
    with pytest.raises(FileNotFoundError):
        run_ingestion(synthetic_input_dir, out)

    # Missing header column
    sap_file = synthetic_input_dir / "sap_invoices.csv"
    sap_file.write_text("Posting Date,Document No\n21.05.2026,9000000001\n", encoding="utf-8")
    with pytest.raises(IngestionValidationError, match="Missing required columns"):
        run_ingestion(synthetic_input_dir, out)


def test_malformed_input_aborts_cleanly(synthetic_input_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "output"
    tally_file = synthetic_input_dir / "tally_vouchers.csv"
    tally_file.write_text(
        "Date,Voucher Type,Voucher No,Party Ledger,Narration,Debit,Credit\n"
        "BAD-DATE,Receipt,RCT-0001,Alpha Builders,Test,100.00,\n",
        encoding="utf-8",
    )
    with pytest.raises(IngestionParseError, match="invalid date"):
        run_ingestion(synthetic_input_dir, out)


def test_cli_runs_phase2_ingestion(synthetic_input_dir: Path, tmp_path: Path) -> None:
    out = tmp_path / "cli_out"
    rc = cli_main(["--input", str(synthetic_input_dir), "--output", str(out)])
    assert rc == 0
    assert (out / "mini_mis.db").exists()
    assert (out / "matches.csv").exists()
    assert (out / "exceptions.csv").exists()
    assert (out / "mis_summary.json").exists()


@pytest.mark.skipif(
    not COMPANY_DATA_DIR.exists(),
    reason="Company dataset folder not present in this environment",
)
def test_full_company_dataset_ingestion_and_checksum_integrity(tmp_path: Path) -> None:
    tracked_files = sorted(p for p in COMPANY_DATA_DIR.rglob("*") if p.is_file())
    before_hashes = {
        p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files
    }

    out = tmp_path / "company_out"
    first = run_ingestion(COMPANY_DATA_DIR, out)
    assert first.sap_stats.inserted == 1179
    assert first.tally_stats.inserted == 785
    assert first.bank_stats.inserted == 981
    assert first.sap_arithmetic_discrepancies == []
    assert first.bank_balance_discrepancies == []

    # Second run must create zero additional rows
    second = run_ingestion(COMPANY_DATA_DIR, out)
    assert second.sap_stats.inserted == 0
    assert second.sap_stats.unchanged == 1179
    assert second.tally_stats.inserted == 0
    assert second.tally_stats.unchanged == 785
    assert second.bank_stats.inserted == 0
    assert second.bank_stats.unchanged == 981

    engine = create_db_engine(first.db_path)
    try:
        with get_session_factory(engine)() as session:
            assert session.scalar(select(func.count(SapInvoice.document_no))) == 1179
            assert (
                session.scalar(
                    select(func.count(SapInvoice.document_no)).where(
                        SapInvoice.document_type == "Sales"
                    )
                )
                == 305
            )
            assert (
                session.scalar(
                    select(func.count(SapInvoice.document_no)).where(
                        SapInvoice.document_type == "Purchase"
                    )
                )
                == 874
            )
            assert (
                session.scalar(
                    select(func.count(SapInvoice.document_no)).where(
                        SapInvoice.posting_date < "2026-07-01"
                    )
                )
                == 301
            )
            assert session.scalar(select(func.count(TallyVoucher.voucher_no))) == 785
            assert (
                session.scalar(
                    select(func.count(TallyVoucher.voucher_no)).where(
                        TallyVoucher.voucher_type == "Receipt"
                    )
                )
                == 168
            )
            assert (
                session.scalar(
                    select(func.count(TallyVoucher.voucher_no)).where(
                        TallyVoucher.voucher_type == "Payment"
                    )
                )
                == 611
            )
            assert (
                session.scalar(
                    select(func.count(TallyVoucher.voucher_no)).where(
                        TallyVoucher.voucher_type == "Journal"
                    )
                )
                == 6
            )
            assert session.scalar(select(func.count(BankTransaction.txn_id))) == 981
            assert session.scalar(select(func.count(Party.party_id))) == 51
            # Potential business duplicates retained
            assert session.get(TallyVoucher, "PMT-1831") is not None
            assert session.get(TallyVoucher, "PMT-1841") is not None
    finally:
        engine.dispose()

    after_hashes = {
        p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files
    }
    assert before_hashes == after_hashes
