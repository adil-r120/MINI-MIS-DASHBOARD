"""Monthly MIS calculator producing exact paise and rupee-serialized summaries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from mini_mis.config import paise_to_rupees
from mini_mis.database.models import (
    BankTransaction,
    OpeningBalance,
    Party,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.mis.cash_flow import calculate_cash_flow_and_closing_balance_paise
from mini_mis.mis.outstanding import calculate_outstanding_paise
from mini_mis.mis.periods import ReportingPeriod, detect_reporting_periods
from mini_mis.mis.revenue_expenses import calculate_revenue_and_expenses_paise
from mini_mis.mis.unreconciled import calculate_unreconciled_bank_metrics_paise
from mini_mis.mis.vendors import VendorSpend, calculate_top_5_vendors


@dataclass(frozen=True)
class MonthlyMisEntry:
    """Calculated MIS metrics for a single reporting month (all amounts in integer paise)."""

    period: ReportingPeriod
    revenue_paise: int
    expenses_paise: int
    net_cash_flow_paise: int
    closing_bank_balance_paise: int
    receivables_outstanding_paise: int
    payables_outstanding_paise: int
    top_5_vendors: tuple[VendorSpend, ...]
    unreconciled_count: int
    unreconciled_amount_paise: int
    running_balance_ok: bool

    def to_json_dict(self) -> dict[str, object]:
        """Serialize to the exact official mis_summary.json month schema."""
        return {
            "revenue": float(paise_to_rupees(self.revenue_paise)),
            "expenses": float(paise_to_rupees(self.expenses_paise)),
            "net_cash_flow": float(paise_to_rupees(self.net_cash_flow_paise)),
            "closing_bank_balance": float(paise_to_rupees(self.closing_bank_balance_paise)),
            "receivables_outstanding": float(paise_to_rupees(self.receivables_outstanding_paise)),
            "payables_outstanding": float(paise_to_rupees(self.payables_outstanding_paise)),
            "top_5_vendors": [
                {
                    "vendor": vs.vendor,
                    "net_amount": float(paise_to_rupees(vs.net_amount_paise)),
                }
                for vs in self.top_5_vendors
            ],
            "unreconciled_count": self.unreconciled_count,
            "unreconciled_amount": float(paise_to_rupees(self.unreconciled_amount_paise)),
        }


def compute_monthly_mis(
    *,
    opening_balance: OpeningBalance | None,
    invoices: Sequence[SapInvoice],
    vouchers: Sequence[TallyVoucher],
    bank_txns: Sequence[BankTransaction],
    parties: Sequence[Party],
    links: Sequence[ReconciliationLink],
    allocations: Sequence[PaymentAllocation],
) -> list[MonthlyMisEntry]:
    """Compute monthly MIS entries across all dynamically detected reporting periods."""
    periods = detect_reporting_periods(opening_balance, bank_txns, vouchers)
    vouchers_by_no = {v.voucher_no: v for v in vouchers}
    parties_by_id = {p.party_id: p for p in parties}

    prev_closing_paise = (
        opening_balance.bank_opening_balance_paise if opening_balance is not None else 0
    )

    entries: list[MonthlyMisEntry] = []
    for period in periods:
        rev_p, exp_p = calculate_revenue_and_expenses_paise(invoices, period)
        ncf_p, close_p, bal_ok = calculate_cash_flow_and_closing_balance_paise(
            bank_txns, period, prev_closing_paise
        )
        rec_p, pay_p = calculate_outstanding_paise(
            invoices, allocations, vouchers_by_no, period.end_date
        )
        top5 = calculate_top_5_vendors(invoices, parties_by_id, period)
        unrec_cnt, unrec_amt_p = calculate_unreconciled_bank_metrics_paise(
            bank_txns, links, vouchers_by_no, period
        )

        entries.append(
            MonthlyMisEntry(
                period=period,
                revenue_paise=rev_p,
                expenses_paise=exp_p,
                net_cash_flow_paise=ncf_p,
                closing_bank_balance_paise=close_p,
                receivables_outstanding_paise=rec_p,
                payables_outstanding_paise=pay_p,
                top_5_vendors=tuple(top5),
                unreconciled_count=unrec_cnt,
                unreconciled_amount_paise=unrec_amt_p,
                running_balance_ok=bal_ok,
            )
        )
        prev_closing_paise = close_p

    return entries
