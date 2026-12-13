"""Automated tests for Phase 6 monthly MIS calculations, JSON export, and isolation."""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from mini_mis.cli import main as cli_main
from mini_mis.database.models import (
    BankTransaction,
    OpeningBalance,
    Party,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.exceptions.pipeline import run_exception_detection
from mini_mis.mis.calculator import compute_monthly_mis
from mini_mis.mis.periods import detect_reporting_periods, make_period
from mini_mis.mis.pipeline import run_mis_calculations
from mini_mis.reconciliation.pipeline import run_full_reconciliation
from mini_mis.reporting.csv_export import export_exceptions_csv, export_matches_csv
from mini_mis.reporting.json_export import export_mis_summary_json

COMPANY_DATA_DIR = Path(__file__).resolve().parents[1] / "Zenalyst_MIS_Assignment_Data"
JULY_MIS_JSON = COMPANY_DATA_DIR / "answer_key_july" / "mis_summary.json"

REQUIRED_MIS_KEYS = {
    "revenue",
    "expenses",
    "net_cash_flow",
    "closing_bank_balance",
    "receivables_outstanding",
    "payables_outstanding",
    "top_5_vendors",
    "unreconciled_count",
    "unreconciled_amount",
}


def test_dynamic_periods_leap_year_and_year_transition() -> None:
    p_leap = make_period(2024, 2)
    assert p_leap.end_date == date(2024, 2, 29)
    p_dec = make_period(2026, 12)
    assert p_dec.end_date == date(2026, 12, 31)

    ob = OpeningBalance(
        as_of_date=date(2026, 12, 1),
        tally_opening_balance_paise=100000,
        bank_opening_balance_paise=100000,
        source_file="ob.json",
    )
    b1 = BankTransaction(
        txn_id="B1", source_row_order=1, txn_date=date(2026, 12, 15),
        value_date=date(2026, 12, 15), description="X", ref_cheque_no=None,
        debit_paise=1000, credit_paise=None, balance_paise=99000, raw_record_id=1,
    )
    b2 = BankTransaction(
        txn_id="B2", source_row_order=2, txn_date=date(2027, 1, 5),
        value_date=date(2027, 1, 5), description="Y", ref_cheque_no=None,
        debit_paise=None, credit_paise=2000, balance_paise=101000, raw_record_id=2,
    )
    periods = detect_reporting_periods(ob, [b1, b2], [])
    assert [p.key for p in periods] == ["2026-12", "2027-01"]


def test_partial_cross_month_settlement_and_full_gross_rule() -> None:
    ob = OpeningBalance(
        as_of_date=date(2026, 7, 1),
        tally_opening_balance_paise=1000000,
        bank_opening_balance_paise=1000000,
        source_file="ob.json",
    )
    parties = [Party(party_id="C1", party_name="Cust 1", party_type="customer")]
    # Sales invoice posted in July: Net=10,000, GST=1,800, Gross=11,800
    inv = SapInvoice(
        document_no="9001", posting_date=date(2026, 7, 10), document_type="Sales",
        party_id="C1", reference="INV-1", net_amount_paise=1000000,
        gst_amount_paise=180000, gross_amount_paise=1180000,
        due_date=date(2026, 8, 9), raw_record_id=1,
    )
    # Part 1 in July (6,000), Part 2 in August (5,600) -> total 11,600 = 11,800 - 200 (2% TDS)
    v1 = TallyVoucher(
        voucher_no="RCT-1", voucher_date=date(2026, 7, 20), voucher_type="Receipt",
        party_ledger="Cust 1", narration="part", debit_paise=600000, credit_paise=None,
        resolved_party_id="C1", raw_record_id=2,
    )
    v2 = TallyVoucher(
        voucher_no="RCT-2", voucher_date=date(2026, 8, 5), voucher_type="Receipt",
        party_ledger="Cust 1", narration="part", debit_paise=560000, credit_paise=None,
        resolved_party_id="C1", raw_record_id=3,
    )
    a1 = PaymentAllocation(
        sap_document_no="9001", tally_voucher_no="RCT-1",
        allocated_cash_paise=600000, allocated_tds_paise=0, settled_gross_paise=600000,
    )
    a2 = PaymentAllocation(
        sap_document_no="9001", tally_voucher_no="RCT-2",
        allocated_cash_paise=560000, allocated_tds_paise=20000, settled_gross_paise=580000,
    )
    b1 = BankTransaction(
        txn_id="B1", source_row_order=1, txn_date=date(2026, 7, 20),
        value_date=date(2026, 7, 20), description="CR", ref_cheque_no="R1",
        debit_paise=None, credit_paise=600000, balance_paise=1600000, raw_record_id=4,
    )
    b2 = BankTransaction(
        txn_id="B2", source_row_order=2, txn_date=date(2026, 8, 5),
        value_date=date(2026, 8, 5), description="CR", ref_cheque_no="R2",
        debit_paise=None, credit_paise=560000, balance_paise=2160000, raw_record_id=5,
    )
    links = [
        ReconciliationLink(
            match_id="M1", left_source="tally", left_id="RCT-1",
            right_source="bank", right_id="B1", match_type="exact", confidence=1.0, reason="ok",
        ),
        ReconciliationLink(
            match_id="M2", left_source="tally", left_id="RCT-2",
            right_source="bank", right_id="B2", match_type="exact", confidence=1.0, reason="ok",
        ),
    ]

    entries = compute_monthly_mis(
        opening_balance=ob,
        invoices=[inv],
        vouchers=[v1, v2],
        bank_txns=[b1, b2],
        parties=parties,
        links=links,
        allocations=[a1, a2],
    )
    assert [e.period.key for e in entries] == ["2026-07", "2026-08"]
    # July: partially settled -> still counts at full gross 11,800.00!
    assert entries[0].receivables_outstanding_paise == 1180000
    assert entries[0].revenue_paise == 1000000
    assert entries[0].net_cash_flow_paise == 600000
    assert entries[0].closing_bank_balance_paise == 1600000
    # August: completed -> receivables drop to 0
    assert entries[1].receivables_outstanding_paise == 0
    assert entries[1].closing_bank_balance_paise == 2160000


def test_synthetic_pipeline_json_schema_and_top_vendors(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    rc = cli_main(["--input", str(synthetic_input_dir), "--output", str(out)])
    assert rc == 0
    mis_file = out / "mis_summary.json"
    assert mis_file.exists()

    data = json.loads(mis_file.read_text(encoding="utf-8"))
    assert list(data.keys()) == ["2026-07"]
    july = data["2026-07"]
    assert set(july.keys()) == REQUIRED_MIS_KEYS
    assert isinstance(july["unreconciled_count"], int)
    assert july["revenue"] == 0.0  # Synthetic sales invoice was posted in May
    assert july["expenses"] == 5000.0
    assert july["top_5_vendors"] == [{"vendor": "Beta Cements Ltd", "net_amount": 5000.0}]


@pytest.mark.skipif(
    not (COMPANY_DATA_DIR.exists() and JULY_MIS_JSON.exists()),
    reason="Company dataset or July MIS answer key not present",
)
def test_production_isolation_july_mis_accuracy_and_determinism(tmp_path: Path) -> None:
    tracked_files = sorted(p for p in COMPANY_DATA_DIR.rglob("*") if p.is_file())
    before_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}

    # Copy ONLY the 4 required input files into an isolated input directory (no answer_key_july, no bonus)
    iso_in = tmp_path / "isolated_input"
    iso_in.mkdir()
    for fname in ("sap_invoices.csv", "tally_vouchers.csv", "bank_statement.csv", "opening_balances.json"):
        shutil.copy2(COMPANY_DATA_DIR / fname, iso_in / fname)

    out = tmp_path / "iso_out"
    assert cli_main(["--input", str(iso_in), "--output", str(out)]) == 0

    m_file = out / "matches.csv"
    e_file = out / "exceptions.csv"
    j_file = out / "mis_summary.json"
    assert m_file.exists() and e_file.exists() and j_file.exists()

    h1 = (
        hashlib.sha256(m_file.read_bytes()).hexdigest(),
        hashlib.sha256(e_file.read_bytes()).hexdigest(),
        hashlib.sha256(j_file.read_bytes()).hexdigest(),
    )

    # Second run must produce byte-identical outputs
    assert cli_main(["--input", str(iso_in), "--output", str(out)]) == 0
    h2 = (
        hashlib.sha256(m_file.read_bytes()).hexdigest(),
        hashlib.sha256(e_file.read_bytes()).hexdigest(),
        hashlib.sha256(j_file.read_bytes()).hexdigest(),
    )
    assert h1 == h2

    actual = json.loads(j_file.read_text(encoding="utf-8"))
    assert list(actual.keys()) == ["2026-07", "2026-08", "2026-09"]

    expected_july = json.loads(JULY_MIS_JSON.read_text(encoding="utf-8"))["2026-07"]
    act_july = actual["2026-07"]
    assert set(act_july.keys()) == REQUIRED_MIS_KEYS

    for k in (
        "revenue",
        "expenses",
        "net_cash_flow",
        "closing_bank_balance",
        "receivables_outstanding",
        "payables_outstanding",
        "unreconciled_amount",
    ):
        assert abs(Decimal(str(act_july[k])) - Decimal(str(expected_july[k]))) == Decimal("0.00")

    assert act_july["unreconciled_count"] == expected_july["unreconciled_count"]
    assert act_july["top_5_vendors"] == expected_july["top_5_vendors"]

    after_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}
    assert before_hashes == after_hashes
