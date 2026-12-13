"""Deterministic Journal-to-Bank reconciliation (bank charges and FD interest)."""

from __future__ import annotations

from itertools import combinations

from mini_mis.database.models import BankTransaction, TallyVoucher
from mini_mis.reconciliation.bank_allocations import BankCapacityTracker
from mini_mis.reconciliation.bank_candidates import BankCandidateIndex, bank_direction, tally_direction


def reconcile_journals(
    vouchers: list[TallyVoucher],
    bank_txns: list[BankTransaction],
    bank_index: BankCandidateIndex,
    tracker: BankCapacityTracker,
) -> None:
    """Match Tally Journal vouchers to monthly bank charges and FD interest lines."""
    journals = [
        v
        for v in sorted(vouchers, key=lambda x: (x.voucher_date, x.voucher_no))
        if v.voucher_type == "Journal" and tracker.is_voucher_free(v.voucher_no)
    ]

    for jnl in journals:
        j_dir = tally_direction(jnl)
        j_ym = (jnl.voucher_date.year, jnl.voucher_date.month)
        j_amt = jnl.amount_paise

        if j_dir == "in":
            # Interest on FD
            interest_lines = [
                b
                for b in bank_txns
                if tracker.is_bank_free(b.txn_id)
                and bank_direction(b) == "in"
                and (b.txn_date.year, b.txn_date.month) == j_ym
                and bank_index.parsed[b.txn_id].is_interest
            ]
            if interest_lines and sum(b.amount_paise for b in interest_lines) == j_amt:
                for b in interest_lines:
                    tracker.record_confirmed_link(
                        tally_voucher_no=jnl.voucher_no,
                        bank_txn_id=b.txn_id,
                        voucher_alloc_paise=b.amount_paise,
                        bank_alloc_paise=b.amount_paise,
                        voucher_total_paise=j_amt,
                        bank_total_paise=b.amount_paise,
                        match_type="exact",
                        confidence=1.0,
                        reason="Monthly journal books FD sweep interest",
                        pass_name="pass1_journal_interest",
                    )
            continue

        # Bank Charges (out)
        charge_lines = [
            b
            for b in bank_txns
            if tracker.is_bank_free(b.txn_id)
            and bank_direction(b) == "out"
            and (b.txn_date.year, b.txn_date.month) == j_ym
            and bank_index.parsed[b.txn_id].is_bank_charge
        ]
        if not charge_lines:
            continue

        selected: list[BankTransaction] | None = None
        if sum(b.amount_paise for b in charge_lines) == j_amt:
            selected = charge_lines
        else:
            regular = [
                b for b in charge_lines if bank_index.parsed[b.txn_id].is_regular_bank_charge
            ]
            if regular and sum(b.amount_paise for b in regular) == j_amt:
                selected = regular
            else:
                # Fallback: check if removing 1 or 2 special non-regular charge lines yields unique exact sum
                special = [
                    b for b in charge_lines if not bank_index.parsed[b.txn_id].is_regular_bank_charge
                ]
                total_all = sum(b.amount_paise for b in charge_lines)
                diff = total_all - j_amt
                if diff > 0 and special:
                    matching_drops: list[set[str]] = []
                    for k in range(1, min(3, len(special)) + 1):
                        for drop_combo in combinations(special, k):
                            if sum(b.amount_paise for b in drop_combo) == diff:
                                matching_drops.append({b.txn_id for b in drop_combo})
                    if len(matching_drops) == 1:
                        drop_ids = matching_drops[0]
                        selected = [b for b in charge_lines if b.txn_id not in drop_ids]

        if selected is not None:
            for b in selected:
                tracker.record_confirmed_link(
                    tally_voucher_no=jnl.voucher_no,
                    bank_txn_id=b.txn_id,
                    voucher_alloc_paise=b.amount_paise,
                    bank_alloc_paise=b.amount_paise,
                    voucher_total_paise=j_amt,
                    bank_total_paise=b.amount_paise,
                    match_type="exact",
                    confidence=1.0,
                    reason="Monthly journal books this bank charge",
                    pass_name="pass1_journal_charges",
                )
