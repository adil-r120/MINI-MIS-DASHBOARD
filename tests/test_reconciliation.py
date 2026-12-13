"""Automated tests for Phase 3 SAP-to-Tally reconciliation."""

from __future__ import annotations

import csv
import hashlib
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import func, select

from mini_mis.config import rupees_to_paise
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import (
    BankTransaction,
    Party,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.reconciliation.allocations import AllocationTracker
from mini_mis.reconciliation.party_resolution import resolve_party_for_voucher
from mini_mis.reconciliation.pipeline import run_sap_tally_reconciliation
from mini_mis.reconciliation.reference_extraction import extract_references
from mini_mis.reconciliation.sap_tally import reconcile_sap_to_tally
from mini_mis.reconciliation.tds import calculate_tds_paise, match_settlement_amount

COMPANY_DATA_DIR = Path(__file__).resolve().parents[1] / "Zenalyst_MIS_Assignment_Data"
JULY_MATCHES_CSV = COMPANY_DATA_DIR / "answer_key_july" / "matches.csv"


def test_party_resolution_variants_and_ambiguity() -> None:
    parties = [
        Party(party_id="C1", party_name="Kanchi Educational Society", party_type="customer"),
        Party(party_id="V1", party_name="Sri Balaji Cements Pvt Ltd", party_type="vendor"),
        Party(party_id="V2", party_name="Kaveri Ready Mix Concrete Pvt Ltd", party_type="vendor"),
        Party(party_id="V3", party_name="Basavanna Painting Contractors", party_type="vendor"),
        Party(party_id="V4", party_name="Alpha Steel Works", party_type="vendor"),
        Party(party_id="V5", party_name="Alpha Steel Traders", party_type="vendor"),
    ]
    assert resolve_party_for_voucher("Kanchi Edu Society", "Receipt", parties).party_id == "C1"
    assert resolve_party_for_voucher("Balaji Cements (Sri)", "Payment", parties).party_id == "V1"
    assert resolve_party_for_voucher("Kaveri RMC Pvt Ltd", "Payment", parties).party_id == "V2"
    assert resolve_party_for_voucher("Basavanna Painters", "Payment", parties).party_id == "V3"
    # Incompatible role must not match
    assert resolve_party_for_voucher("Kanchi Educational Society", "Payment", parties).party_id is None
    # Ambiguous close candidates must not be forced
    assert resolve_party_for_voucher("Alpha Steel", "Payment", parties).party_id is None
    # Journal must not resolve
    assert resolve_party_for_voucher("Bank Charges", "Journal", parties).party_id is None


def test_reference_extraction_patterns() -> None:
    r1 = extract_references("Recd against Inv 2111, TDS deducted")
    assert r1.exact_refs == ("INV-2111",)
    assert not r1.has_partial_indicator

    r2 = extract_references("Against bill no SKE/357/26-27, SKE/358/26-27")
    assert r2.exact_refs == ("SKE/357/26-27", "SKE/358/26-27")

    r3 = extract_references("Against Inv 2118 (part payment)")
    assert r3.exact_refs == ("INV-2118",)
    assert r3.has_partial_indicator

    r4 = extract_references("Against bill no MSW/719/62-27")
    assert r4.exact_refs == ()
    assert r4.fuzzy_refs == ("MSW/719/26-27",)


def test_tds_calculation_and_rounding() -> None:
    # 2% of 13,89,607.00 = 27,792.14 -> 27,792.00
    assert calculate_tds_paise(138960700, Decimal("0.02")) == 2779200
    # 0.1% of 1,90,814.34 = 190.81434 -> 191.00
    assert calculate_tds_paise(19081434, Decimal("0.001")) == 19100
    res = match_settlement_amount(
        document_type="Sales",
        net_amount_paise=138960700,
        gross_amount_paise=163973626,
        cash_amount_paise=161194426,
    )
    assert res.matched is True
    assert res.rate == Decimal("0.02")
    assert res.expected_tds_paise == 2779200

    # Unsupported 5% deduction should not match
    bad = match_settlement_amount(
        document_type="Sales",
        net_amount_paise=10000000,
        gross_amount_paise=11800000,
        cash_amount_paise=11300000,
    )
    assert bad.matched is False


def test_allocation_capacity_and_double_counting_prevention() -> None:
    inv = SapInvoice(
        document_no="9001",
        posting_date=date(2026, 7, 1),
        document_type="Sales",
        party_id="C1",
        reference="INV-1",
        net_amount_paise=1000000,
        gst_amount_paise=180000,
        gross_amount_paise=1180000,
        due_date=date(2026, 7, 31),
        raw_record_id=1,
    )
    v1 = TallyVoucher(
        voucher_no="RCT-1",
        voucher_date=date(2026, 7, 5),
        voucher_type="Receipt",
        party_ledger="Cust",
        narration="part",
        debit_paise=600000,
        credit_paise=None,
        raw_record_id=2,
    )
    inv2 = SapInvoice(
        document_no="9002",
        posting_date=date(2026, 7, 1),
        document_type="Sales",
        party_id="C1",
        reference="INV-2",
        net_amount_paise=1000000,
        gst_amount_paise=180000,
        gross_amount_paise=1180000,
        due_date=date(2026, 7, 31),
        raw_record_id=3,
    )
    tracker = AllocationTracker({"9001": inv, "9002": inv2}, {"RCT-1": v1})
    tracker.allocate(sap_document_no="9001", tally_voucher_no="RCT-1", cash_paise=600000, tds_paise=0)
    assert tracker.remaining_invoice_gross["9001"] == 580000
    assert tracker.remaining_voucher_cash["RCT-1"] == 0
    with pytest.raises(ValueError, match="Duplicate allocation pair"):
        tracker.allocate(sap_document_no="9001", tally_voucher_no="RCT-1", cash_paise=100)
    with pytest.raises(ValueError, match="over-allocated"):
        tracker.allocate(sap_document_no="9002", tally_voucher_no="RCT-1", cash_paise=100)


def test_ambiguous_identical_invoices_emit_review_without_allocation() -> None:
    parties = [Party(party_id="V1", party_name="Vendor A", party_type="vendor")]
    inv1 = SapInvoice(
        document_no="5101",
        posting_date=date(2026, 7, 1),
        document_type="Purchase",
        party_id="V1",
        reference="VA/1/26-27",
        net_amount_paise=100000,
        gst_amount_paise=18000,
        gross_amount_paise=118000,
        due_date=date(2026, 7, 31),
        raw_record_id=1,
    )
    inv2 = SapInvoice(
        document_no="5102",
        posting_date=date(2026, 7, 2),
        document_type="Purchase",
        party_id="V1",
        reference="VA/2/26-27",
        net_amount_paise=100000,
        gst_amount_paise=18000,
        gross_amount_paise=118000,
        due_date=date(2026, 8, 1),
        raw_record_id=2,
    )
    v = TallyVoucher(
        voucher_no="PMT-1",
        voucher_date=date(2026, 7, 5),
        voucher_type="Payment",
        party_ledger="Vendor A",
        narration="Payment",
        debit_paise=None,
        credit_paise=118000,
        raw_record_id=3,
    )
    links, tracker = reconcile_sap_to_tally([inv1, inv2], [v], parties, [])
    assert len(links) == 2
    assert all(ln.match_type == "review" for ln in links)
    assert len(tracker.entries) == 0


def test_synthetic_reconciliation_and_rerun_idempotency(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    ing = run_ingestion(synthetic_input_dir, out)
    r1 = run_sap_tally_reconciliation(out, db_path=ing.db_path)
    assert r1.total_links == 2
    assert r1.allocations_count == 2
    assert r1.review_links == 0

    # Rerun must produce identical counts without duplicates
    r2 = run_sap_tally_reconciliation(out, db_path=ing.db_path)
    assert r2.total_links == 2
    assert r2.allocations_count == 2

    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as session:
            assert session.scalar(select(func.count(ReconciliationLink.id))) == 2
            assert session.scalar(select(func.count(PaymentAllocation.id))) == 2
            # Business duplicate PMT-0002 must still exist and remain unlinked
            assert session.get(TallyVoucher, "PMT-0002") is not None
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not (COMPANY_DATA_DIR.exists() and JULY_MATCHES_CSV.exists()),
    reason="Company dataset or July answer key not present",
)
def test_full_dataset_july_sap_tally_evaluation_and_rerun(tmp_path: Path) -> None:
    tracked_files = sorted(p for p in COMPANY_DATA_DIR.rglob("*") if p.is_file())
    before_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}

    out = tmp_path / "full_out"
    ing = run_ingestion(COMPANY_DATA_DIR, out)
    r1 = run_sap_tally_reconciliation(out, db_path=ing.db_path)
    r2 = run_sap_tally_reconciliation(out, db_path=ing.db_path)
    assert r1.total_links == r2.total_links
    assert r1.allocations_count == r2.allocations_count

    with JULY_MATCHES_CSV.open("r", encoding="utf-8-sig") as f:
        expected = {
            (row["left_id"], row["right_id"])
            for row in csv.DictReader(f)
            if row["left_source"] == "sap" and row["right_source"] == "tally"
        }

    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as session:
            vouchers = {v.voucher_no: v for v in session.scalars(select(TallyVoucher)).all()}
            links = list(session.scalars(select(ReconciliationLink)).all())
            predicted_july = {
                (ln.left_id, ln.right_id)
                for ln in links
                if ln.match_type != "review"
                and date(2026, 7, 1) <= vouchers[ln.right_id].voucher_date <= date(2026, 7, 31)
            }
            tp = len(predicted_july & expected)
            fp = len(predicted_july - expected)
            fn = len(expected - predicted_july)
            precision = tp / (tp + fp)
            recall = tp / (tp + fn)
            f1 = 2 * precision * recall / (precision + recall)
            assert f1 >= 0.99
            assert tp == 260 and fp == 0 and fn == 0
    finally:
        engine.dispose()

    after_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}
    assert before_hashes == after_hashes
