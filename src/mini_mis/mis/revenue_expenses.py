"""Monthly revenue and expenses calculation (SAP Net Amount before GST)."""

from __future__ import annotations

from typing import Sequence

from mini_mis.database.models import SapInvoice
from mini_mis.mis.periods import ReportingPeriod


def calculate_revenue_and_expenses_paise(
    invoices: Sequence[SapInvoice],
    period: ReportingPeriod,
) -> tuple[int, int]:
    """Return (revenue_paise, expenses_paise) for SAP invoices posted in period.

    Revenue = sum of Net Amount of Sales invoices posted in period.
    Expenses = sum of Net Amount of Purchase invoices posted in period.
    """
    revenue_paise = 0
    expenses_paise = 0
    for inv in invoices:
        if not (period.start_date <= inv.posting_date <= period.end_date):
            continue
        if inv.document_type == "Sales":
            revenue_paise += inv.net_amount_paise
        elif inv.document_type == "Purchase":
            expenses_paise += inv.net_amount_paise
    return revenue_paise, expenses_paise
