"""Month-end cutoff receivables and payables outstanding calculations."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from typing import Sequence

from mini_mis.database.models import PaymentAllocation, SapInvoice, TallyVoucher
from mini_mis.reconciliation.reference_extraction import extract_references
from mini_mis.reconciliation.tds import match_settlement_amount


def is_invoice_settled_as_of(
    invoice: SapInvoice,
    eligible_allocs: Sequence[PaymentAllocation],
    vouchers_by_no: dict[str, TallyVoucher],
) -> bool:
    """Return True if invoice is fully settled (net of supported TDS) by eligible allocations."""
    if not eligible_allocs:
        return False

    total_cash = sum(a.allocated_cash_paise for a in eligible_allocs)
    total_settled_gross = sum(a.settled_gross_paise for a in eligible_allocs)

    if total_settled_gross >= invoice.gross_amount_paise:
        return True

    tds_check = match_settlement_amount(
        document_type=invoice.document_type,
        net_amount_paise=invoice.net_amount_paise,
        gross_amount_paise=invoice.gross_amount_paise,
        cash_amount_paise=total_cash,
    )
    if tds_check.matched:
        return True

    # Handle confirmed non-partial settlement with minor Tally-vs-Bank typo (e.g. <= INR 100)
    if len(eligible_allocs) == 1:
        v = vouchers_by_no.get(eligible_allocs[0].tally_voucher_no)
        if v is not None and not extract_references(v.narration).has_partial_indicator:
            if abs(invoice.gross_amount_paise - total_cash) <= 10000:
                return True

    return False


def calculate_outstanding_paise(
    invoices: Sequence[SapInvoice],
    allocations: Sequence[PaymentAllocation],
    vouchers_by_no: dict[str, TallyVoucher],
    cutoff_date: date,
) -> tuple[int, int]:
    """Return (receivables_outstanding_paise, payables_outstanding_paise) as of cutoff_date.

    Per company README: an invoice is 'fully received' or 'fully paid' when its whole
    amount, net of TDS, is covered by Tally vouchers dated on or before month end.
    Until then, it counts at its full gross amount.
    """
    allocs_by_sap: dict[str, list[PaymentAllocation]] = defaultdict(list)
    for alloc in allocations:
        v = vouchers_by_no.get(alloc.tally_voucher_no)
        if v is not None and v.voucher_date <= cutoff_date:
            allocs_by_sap[alloc.sap_document_no].append(alloc)

    receivables_paise = 0
    payables_paise = 0

    for inv in invoices:
        if inv.posting_date > cutoff_date:
            continue
        eligible = allocs_by_sap.get(inv.document_no, ())
        if is_invoice_settled_as_of(inv, eligible, vouchers_by_no):
            continue
        if inv.document_type == "Sales":
            receivables_paise += inv.gross_amount_paise
        elif inv.document_type == "Purchase":
            payables_paise += inv.gross_amount_paise

    return receivables_paise, payables_paise
