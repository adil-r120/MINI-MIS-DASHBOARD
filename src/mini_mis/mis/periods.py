"""Dynamic reporting-period detection from opening balance and transaction dates."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from typing import Sequence

from mini_mis.database.models import BankTransaction, OpeningBalance, TallyVoucher


@dataclass(frozen=True)
class ReportingPeriod:
    """Represents one calendar reporting month (YYYY-MM)."""

    year: int
    month: int
    start_date: date
    end_date: date

    @property
    def key(self) -> str:
        """Return YYYY-MM key."""
        return f"{self.year:04d}-{self.month:02d}"


def make_period(year: int, month: int) -> ReportingPeriod:
    """Build a ReportingPeriod with exact month start and end dates."""
    last_day = calendar.monthrange(year, month)[1]
    return ReportingPeriod(
        year=year,
        month=month,
        start_date=date(year, month, 1),
        end_date=date(year, month, last_day),
    )


def detect_reporting_periods(
    opening_balance: OpeningBalance | None,
    bank_txns: Sequence[BankTransaction],
    vouchers: Sequence[TallyVoucher],
) -> list[ReportingPeriod]:
    """Dynamically determine reporting months >= opening balance month.

    Pre-opening SAP invoices are opening outstanding items and do not create
    prior reporting months.
    """
    min_ym: tuple[int, int] | None = (
        (opening_balance.as_of_date.year, opening_balance.as_of_date.month)
        if opening_balance is not None
        else None
    )

    months: set[tuple[int, int]] = set()
    for b in bank_txns:
        ym = (b.txn_date.year, b.txn_date.month)
        if min_ym is None or ym >= min_ym:
            months.add(ym)
    for v in vouchers:
        ym = (v.voucher_date.year, v.voucher_date.month)
        if min_ym is None or ym >= min_ym:
            months.add(ym)

    return [make_period(y, m) for y, m in sorted(months)]
