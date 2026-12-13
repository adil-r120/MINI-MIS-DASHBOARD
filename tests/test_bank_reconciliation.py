"""Automated tests for Phase 4 Tally-to-Bank and combined two-stage reconciliation."""

from __future__ import annotations

import csv
import hashlib
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select

from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import BankTransaction, Party, ReconciliationLink, TallyVoucher
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.reconciliation.bank_party_resolution import resolve_party_for_bank_line
from mini_mis.reconciliation.bank_reference_extraction import parse_bank_description
from mini_mis.reconciliation.pipeline import run_full_reconciliation
from mini_mis.reconciliation.tally_bank import reconcile_tally_to_bank

COMPANY_DATA_DIR = Path(__file__).resolve().parents[1] / "Zenalyst_MIS_Assignment_Data"
JULY_MATCHES_CSV = COMPANY_DATA_DIR / "answer_key_july" / "matches.csv"


def _make_voucher(
    vno: str,
    vdate: date,
    vtype: str,
    ledger: str,
    amt_paise: int,
    *,
    narration: str = "",
    party_id: str | None = None,
) -> TallyVoucher:
    is_in = vtype == "Receipt" or (vtype == "Journal" and "Interest" in ledger)
    return TallyVoucher(
        voucher_no=vno,
        voucher_date=vdate,
        voucher_type=vtype,
        party_ledger=ledger,
        narration=narration,
        debit_paise=amt_paise if is_in else None,
        credit_paise=None if is_in else amt_paise,
        resolved_party_id=party_id,
        raw_record_id=1,
    )


def _make_bank(
    tid: str,
    tdate: date,
    desc: str,
    amt_paise: int,
    *,
    direction: str,
    ref: str | None = None,
    order: int = 1,
) -> BankTransaction:
    return BankTransaction(
        txn_id=tid,
        source_row_order=order,
        txn_date=tdate,
        value_date=tdate,
        description=desc,
        ref_cheque_no=ref,
        debit_paise=amt_paise if direction == "out" else None,
        credit_paise=amt_paise if direction == "in" else None,
        balance_paise=1000000,
        raw_record_id=1,
    )


def test_bank_description_parsing_and_truncated_party_resolution() -> None:
    p1 = parse_bank_description("RTGS CR-IOBA0764016-MALABAR COAST PROPERTI INV 2118", "REF1")
    assert p1.transfer_mode == "RTGS"
    assert p1.party_segment == "MALABAR COAST PROPERTI"
    assert p1.invoice_refs == ("INV-2118",)

    p2 = parse_bank_description("CHQ PAID-000341-SAI KRUPA EARTHWORKS", "000341")
    assert p2.transfer_mode == "CHQ"
    assert p2.cheque_no == "000341"

    p3 = parse_bank_description("ECS RTN CHGS INCL GST 17JUL26", None)
    assert p3.is_bank_charge is True
    assert p3.is_regular_bank_charge is False

    parties = [
        Party(party_id="C1", party_name="Malabar Coast Properties Pvt Ltd", party_type="customer"),
        Party(party_id="V1", party_name="Saikrupa Earthworks & Excavation", party_type="vendor"),
    ]
    assert resolve_party_for_bank_line(p1.party_segment, "in", parties).party_id == "C1"
    assert resolve_party_for_bank_line(p2.party_segment, "out", parties).party_id == "V1"
    # Incompatible direction must not resolve
    assert resolve_party_for_bank_line(p1.party_segment, "out", parties).party_id is None


def test_incompatible_directions_do_not_match() -> None:
    parties = [Party(party_id="V1", party_name="Safesite Security Services", party_type="vendor")]
    v = _make_voucher("RCT-1", date(2026, 8, 20), "Receipt", "Safesite Security", 8802111)
    b = _make_bank("T1", date(2026, 8, 21), "NEFT DR-UBIN01-SAFESITE SECURITY SERV", 8802111, direction="out")
    tracker = reconcile_tally_to_bank([v], [b], parties)
    assert len(tracker.decisions) == 0


def test_cross_month_and_combined_bank_matching() -> None:
    parties = [Party(party_id="C1", party_name="Tungabhadra Builders LLP", party_type="customer")]
    v1 = _make_voucher("RCT-1", date(2026, 7, 6), "Receipt", "Tungabhadra Builders", 120000, party_id="C1")
    v2 = _make_voucher("RCT-2", date(2026, 7, 6), "Receipt", "Tungabhadra Builders", 80000, party_id="C1")
    v3 = _make_voucher("RCT-3", date(2026, 7, 31), "Receipt", "Tungabhadra Builders", 50000, party_id="C1")

    b_comb = _make_bank("T1", date(2026, 7, 6), "RTGS CR-UBIN01-TUNGABHADRA BUILDERS L", 200000, direction="in", order=1)
    b_cross = _make_bank("T2", date(2026, 8, 2), "CLG CR-123456-TUNGABHADRA BUILDERS L", 50000, direction="in", ref="123456", order=2)

    tracker = reconcile_tally_to_bank([v1, v2, v3], [b_comb, b_cross], parties)
    pairs = {(d.tally_voucher_no, d.bank_txn_id) for d in tracker.decisions}
    assert pairs == {("RCT-1", "T1"), ("RCT-2", "T1"), ("RCT-3", "T2")}


def test_journal_bank_charges_and_unbooked_exclusion() -> None:
    jnl = _make_voucher("JNL-1", date(2026, 7, 31), "Journal", "Bank Charges", 4720)
    b1 = _make_bank("B1", date(2026, 7, 3), "RTGS CHGS INCL GST 1", 2950, direction="out", order=1)
    b2 = _make_bank("B2", date(2026, 7, 31), "SMS ALERT CHGS JUL26", 1770, direction="out", order=2)
    b_unbooked = _make_bank("B3", date(2026, 7, 17), "ECS RTN CHGS INCL GST 17JUL26", 59000, direction="out", order=3)

    tracker = reconcile_tally_to_bank([jnl], [b1, b2, b_unbooked], [])
    linked_banks = {d.bank_txn_id for d in tracker.decisions}
    assert linked_banks == {"B1", "B2"}
    assert tracker.is_bank_free("B3") is True


def test_amount_discrepancy_and_duplicate_safeguard() -> None:
    parties = [Party(party_id="V1", party_name="Deccan Paints & Coatings", party_type="vendor")]
    v_err = _make_voucher("PMT-1", date(2026, 7, 17), "Payment", "Deccan Paints", 10568666, party_id="V1")
    b_err = _make_bank("B1", date(2026, 7, 17), "NEFT DR-UTIB01-DECCAN PAINTS AND COAT", 10566866, direction="out", order=1)

    v_orig = _make_voucher("PMT-2", date(2026, 7, 7), "Payment", "Deccan Paints", 50000, party_id="V1")
    v_dup = _make_voucher("PMT-3", date(2026, 7, 7), "Payment", "Deccan Paints", 50000, party_id="V1")
    b_single = _make_bank("B2", date(2026, 7, 7), "NEFT DR-UTIB01-DECCAN PAINTS AND COAT", 50000, direction="out", order=2)

    tracker = reconcile_tally_to_bank([v_err, v_orig, v_dup], [b_err, b_single], parties)
    pairs = {(d.tally_voucher_no, d.bank_txn_id) for d in tracker.decisions}
    assert ("PMT-1", "B1") in pairs
    assert ("PMT-2", "B2") in pairs
    assert all(d.tally_voucher_no != "PMT-3" for d in tracker.decisions)


def test_synthetic_two_stage_pipeline_and_rerun_determinism(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    ing = run_ingestion(synthetic_input_dir, out)
    r1 = run_full_reconciliation(out, db_path=ing.db_path)
    assert r1.sap_tally_links == 2
    assert r1.tally_bank_links == 3  # RCT-0001->T0001, PMT-0001->T0002, JNL-0001->T0003

    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as session:
            links1 = [
                (l.match_id, l.left_source, l.left_id, l.right_source, l.right_id, l.match_type, l.confidence, l.reason)
                for l in session.scalars(select(ReconciliationLink).order_by(ReconciliationLink.id)).all()
            ]
    finally:
        engine.dispose()

    r2 = run_full_reconciliation(out, db_path=ing.db_path)
    assert r2.total_links == r1.total_links

    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as session:
            links2 = [
                (l.match_id, l.left_source, l.left_id, l.right_source, l.right_id, l.match_type, l.confidence, l.reason)
                for l in session.scalars(select(ReconciliationLink).order_by(ReconciliationLink.id)).all()
            ]
    finally:
        engine.dispose()
    assert links1 == links2


@pytest.mark.skipif(
    not (COMPANY_DATA_DIR.exists() and JULY_MATCHES_CSV.exists()),
    reason="Company dataset or July answer key not present",
)
def test_full_dataset_july_combined_evaluation_and_determinism(tmp_path: Path) -> None:
    tracked_files = sorted(p for p in COMPANY_DATA_DIR.rglob("*") if p.is_file())
    before_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}

    out = tmp_path / "full_out"
    ing = run_ingestion(COMPANY_DATA_DIR, out)
    r1 = run_full_reconciliation(out, db_path=ing.db_path)
    r2 = run_full_reconciliation(out, db_path=ing.db_path)
    assert r1.total_links == r2.total_links
    assert r1.sap_tally_links == r2.sap_tally_links
    assert r1.tally_bank_links == r2.tally_bank_links

    with JULY_MATCHES_CSV.open("r", encoding="utf-8-sig") as f:
        expected_all = {
            (row["left_source"], row["left_id"], row["right_source"], row["right_id"])
            for row in csv.DictReader(f)
        }

    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as session:
            vouchers = {v.voucher_no: v for v in session.scalars(select(TallyVoucher)).all()}
            banks = {b.txn_id: b for b in session.scalars(select(BankTransaction)).all()}
            links = list(session.scalars(select(ReconciliationLink)).all())

            j_start, j_end = date(2026, 7, 1), date(2026, 7, 31)
            pred_july = set()
            for ln in links:
                if ln.match_type == "review":
                    continue
                if ln.left_source == "sap" and j_start <= vouchers[ln.right_id].voucher_date <= j_end:
                    pred_july.add((ln.left_source, ln.left_id, ln.right_source, ln.right_id))
                elif ln.left_source == "tally" and (
                    j_start <= vouchers[ln.left_id].voucher_date <= j_end
                    or j_start <= banks[ln.right_id].txn_date <= j_end
                ):
                    pred_july.add((ln.left_source, ln.left_id, ln.right_source, ln.right_id))

            assert pred_july == expected_all
    finally:
        engine.dispose()

    after_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked_files}
    assert before_hashes == after_hashes
