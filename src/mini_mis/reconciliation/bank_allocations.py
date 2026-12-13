"""Capacity and discrepancy tracking for Tally-to-Bank reconciliation."""

from __future__ import annotations

from dataclasses import dataclass

from mini_mis.database.models import BankTransaction, TallyVoucher


@dataclass(frozen=True)
class BankLinkDecision:
    """Represents a scored Tally-to-Bank reconciliation link prior to persistence."""

    tally_voucher_no: str
    bank_txn_id: str
    match_type: str  # 'exact' | 'fuzzy' | 'review'
    confidence: float
    reason: str
    pass_name: str
    voucher_amount_paise: int
    bank_amount_paise: int
    signed_diff_paise: int  # voucher_amount_paise - bank_amount_paise


class BankCapacityTracker:
    """Tracks unmatched Tally vouchers and Bank transaction capacity in paise."""

    def __init__(
        self,
        vouchers: dict[str, TallyVoucher],
        bank_txns: dict[str, BankTransaction],
    ) -> None:
        self.remaining_voucher: dict[str, int] = {
            vno: v.amount_paise for vno, v in vouchers.items()
        }
        self.remaining_bank: dict[str, int] = {
            tid: b.amount_paise for tid, b in bank_txns.items()
        }
        self.linked_pairs: set[tuple[str, str]] = set()
        self.decisions: list[BankLinkDecision] = []

    def is_voucher_free(self, voucher_no: str) -> bool:
        """Return True if the voucher has not yet been linked to any bank line."""
        return self.remaining_voucher.get(voucher_no, 0) > 0 and all(
            vno != voucher_no for vno, _ in self.linked_pairs
        )

    def is_bank_free(self, txn_id: str) -> bool:
        """Return True if the bank transaction has not yet been linked to any voucher."""
        return self.remaining_bank.get(txn_id, 0) > 0 and all(
            tid != txn_id for _, tid in self.linked_pairs
        )

    def record_confirmed_link(
        self,
        *,
        tally_voucher_no: str,
        bank_txn_id: str,
        voucher_alloc_paise: int,
        bank_alloc_paise: int,
        voucher_total_paise: int,
        bank_total_paise: int,
        match_type: str,
        confidence: float,
        reason: str,
        pass_name: str,
    ) -> None:
        """Record a confirmed Tally-to-Bank link and deduct allocated capacities."""
        pair = (tally_voucher_no, bank_txn_id)
        if pair in self.linked_pairs:
            raise ValueError(f"Duplicate Tally-to-Bank pair: {pair}")
        if voucher_alloc_paise > self.remaining_voucher[tally_voucher_no]:
            raise ValueError(f"Voucher {tally_voucher_no} over-allocated in Tally-to-Bank")
        if bank_alloc_paise > self.remaining_bank[bank_txn_id]:
            raise ValueError(f"Bank txn {bank_txn_id} over-allocated in Tally-to-Bank")

        self.linked_pairs.add(pair)
        self.remaining_voucher[tally_voucher_no] -= voucher_alloc_paise
        self.remaining_bank[bank_txn_id] -= bank_alloc_paise
        self.decisions.append(
            BankLinkDecision(
                tally_voucher_no=tally_voucher_no,
                bank_txn_id=bank_txn_id,
                match_type=match_type,
                confidence=confidence,
                reason=reason,
                pass_name=pass_name,
                voucher_amount_paise=voucher_total_paise,
                bank_amount_paise=bank_total_paise,
                signed_diff_paise=voucher_total_paise - bank_total_paise,
            )
        )

    def record_review_link(
        self,
        *,
        tally_voucher_no: str,
        bank_txn_id: str,
        voucher_total_paise: int,
        bank_total_paise: int,
        reason: str,
        pass_name: str,
    ) -> None:
        """Record a review-only link without consuming financial capacity."""
        self.decisions.append(
            BankLinkDecision(
                tally_voucher_no=tally_voucher_no,
                bank_txn_id=bank_txn_id,
                match_type="review",
                confidence=0.5,
                reason=reason,
                pass_name=pass_name,
                voucher_amount_paise=voucher_total_paise,
                bank_amount_paise=bank_total_paise,
                signed_diff_paise=voucher_total_paise - bank_total_paise,
            )
        )
