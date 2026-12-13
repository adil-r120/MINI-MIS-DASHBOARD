"""Monthly unreconciled bank transaction count and amount."""

from __future__ import annotations

from collections import defaultdict
from typing import Sequence

from mini_mis.database.models import BankTransaction, ReconciliationLink, TallyVoucher
from mini_mis.mis.periods import ReportingPeriod


def calculate_unreconciled_bank_metrics_paise(
    bank_txns: Sequence[BankTransaction],
    links: Sequence[ReconciliationLink],
    vouchers_by_no: dict[str, TallyVoucher],
    period: ReportingPeriod,
) -> tuple[int, int]:
    """Return (unreconciled_count, unreconciled_amount_paise) for period.

    Official definition: Bank lines in the reporting month with no confirmed link
    to Tally vouchers dated on or before month end (sum of absolute amounts).
    """
    linked_vouchers_by_bank: dict[str, list[str]] = defaultdict(list)
    for ln in links:
        if ln.left_source == "tally" and ln.right_source == "bank" and ln.match_type != "review":
            linked_vouchers_by_bank[ln.right_id].append(ln.left_id)

    unreconciled_count = 0
    unreconciled_amount_paise = 0

    for b in bank_txns:
        if not (period.start_date <= b.txn_date <= period.end_date):
            continue
        vnos = linked_vouchers_by_bank.get(b.txn_id, ())
        has_link_by_month_end = any(
            vnos_i in vouchers_by_no and vouchers_by_no[vnos_i].voucher_date <= period.end_date
            for vnos_i in vnos
        )
        if not has_link_by_month_end:
            unreconciled_count += 1
            unreconciled_amount_paise += b.amount_paise

    return unreconciled_count, unreconciled_amount_paise
