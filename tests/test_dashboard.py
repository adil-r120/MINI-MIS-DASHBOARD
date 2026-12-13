"""Automated tests for Phase 7 Streamlit dashboard data loading, formatting, and UI."""

from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest

from mini_mis.cli import main as cli_main
from mini_mis.dashboard.components import (
    build_closing_balance_df,
    build_net_cash_flow_df,
    build_receivables_payables_df,
    build_revenue_expenses_df,
    build_top_vendors_df,
    filter_exceptions_df,
    get_month_exceptions,
    summarize_exception_types,
)
from mini_mis.dashboard.data_loader import DashboardDataError, load_dashboard_data
from mini_mis.dashboard.formatting import format_inr, format_month_label
from mini_mis.database.connection import get_session_factory, init_db
from mini_mis.database.models import BankTransaction, Party, RawRecord, SapInvoice, TallyVoucher

COMPANY_OUTPUT_DIR = Path(__file__).resolve().parents[1] / "output"


def test_format_inr_and_month_labels() -> None:
    assert format_inr(49632299.00) == "₹4,96,32,299.00"
    assert format_inr(-19604077.61) == "-₹1,96,04,077.61"
    assert format_inr(590.00) == "₹590.00"
    assert format_inr(0.00) == "₹0.00"
    assert format_month_label("2026-07") == "July 2026"
    assert format_month_label("2026-10") == "October 2026"


def test_dashboard_loader_missing_and_invalid_files(tmp_path: Path) -> None:
    with pytest.raises(DashboardDataError, match="Generated MIS output was not found"):
        load_dashboard_data(tmp_path)

    mis_path = tmp_path / "mis_summary.json"
    exc_path = tmp_path / "exceptions.csv"

    # Invalid JSON
    mis_path.write_text("{bad", encoding="utf-8")
    with pytest.raises(DashboardDataError, match="Invalid JSON"):
        load_dashboard_data(tmp_path)

    # Invalid month key
    mis_path.write_text(json.dumps({"2026-13": {}}), encoding="utf-8")
    with pytest.raises(DashboardDataError, match="Invalid reporting month key"):
        load_dashboard_data(tmp_path)

    # Missing required field
    mis_path.write_text(json.dumps({"2026-07": {"revenue": 100.0}}), encoding="utf-8")
    with pytest.raises(DashboardDataError, match="Missing required MIS field"):
        load_dashboard_data(tmp_path)

    # Valid JSON, missing exceptions.csv
    valid_month = {
        "revenue": 100.0,
        "expenses": 50.0,
        "net_cash_flow": -10.0,
        "closing_bank_balance": 90.0,
        "receivables_outstanding": 20.0,
        "payables_outstanding": 10.0,
        "top_5_vendors": [{"vendor": "V1", "net_amount": 50.0}],
        "unreconciled_count": 0,
        "unreconciled_amount": 0.0,
    }
    mis_path.write_text(json.dumps({"2026-07": valid_month}), encoding="utf-8")
    with pytest.raises(DashboardDataError, match="Generated exceptions file was not found"):
        load_dashboard_data(tmp_path)

    # Wrong exceptions.csv header
    exc_path.write_text("source,record_id\nbank,B1\n", encoding="utf-8")
    with pytest.raises(DashboardDataError, match="Invalid exceptions.csv columns"):
        load_dashboard_data(tmp_path)

    # Empty exceptions.csv (header-only) is valid
    exc_path.write_text("source,record_id,exception_type,note\n", encoding="utf-8")
    data = load_dashboard_data(tmp_path)
    assert data.months == ("2026-07",)
    assert data.exceptions == ()


def test_exception_date_resolution_and_chart_preparation(tmp_path: Path) -> None:
    db_path = tmp_path / "mini_mis.db"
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
                s.add(Party(party_id="C1", party_name="Cust 1", party_type="customer"))
                s.add(
                    SapInvoice(
                        document_no="9001", posting_date=date(2026, 7, 15), document_type="Sales",
                        party_id="C1", reference="INV-1", net_amount_paise=10000,
                        gst_amount_paise=1800, gross_amount_paise=11800,
                        due_date=date(2026, 8, 14), raw_record_id=raw.id,
                    )
                )
                s.add(
                    TallyVoucher(
                        voucher_no="PMT-1", voucher_date=date(2026, 8, 5), voucher_type="Payment",
                        party_ledger="V", narration="n", debit_paise=None, credit_paise=5000,
                        raw_record_id=raw.id,
                    )
                )
                s.add(
                    BankTransaction(
                        txn_id="B-1", source_row_order=1, txn_date=date(2026, 10, 2),
                        value_date=date(2026, 10, 2), description="CHG", ref_cheque_no=None,
                        debit_paise=59000, credit_paise=None, balance_paise=100000,
                        raw_record_id=raw.id,
                    )
                )
    finally:
        engine.dispose()

    m_template = {
        "revenue": 1000.0,
        "expenses": 400.0,
        "net_cash_flow": -250.0,
        "closing_bank_balance": 750.0,
        "receivables_outstanding": 500.0,
        "payables_outstanding": 200.0,
        "top_5_vendors": [{"vendor": "Vendor B", "net_amount": 300.0}, {"vendor": "Vendor A", "net_amount": 100.0}],
        "unreconciled_count": 1,
        "unreconciled_amount": 590.0,
    }
    (tmp_path / "mis_summary.json").write_text(
        json.dumps({"2026-10": m_template, "2026-07": m_template, "2026-08": m_template}),
        encoding="utf-8",
    )
    (tmp_path / "exceptions.csv").write_text(
        "source,record_id,exception_type,note\n"
        "sap,9001,needs_review,Check SAP\n"
        "tally,PMT-1,duplicate,Dup payment\n"
        "bank,B-1,unmatched,Unbooked charge\n"
        "bank,MISSING_ID,amount_mismatch,Missing from DB\n",
        encoding="utf-8",
    )

    data = load_dashboard_data(tmp_path)
    assert data.months == ("2026-07", "2026-08", "2026-10")
    assert len(data.warnings) == 1  # MISSING_ID warning

    jul_exc, unresolved = get_month_exceptions(data, "2026-07")
    assert [(e.source, e.record_id) for e in jul_exc] == [("sap", "9001")]
    assert [(e.source, e.record_id) for e in unresolved] == [("bank", "MISSING_ID")]

    oct_exc, _ = get_month_exceptions(data, "2026-10")
    assert [(e.source, e.record_id) for e in oct_exc] == [("bank", "B-1")]
    assert summarize_exception_types(oct_exc)["unmatched"] == 1
    assert len(filter_exceptions_df(oct_exc, source_filter="bank")) == 1

    # Charts preserve chronological order and negative cash flow
    ncf_df = build_net_cash_flow_df(data)
    assert list(ncf_df["Month Key"]) == ["2026-07", "2026-08", "2026-10"]
    assert list(ncf_df["Net Cash Flow"]) == [-250.0, -250.0, -250.0]
    assert list(build_closing_balance_df(data)["Closing Bank Balance"]) == [750.0, 750.0, 750.0]
    assert len(build_revenue_expenses_df(data)) == 6
    assert len(build_receivables_payables_df(data)) == 6
    assert list(build_top_vendors_df(data, "2026-07")["Vendor"]) == ["Vendor B", "Vendor A"]


def test_streamlit_apptest_renders_synthetic_and_switches_months(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest

    out = tmp_path / "app_out"
    assert cli_main(["--input", str(synthetic_input_dir), "--output", str(out)]) == 0

    at = AppTest.from_string(
        f"""
from pathlib import Path
from mini_mis.dashboard.app import render_dashboard
render_dashboard(Path(r"{out}"))
"""
    )
    at.run(timeout=30)
    assert not at.exception
    assert at.selectbox[0].value == "2026-07"
    assert len(at.metric) >= 8


@pytest.mark.skipif(
    not (COMPANY_OUTPUT_DIR / "mis_summary.json").exists(),
    reason="Generated company output folder not present",
)
def test_streamlit_apptest_company_output_readonly_and_accurate() -> None:
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest

    files = [
        COMPANY_OUTPUT_DIR / "matches.csv",
        COMPANY_OUTPUT_DIR / "exceptions.csv",
        COMPANY_OUTPUT_DIR / "mis_summary.json",
    ]
    before_hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in files]

    at = AppTest.from_string(
        f"""
from pathlib import Path
from mini_mis.dashboard.app import render_dashboard
render_dashboard(Path(r"{COMPANY_OUTPUT_DIR}"))
"""
    )
    at.run(timeout=30)
    assert not at.exception
    # Default to latest month (2026-09)
    assert at.selectbox[0].value == "2026-09"

    # Switch to July 2026 and verify displayed KPIs & exception count
    at.selectbox[0].set_value("2026-07").run(timeout=30)
    assert not at.exception
    metric_values = {m.label: m.value for m in at.metric}
    assert metric_values["Revenue"] == "₹4,96,32,299.00"
    assert metric_values["Expenses"] == "₹4,03,26,028.86"
    assert metric_values["Net Cash Flow"] == "-₹1,96,04,077.61"
    assert metric_values["Closing Bank Balance"] == "₹1,68,45,922.39"
    assert metric_values["Receivables Outstanding"] == "₹10,00,53,528.96"
    assert metric_values["Payables Outstanding"] == "₹4,56,43,027.69"
    assert metric_values["Unreconciled Bank Count"] == "1"
    assert metric_values["Unreconciled Bank Amount"] == "₹590.00"
    assert metric_values["Month Exceptions"] == "5"

    after_hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in files]
    assert before_hashes == after_hashes
