"""Multi-pass deterministic Tally-to-Bank reconciliation engine."""

from __future__ import annotations

from itertools import combinations

from mini_mis.database.models import BankTransaction, Party, TallyVoucher
from mini_mis.reconciliation.bank_allocations import BankCapacityTracker
from mini_mis.reconciliation.bank_candidates import (
    MAX_CHEQUE_CLEARING_DAYS,
    MIN_CLEARING_DAYS,
    bank_direction,
    build_bank_candidate_index,
    operating_category_for_tally,
    tally_direction,
    within_clearing_window,
)
from mini_mis.reconciliation.bank_party_resolution import (
    compute_truncated_party_similarity,
    resolve_party_for_bank_line,
)
from mini_mis.reconciliation.bank_reference_extraction import extract_cheque_from_narration
from mini_mis.reconciliation.candidates import detect_held_duplicate_vouchers
from mini_mis.reconciliation.journal_matching import reconcile_journals
from mini_mis.reconciliation.party_resolution import compute_party_similarity
from mini_mis.reconciliation.reference_extraction import extract_references


def _is_digit_transposition(a_paise: int, b_paise: int) -> bool:
    """Return True if two amounts differ by a digit transposition (e.g., 105686.66 vs 105668.66)."""
    if a_paise == b_paise:
        return False
    sa = sorted(str(a_paise))
    sb = sorted(str(b_paise))
    return sa == sb and abs(a_paise - b_paise) <= 50000


def _party_compatible(
    voucher: TallyVoucher,
    txn: BankTransaction,
    bank_party_id: str | None,
    bank_party_segment: str | None,
    parties_by_id: dict[str, Party],
) -> tuple[bool, float]:
    """Check whether Tally voucher and Bank line have compatible party evidence."""
    if voucher.resolved_party_id and bank_party_id:
        if voucher.resolved_party_id == bank_party_id:
            return True, 1.0
        return False, 0.0

    if not bank_party_segment:
        return False, 0.0

    sim_ledger = compute_truncated_party_similarity(bank_party_segment, voucher.party_ledger)
    if voucher.resolved_party_id and voucher.resolved_party_id in parties_by_id:
        sap_name = parties_by_id[voucher.resolved_party_id].party_name
        sim_sap = compute_truncated_party_similarity(bank_party_segment, sap_name)
        sim = max(sim_ledger, sim_sap)
    else:
        sim = sim_ledger
    return sim >= 0.72, sim


def reconcile_tally_to_bank(
    vouchers: list[TallyVoucher],
    bank_txns: list[BankTransaction],
    parties: list[Party],
) -> BankCapacityTracker:
    """Execute deterministic multi-pass Tally-to-Bank reconciliation."""
    vouchers_sorted = sorted(vouchers, key=lambda v: (v.voucher_date, v.voucher_no))
    bank_sorted = sorted(bank_txns, key=lambda b: (b.txn_date, b.source_row_order))

    vouchers_by_id = {v.voucher_no: v for v in vouchers_sorted}
    bank_by_id = {b.txn_id: b for b in bank_sorted}
    parties_by_id = {p.party_id: p for p in parties}

    bank_index = build_bank_candidate_index(bank_sorted)
    for b in bank_sorted:
        p = bank_index.parsed[b.txn_id]
        if p.party_segment and b.resolved_party_id is None:
            res = resolve_party_for_bank_line(p.party_segment, bank_direction(b), parties)
            if res.party_id is not None:
                b.resolved_party_id = res.party_id

    held_duplicates = detect_held_duplicate_vouchers(vouchers_sorted, bank_sorted)
    tracker = BankCapacityTracker(vouchers_by_id, bank_by_id)

    def free_vouchers() -> list[TallyVoucher]:
        return [
            v
            for v in vouchers_sorted
            if v.voucher_type in ("Receipt", "Payment")
            and v.voucher_no not in held_duplicates
            and tracker.is_voucher_free(v.voucher_no)
        ]

    # Pass 1: Journals (Bank Charges and FD Interest)
    reconcile_journals(vouchers_sorted, bank_sorted, bank_index, tracker)

    # Pass 2: Exact amount + Cheque No or exact Invoice Reference + compatible direction/window
    for v in free_vouchers():
        v_dir = tally_direction(v)
        v_amt = v.amount_paise
        chq = extract_cheque_from_narration(v.narration)
        v_refs = set(extract_references(v.narration).exact_refs)

        candidates: list[BankTransaction] = []
        if chq:
            for b in bank_index.by_cheque.get(chq, []):
                if (
                    tracker.is_bank_free(b.txn_id)
                    and bank_direction(b) == v_dir
                    and b.amount_paise == v_amt
                    and within_clearing_window(v, b, min_days=MIN_CLEARING_DAYS, max_days=MAX_CHEQUE_CLEARING_DAYS)
                ):
                    candidates.append(b)
        elif v_refs:
            for b in bank_index.by_direction_amount.get((v_dir, v_amt), []):
                if not tracker.is_bank_free(b.txn_id):
                    continue
                if not within_clearing_window(v, b):
                    continue
                b_refs = set(bank_index.parsed[b.txn_id].invoice_refs)
                if v_refs & b_refs:
                    candidates.append(b)

        if len(candidates) == 1:
            b = candidates[0]
            tracker.record_confirmed_link(
                tally_voucher_no=v.voucher_no,
                bank_txn_id=b.txn_id,
                voucher_alloc_paise=v_amt,
                bank_alloc_paise=b.amount_paise,
                voucher_total_paise=v_amt,
                bank_total_paise=b.amount_paise,
                match_type="exact",
                confidence=1.0,
                reason="Same amount, party and date window",
                pass_name="pass2_ref_or_cheque",
            )

    # Pass 3: Exact amount + strong party identity + clearing window
    for v in free_vouchers():
        v_dir = tally_direction(v)
        v_amt = v.amount_paise
        matches: list[tuple[int, BankTransaction]] = []
        for b in bank_index.by_direction_amount.get((v_dir, v_amt), []):
            if not tracker.is_bank_free(b.txn_id):
                continue
            if not within_clearing_window(v, b):
                continue
            bp = bank_index.parsed[b.txn_id]
            compat, _ = _party_compatible(v, b, b.resolved_party_id, bp.party_segment, parties_by_id)
            if compat:
                matches.append((abs((b.txn_date - v.voucher_date).days), b))

        if not matches:
            continue
        matches.sort(key=lambda x: (x[0], x[1].source_row_order))
        best_dist = matches[0][0]
        tied = [b for d, b in matches if d == best_dist]
        if len(tied) == 1:
            b = tied[0]
            tracker.record_confirmed_link(
                tally_voucher_no=v.voucher_no,
                bank_txn_id=b.txn_id,
                voucher_alloc_paise=v_amt,
                bank_alloc_paise=b.amount_paise,
                voucher_total_paise=v_amt,
                bank_total_paise=b.amount_paise,
                match_type="exact",
                confidence=1.0,
                reason="Same amount, party and date window",
                pass_name="pass3_exact_party_amount",
            )

    # Pass 4: Operating transactions (non-SAP: rent, tds, loan, pf_esi, gst, salary)
    for v in free_vouchers():
        op_cat = operating_category_for_tally(v.party_ledger, v.narration)
        if not op_cat:
            continue
        v_dir = tally_direction(v)
        v_amt = v.amount_paise
        op_matches = [
            b
            for b in bank_index.by_direction_amount.get((v_dir, v_amt), [])
            if tracker.is_bank_free(b.txn_id)
            and within_clearing_window(v, b)
            and bank_index.parsed[b.txn_id].operating_category == op_cat
        ]
        if len(op_matches) == 1:
            b = op_matches[0]
            tracker.record_confirmed_link(
                tally_voucher_no=v.voucher_no,
                bank_txn_id=b.txn_id,
                voucher_alloc_paise=v_amt,
                bank_alloc_paise=b.amount_paise,
                voucher_total_paise=v_amt,
                bank_total_paise=b.amount_paise,
                match_type="exact",
                confidence=1.0,
                reason="Same amount, party and date window",
                pass_name="pass4_operating",
            )

    # Pass 5: Fuzzy party fallback for remaining exact-amount pairs in window
    for v in free_vouchers():
        v_dir = tally_direction(v)
        v_amt = v.amount_paise
        fuzzy_cands: list[tuple[float, int, BankTransaction]] = []
        for b in bank_index.by_direction_amount.get((v_dir, v_amt), []):
            if not tracker.is_bank_free(b.txn_id) or not within_clearing_window(v, b):
                continue
            bp = bank_index.parsed[b.txn_id]
            if not bp.party_segment:
                continue
            sim = compute_party_similarity(v.party_ledger, bp.party_segment)
            if sim >= 0.65:
                fuzzy_cands.append((sim, abs((b.txn_date - v.voucher_date).days), b))
        if len(fuzzy_cands) == 1:
            _, _, b = fuzzy_cands[0]
            tracker.record_confirmed_link(
                tally_voucher_no=v.voucher_no,
                bank_txn_id=b.txn_id,
                voucher_alloc_paise=v_amt,
                bank_alloc_paise=b.amount_paise,
                voucher_total_paise=v_amt,
                bank_total_paise=b.amount_paise,
                match_type="exact",
                confidence=1.0,
                reason="Same amount, party and date window",
                pass_name="pass5_fuzzy_party_exact_amt",
            )

    # Pass 6: Combined bank transactions (Many Tally vouchers -> 1 Bank line)
    for b in bank_sorted:
        if not tracker.is_bank_free(b.txn_id):
            continue
        bp = bank_index.parsed[b.txn_id]
        if bp.is_bank_charge or bp.is_interest:
            continue
        b_dir = bank_direction(b)
        b_amt = b.amount_paise
        pool = [
            v
            for v in free_vouchers()
            if tally_direction(v) == b_dir
            and within_clearing_window(v, b)
            and _party_compatible(v, b, b.resolved_party_id, bp.party_segment, parties_by_id)[0]
        ]
        if len(pool) < 2 or len(pool) > 12:
            continue

        valid_combos: list[tuple[TallyVoucher, ...]] = []
        for k in range(2, min(5, len(pool)) + 1):
            for combo in combinations(pool, k):
                if sum(v.amount_paise for v in combo) == b_amt:
                    valid_combos.append(combo)
                    if len(valid_combos) > 1:
                        break
            if len(valid_combos) > 1:
                break

        if len(valid_combos) == 1:
            for v in valid_combos[0]:
                tracker.record_confirmed_link(
                    tally_voucher_no=v.voucher_no,
                    bank_txn_id=b.txn_id,
                    voucher_alloc_paise=v.amount_paise,
                    bank_alloc_paise=v.amount_paise,
                    voucher_total_paise=v.amount_paise,
                    bank_total_paise=b_amt,
                    match_type="fuzzy",
                    confidence=0.8,
                    reason="One bank line for several vouchers",
                    pass_name="pass6_combined_bank",
                )

    # Pass 7: Split bank transactions (1 Tally voucher -> Multiple Bank lines)
    for v in free_vouchers():
        v_dir = tally_direction(v)
        v_amt = v.amount_paise
        b_pool = [
            b
            for b in bank_sorted
            if tracker.is_bank_free(b.txn_id)
            and bank_direction(b) == v_dir
            and within_clearing_window(v, b)
            and _party_compatible(
                v,
                b,
                b.resolved_party_id,
                bank_index.parsed[b.txn_id].party_segment,
                parties_by_id,
            )[0]
        ]
        if len(b_pool) < 2 or len(b_pool) > 10:
            continue

        valid_b_combos: list[tuple[BankTransaction, ...]] = []
        for k in range(2, min(4, len(b_pool)) + 1):
            for combo in combinations(b_pool, k):
                if sum(b.amount_paise for b in combo) == v_amt:
                    valid_b_combos.append(combo)
                    if len(valid_b_combos) > 1:
                        break
            if len(valid_b_combos) > 1:
                break

        if len(valid_b_combos) == 1:
            for b in valid_b_combos[0]:
                tracker.record_confirmed_link(
                    tally_voucher_no=v.voucher_no,
                    bank_txn_id=b.txn_id,
                    voucher_alloc_paise=b.amount_paise,
                    bank_alloc_paise=b.amount_paise,
                    voucher_total_paise=v_amt,
                    bank_total_paise=b.amount_paise,
                    match_type="fuzzy",
                    confidence=0.8,
                    reason="Multiple bank lines for one voucher",
                    pass_name="pass7_split_bank",
                )

    # Pass 8: Evidence-supported amount discrepancies (bank charge deduction or digit transposition)
    for v in free_vouchers():
        v_dir = tally_direction(v)
        v_amt = v.amount_paise
        disc_cands: list[tuple[int, BankTransaction]] = []
        for b in bank_sorted:
            if not tracker.is_bank_free(b.txn_id) or bank_direction(b) != v_dir:
                continue
            day_diff = (b.txn_date - v.voucher_date).days
            if not (0 <= day_diff <= 3):
                continue
            bp = bank_index.parsed[b.txn_id]
            compat, _ = _party_compatible(v, b, b.resolved_party_id, bp.party_segment, parties_by_id)
            if not compat:
                continue
            abs_diff = abs(v_amt - b.amount_paise)
            # Small bank charge deduction (<= INR 100) or digit transposition (<= INR 500)
            if (0 < abs_diff <= 10000) or _is_digit_transposition(v_amt, b.amount_paise):
                disc_cands.append((abs_diff, b))

        if len(disc_cands) == 1:
            _, b = disc_cands[0]
            alloc_v = min(v_amt, b.amount_paise)
            tracker.record_confirmed_link(
                tally_voucher_no=v.voucher_no,
                bank_txn_id=b.txn_id,
                voucher_alloc_paise=alloc_v,
                bank_alloc_paise=alloc_v,
                voucher_total_paise=v_amt,
                bank_total_paise=b.amount_paise,
                match_type="fuzzy",
                confidence=0.8,
                reason="Same transaction, amounts differ (see exceptions)",
                pass_name="pass8_amount_discrepancy",
            )

    return tracker
