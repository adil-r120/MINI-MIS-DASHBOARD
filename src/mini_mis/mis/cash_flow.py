"""Monthly net cash flow and closing bank balance calculations."""

from __future__ import annotations

from typing import Sequence

from mini_mis.database.models import BankTransaction
from mini_mis.mis.periods import ReportingPeriod


def calculate_cash_flow_and_closing_balance_paise(
    bank_txns: Sequence[BankTransaction],
    period: ReportingPeriod,
    prev_closing_balance_paise: int,
) -> tuple[int, int, bool]:
    """Return (net_cash_flow_paise, closing_bank_balance_paise, running_balance_ok).

    Net cash flow = sum(Credit) - sum(Debit) within the period.
    Closing bank balance = Balance on the final bank line of the period
    (ordered by txn_date, source_row_order).
    If a period has no bank transactions, closing balance carries forward prev_closing_balance_paise.
    """
    month_txns = sorted(
        (b for b in bank_txns if period.start_date <= b.txn_date <= period.end_date),
        key=lambda b: (b.txn_date, b.source_row_order),
    )

    credits_paise = sum(b.credit_paise or 0 for b in month_txns)
    debits_paise = sum(b.debit_paise or 0 for b in month_txns)
    net_cash_flow_paise = credits_paise - debits_paise

    if not month_txns:
        return 0, prev_closing_balance_paise, True

    closing_paise = month_txns[-1].balance_paise
    expected_closing_paise = prev_closing_balance_paise + net_cash_flow_paise
    return net_cash_flow_paise, closing_paise, (closing_paise == expected_closing_paise)
