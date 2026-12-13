"""Reportable Tally-to-Bank amount mismatch exception detection."""

from __future__ import annotations

from mini_mis.config import paise_to_rupees
from mini_mis.exceptions.classifier import CoverageIndex, ExceptionCandidate


def detect_amount_mismatches(coverage: CoverageIndex) -> list[ExceptionCandidate]:
    """Flag 1-to-1 Tally-to-Bank links where voucher and bank amounts differ."""
    results: list[ExceptionCandidate] = []

    for vno, links in sorted(coverage.tally_bank_links.items()):
        # Only evaluate 1-to-1 links (1 voucher -> 1 bank line, and that bank line has 1 voucher)
        if len(links) != 1:
            continue
        ln = links[0]
        bank_links = coverage.bank_tally_links.get(ln.right_id, [])
        if len(bank_links) != 1:
            continue

        voucher = coverage.vouchers[vno]
        bank_txn = coverage.bank_txns[ln.right_id]
        if voucher.amount_paise == bank_txn.amount_paise:
            continue

        v_amt = paise_to_rupees(voucher.amount_paise)
        b_amt = paise_to_rupees(bank_txn.amount_paise)
        diff = paise_to_rupees(abs(voucher.amount_paise - bank_txn.amount_paise))

        if voucher.voucher_type == "Receipt" and bank_txn.amount_paise < voucher.amount_paise:
            note = (
                f"Bank credit ({bank_txn.txn_id}) is Rs {diff:.2f} less than the voucher "
                f"({v_amt:.2f} vs {b_amt:.2f}): possible bank charges deducted"
            )
        else:
            note = (
                f"Voucher says {v_amt:.2f}, bank ({bank_txn.txn_id}) settled {b_amt:.2f} "
                f"(diff Rs {diff:.2f})"
            )

        results.append(
            ExceptionCandidate(
                source="tally",
                record_id=vno,
                exception_type="amount_mismatch",
                note=note,
            )
        )

    return results
