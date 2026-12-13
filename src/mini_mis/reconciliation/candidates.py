"""Candidate filtering and duplicate-voucher safeguard helpers."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from mini_mis.database.models import BankTransaction, SapInvoice, TallyVoucher
from mini_mis.reconciliation.party_resolution import normalize_party_name


@dataclass(frozen=True)
class CandidateIndex:
    """Indexed lookup structures for SAP invoices to avoid Cartesian scans."""

    by_doc_no: dict[str, SapInvoice]
    by_reference: dict[str, list[SapInvoice]]
    by_party: dict[str, list[SapInvoice]]


def build_candidate_index(invoices: list[SapInvoice]) -> CandidateIndex:
    """Index SAP invoices by document_no, normalized reference, and party_id."""
    by_doc_no: dict[str, SapInvoice] = {}
    by_reference: dict[str, list[SapInvoice]] = defaultdict(list)
    by_party: dict[str, list[SapInvoice]] = defaultdict(list)

    for inv in sorted(invoices, key=lambda x: (x.posting_date, x.document_no)):
        by_doc_no[inv.document_no] = inv
        by_reference[inv.reference.strip().upper()].append(inv)
        by_party[inv.party_id].append(inv)

    return CandidateIndex(
        by_doc_no=by_doc_no,
        by_reference=dict(by_reference),
        by_party=dict(by_party),
    )


def compatible_doc_type(voucher_type: str) -> str | None:
    """Return compatible SAP Document Type for a Tally Voucher Type."""
    if voucher_type == "Receipt":
        return "Sales"
    if voucher_type == "Payment":
        return "Purchase"
    return None


def detect_held_duplicate_vouchers(
    vouchers: list[TallyVoucher],
    bank_txns: list[BankTransaction],
) -> set[str]:
    """Identify later copy vouchers in identical (date, type, party, amount) groups
    when bank statement evidence supports fewer transactions than voucher copies.

    Does NOT delete or classify exceptions; only prevents duplicate settlement.
    """
    groups: dict[tuple[object, str, str, int], list[TallyVoucher]] = defaultdict(list)
    for v in sorted(vouchers, key=lambda x: (x.voucher_date, x.voucher_no)):
        if v.voucher_type not in ("Receipt", "Payment"):
            continue
        party_key = v.resolved_party_id or normalize_party_name(v.party_ledger)
        sig = (v.voucher_date, v.voucher_type, party_key, v.amount_paise)
        groups[sig].append(v)

    held: set[str] = set()
    for sig, grp in groups.items():
        if len(grp) <= 1:
            continue
        v_date, v_type, _, amt_paise = sig
        # Count bank transactions with matching direction, exact amount, and date within [-3, +7] days
        matching_bank_count = 0
        for b in bank_txns:
            b_amt = b.credit_paise if v_type == "Receipt" else b.debit_paise
            if b_amt != amt_paise:
                continue
            day_diff = (b.txn_date - v_date).days  # type: ignore[operator]
            if -3 <= day_diff <= 7:
                matching_bank_count += 1

        # If bank supports fewer copies than vouchers, hold back the excess later copies
        allowed = max(1, matching_bank_count) if matching_bank_count > 0 else 1
        if len(grp) > allowed:
            for extra in grp[allowed:]:
                held.add(extra.voucher_no)

    return held
