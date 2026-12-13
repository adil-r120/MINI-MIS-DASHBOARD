"""Unmatched record detection for Bank transactions and Tally vouchers."""

from __future__ import annotations

from mini_mis.config import paise_to_rupees
from mini_mis.exceptions.classifier import CoverageIndex, ExceptionCandidate
from mini_mis.reconciliation.bank_candidates import bank_direction
from mini_mis.reconciliation.bank_reference_extraction import parse_bank_description


def detect_unmatched_exceptions(
    coverage: CoverageIndex,
    *,
    already_flagged: set[tuple[str, str]],
) -> list[ExceptionCandidate]:
    """Flag bank lines and Tally vouchers with no confirmed bank reconciliation."""
    results: list[ExceptionCandidate] = []

    # 1. Bank transactions without confirmed Tally link
    for tid, b in sorted(coverage.bank_txns.items(), key=lambda x: x[1].source_row_order):
        if coverage.bank_tally_links.get(tid) or ("bank", tid) in already_flagged:
            continue
        parsed = parse_bank_description(b.description, b.ref_cheque_no)
        amt = paise_to_rupees(b.amount_paise)
        if parsed.is_bank_charge:
            note = f"Bank charge not booked in Tally ({b.description}, Rs {amt:.2f})"
        elif parsed.is_interest:
            note = f"Bank interest not booked in Tally ({b.description}, Rs {amt:.2f})"
        else:
            side = "credit" if bank_direction(b) == "in" else "debit"
            note = f"Unmatched bank {side} of Rs {amt:.2f} ({b.description})"
        results.append(
            ExceptionCandidate(
                source="bank",
                record_id=tid,
                exception_type="unmatched",
                note=note,
            )
        )

    # 2. Tally vouchers without confirmed Bank link (excluding duplicates & needs_review)
    for vno, v in sorted(coverage.vouchers.items(), key=lambda x: (x[1].voucher_date, x[0])):
        if coverage.tally_bank_links.get(vno) or ("tally", vno) in already_flagged:
            continue
        amt = paise_to_rupees(v.amount_paise)
        results.append(
            ExceptionCandidate(
                source="tally",
                record_id=vno,
                exception_type="unmatched",
                note=f"Tally {v.voucher_type} of Rs {amt:.2f} ({v.party_ledger}) has no matching bank line",
            )
        )

    # Note: Unpaid or partially paid SAP invoices are NOT exceptions per company conventions.
    return results
