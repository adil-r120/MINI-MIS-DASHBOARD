"""Direction normalization, date-window helpers, and indexed bank candidates."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from mini_mis.database.models import BankTransaction, TallyVoucher
from mini_mis.reconciliation.bank_reference_extraction import (
    ParsedBankDescription,
    parse_bank_description,
)

# Evidence-supported clearing window: bank txn_date - tally voucher_date in [-3, +7] days
# (covers same-day, 1-3 day RTGS/NEFT, up to 6-day cheque clearing, and cross-month clearing).
MIN_CLEARING_DAYS = -3
MAX_CLEARING_DAYS = 7
MAX_CHEQUE_CLEARING_DAYS = 10


def tally_direction(voucher: TallyVoucher) -> str:
    """Normalize Tally Debit/Credit to 'in' (money in) or 'out' (money out)."""
    return "in" if voucher.debit_paise is not None else "out"


def bank_direction(txn: BankTransaction) -> str:
    """Normalize Bank Credit/Debit to 'in' (money in) or 'out' (money out)."""
    return "in" if txn.credit_paise is not None else "out"


def operating_category_for_tally(party_ledger: str, narration: str) -> str | None:
    """Classify non-SAP Tally operating vouchers into general categories."""
    text = f"{party_ledger} {narration}".lower()
    if "rent" in text:
        return "rent"
    if "tds" in text:
        return "tds"
    if "loan" in text or "emi" in text:
        return "loan"
    if "pf" in text or "esi" in text:
        return "pf_esi"
    if "gst" in text:
        return "gst"
    if "salar" in text:
        return "salary"
    return None


@dataclass(frozen=True)
class BankCandidateIndex:
    """Indexed lookup structures for bank transactions."""

    parsed: dict[str, ParsedBankDescription]
    by_direction_amount: dict[tuple[str, int], list[BankTransaction]]
    by_cheque: dict[str, list[BankTransaction]]


def build_bank_candidate_index(bank_txns: list[BankTransaction]) -> BankCandidateIndex:
    """Index bank transactions by (direction, amount_paise) and cheque number."""
    parsed: dict[str, ParsedBankDescription] = {}
    by_direction_amount: dict[tuple[str, int], list[BankTransaction]] = defaultdict(list)
    by_cheque: dict[str, list[BankTransaction]] = defaultdict(list)

    for b in sorted(bank_txns, key=lambda x: (x.txn_date, x.source_row_order)):
        p = parse_bank_description(b.description, b.ref_cheque_no)
        parsed[b.txn_id] = p
        by_direction_amount[(bank_direction(b), b.amount_paise)].append(b)
        if p.cheque_no:
            by_cheque[p.cheque_no].append(b)

    return BankCandidateIndex(
        parsed=parsed,
        by_direction_amount=dict(by_direction_amount),
        by_cheque=dict(by_cheque),
    )


def within_clearing_window(
    voucher: TallyVoucher,
    txn: BankTransaction,
    *,
    min_days: int = MIN_CLEARING_DAYS,
    max_days: int = MAX_CLEARING_DAYS,
) -> bool:
    """Return True if bank txn_date falls within the clearing window of voucher_date."""
    diff = (txn.txn_date - voucher.voucher_date).days
    return min_days <= diff <= max_days
