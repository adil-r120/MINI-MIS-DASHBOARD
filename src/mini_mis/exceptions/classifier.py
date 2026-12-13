"""Reconciliation coverage index and exception precedence resolution."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from mini_mis.database.models import (
    BankTransaction,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)

EXCEPTION_PRECEDENCE: dict[str, int] = {
    "duplicate": 1,
    "amount_mismatch": 2,
    "needs_review": 3,
    "unmatched": 4,
}


@dataclass(frozen=True)
class ExceptionCandidate:
    """Candidate exception prior to per-record precedence resolution."""

    source: str
    record_id: str
    exception_type: str
    note: str


@dataclass
class CoverageIndex:
    """Reusable reconciliation coverage lookup across SAP, Tally, and Bank."""

    invoices: dict[str, SapInvoice]
    vouchers: dict[str, TallyVoucher]
    bank_txns: dict[str, BankTransaction]
    sap_tally_links: dict[str, list[ReconciliationLink]]
    tally_sap_links: dict[str, list[ReconciliationLink]]
    tally_bank_links: dict[str, list[ReconciliationLink]]
    bank_tally_links: dict[str, list[ReconciliationLink]]
    sap_review_links: dict[str, list[ReconciliationLink]]
    tally_review_links: dict[str, list[ReconciliationLink]]
    bank_review_links: dict[str, list[ReconciliationLink]]
    allocations_by_sap: dict[str, list[PaymentAllocation]]
    allocations_by_tally: dict[str, list[PaymentAllocation]]


def build_coverage_index(
    invoices: list[SapInvoice],
    vouchers: list[TallyVoucher],
    bank_txns: list[BankTransaction],
    links: list[ReconciliationLink],
    allocations: list[PaymentAllocation],
) -> CoverageIndex:
    """Build deterministic coverage maps from persisted reconciliation outputs."""
    sap_tally: dict[str, list[ReconciliationLink]] = defaultdict(list)
    tally_sap: dict[str, list[ReconciliationLink]] = defaultdict(list)
    tally_bank: dict[str, list[ReconciliationLink]] = defaultdict(list)
    bank_tally: dict[str, list[ReconciliationLink]] = defaultdict(list)
    sap_rev: dict[str, list[ReconciliationLink]] = defaultdict(list)
    tally_rev: dict[str, list[ReconciliationLink]] = defaultdict(list)
    bank_rev: dict[str, list[ReconciliationLink]] = defaultdict(list)

    for ln in sorted(links, key=lambda x: (x.match_id, x.left_source, x.left_id, x.right_id)):
        if ln.match_type == "review":
            if ln.left_source == "sap":
                sap_rev[ln.left_id].append(ln)
                tally_rev[ln.right_id].append(ln)
            elif ln.left_source == "tally":
                tally_rev[ln.left_id].append(ln)
                bank_rev[ln.right_id].append(ln)
            continue

        if ln.left_source == "sap" and ln.right_source == "tally":
            sap_tally[ln.left_id].append(ln)
            tally_sap[ln.right_id].append(ln)
        elif ln.left_source == "tally" and ln.right_source == "bank":
            tally_bank[ln.left_id].append(ln)
            bank_tally[ln.right_id].append(ln)

    allocs_sap: dict[str, list[PaymentAllocation]] = defaultdict(list)
    allocs_tally: dict[str, list[PaymentAllocation]] = defaultdict(list)
    for a in allocations:
        allocs_sap[a.sap_document_no].append(a)
        allocs_tally[a.tally_voucher_no].append(a)

    return CoverageIndex(
        invoices={i.document_no: i for i in invoices},
        vouchers={v.voucher_no: v for v in vouchers},
        bank_txns={b.txn_id: b for b in bank_txns},
        sap_tally_links=dict(sap_tally),
        tally_sap_links=dict(tally_sap),
        tally_bank_links=dict(tally_bank),
        bank_tally_links=dict(bank_tally),
        sap_review_links=dict(sap_rev),
        tally_review_links=dict(tally_rev),
        bank_review_links=dict(bank_rev),
        allocations_by_sap=dict(allocs_sap),
        allocations_by_tally=dict(allocs_tally),
    )


def resolve_exception_precedence(
    candidates: list[ExceptionCandidate],
) -> list[ExceptionCandidate]:
    """Enforce at most one exception per (source, record_id) using deterministic precedence."""
    best_by_key: dict[tuple[str, str], ExceptionCandidate] = {}
    for cand in candidates:
        key = (cand.source, cand.record_id)
        existing = best_by_key.get(key)
        if existing is None:
            best_by_key[key] = cand
            continue
        if EXCEPTION_PRECEDENCE[cand.exception_type] < EXCEPTION_PRECEDENCE[existing.exception_type]:
            best_by_key[key] = cand

    return sorted(best_by_key.values(), key=lambda c: (c.source, c.record_id))
