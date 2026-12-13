"""Needs-review exception detection for ambiguous or conflicting reconciliation evidence."""

from __future__ import annotations

from itertools import combinations

from mini_mis.config import paise_to_rupees
from mini_mis.exceptions.classifier import CoverageIndex, ExceptionCandidate
from mini_mis.reconciliation.bank_candidates import bank_direction, tally_direction
from mini_mis.reconciliation.bank_reference_extraction import parse_bank_description
from mini_mis.reconciliation.party_resolution import compute_party_similarity


def _parties_plausibly_match(
    v_ledger: str,
    v_party_id: str | None,
    b_party_id: str | None,
    b_desc: str,
    b_ref: str | None,
) -> bool:
    if v_party_id and b_party_id:
        return v_party_id == b_party_id
    parsed = parse_bank_description(b_desc, b_ref)
    if not parsed.party_segment:
        return False
    return compute_party_similarity(v_ledger, parsed.party_segment) >= 0.72


def detect_needs_review(
    coverage: CoverageIndex,
    *,
    already_flagged: set[tuple[str, str]],
) -> list[ExceptionCandidate]:
    """Identify ambiguous, direction-mismatched, or out-of-window candidates for review."""
    results: list[ExceptionCandidate] = []
    flagged_keys = set(already_flagged)

    # 1. Existing review-only links in reconciliation_links
    for doc_no, rev_links in sorted(coverage.sap_review_links.items()):
        if ("sap", doc_no) not in flagged_keys:
            results.append(
                ExceptionCandidate(
                    source="sap",
                    record_id=doc_no,
                    exception_type="needs_review",
                    note=f"Ambiguous reconciliation candidates ({len(rev_links)} review links); manual verification required",
                )
            )
            flagged_keys.add(("sap", doc_no))

    for vno, rev_links in sorted(coverage.tally_review_links.items()):
        if ("tally", vno) not in flagged_keys:
            results.append(
                ExceptionCandidate(
                    source="tally",
                    record_id=vno,
                    exception_type="needs_review",
                    note=f"Ambiguous reconciliation candidates ({len(rev_links)} review links); manual verification required",
                )
            )
            flagged_keys.add(("tally", vno))

    for tid, rev_links in sorted(coverage.bank_review_links.items()):
        if ("bank", tid) not in flagged_keys:
            results.append(
                ExceptionCandidate(
                    source="bank",
                    record_id=tid,
                    exception_type="needs_review",
                    note=f"Ambiguous reconciliation candidates ({len(rev_links)} review links); manual verification required",
                )
            )
            flagged_keys.add(("bank", tid))

    # 2. Unlinked Tally <-> Unlinked Bank plausible conflicts (wider window, direction mismatch, combined with charge)
    unlinked_vouchers = [
        v
        for vno, v in sorted(coverage.vouchers.items())
        if not coverage.tally_bank_links.get(vno) and ("tally", vno) not in flagged_keys
    ]
    unlinked_banks = [
        b
        for tid, b in sorted(coverage.bank_txns.items(), key=lambda x: x[1].source_row_order)
        if not coverage.bank_tally_links.get(tid) and ("bank", tid) not in flagged_keys
    ]

    for b in unlinked_banks:
        b_dir = bank_direction(b)
        b_amt = b.amount_paise

        # 2a. Same party + exact amount in wider window ([-7, +14]) or opposite direction
        for v in unlinked_vouchers:
            if not _parties_plausibly_match(
                v.party_ledger, v.resolved_party_id, b.resolved_party_id, b.description, b.ref_cheque_no
            ):
                continue
            day_diff = (b.txn_date - v.voucher_date).days
            v_dir = tally_direction(v)

            if v.amount_paise == b_amt and v_dir != b_dir and abs(day_diff) <= 7:
                note_b = (
                    f"Direction mismatch with Tally {v.voucher_no} ({v.voucher_type}, Rs {paise_to_rupees(b_amt):.2f}); "
                    "verify whether voucher type was misposted"
                )
                note_v = (
                    f"Direction mismatch with Bank {b.txn_id} (Rs {paise_to_rupees(b_amt):.2f}); "
                    "verify whether Receipt/Payment type was misposted"
                )
                results.append(ExceptionCandidate("bank", b.txn_id, "needs_review", note_b))
                results.append(ExceptionCandidate("tally", v.voucher_no, "needs_review", note_v))
                flagged_keys.add(("bank", b.txn_id))
                flagged_keys.add(("tally", v.voucher_no))
                break

            if v.amount_paise == b_amt and v_dir == b_dir and (-7 <= day_diff <= 14):
                note_b = (
                    f"Matches Tally {v.voucher_no} (Rs {paise_to_rupees(b_amt):.2f}) outside standard clearing window "
                    f"(diff {day_diff} days); confirm timing"
                )
                note_v = (
                    f"Matches Bank {b.txn_id} (Rs {paise_to_rupees(b_amt):.2f}) outside standard clearing window "
                    f"(diff {day_diff} days); confirm timing"
                )
                results.append(ExceptionCandidate("bank", b.txn_id, "needs_review", note_b))
                results.append(ExceptionCandidate("tally", v.voucher_no, "needs_review", note_v))
                flagged_keys.add(("bank", b.txn_id))
                flagged_keys.add(("tally", v.voucher_no))
                break

        if ("bank", b.txn_id) in flagged_keys:
            continue

        # 2b. Combined unlinked vouchers of same party & direction summing within INR 100 of bank line
        same_party_v = [
            v
            for v in unlinked_vouchers
            if ("tally", v.voucher_no) not in flagged_keys
            and tally_direction(v) == b_dir
            and abs((b.txn_date - v.voucher_date).days) <= 7
            and _parties_plausibly_match(
                v.party_ledger, v.resolved_party_id, b.resolved_party_id, b.description, b.ref_cheque_no
            )
        ]
        if 2 <= len(same_party_v) <= 6:
            for k in range(2, min(5, len(same_party_v)) + 1):
                matched_combo = None
                for combo in combinations(same_party_v, k):
                    tot = sum(v.amount_paise for v in combo)
                    if 0 < abs(tot - b_amt) <= 10000:
                        matched_combo = combo
                        break
                if matched_combo is not None:
                    vnos = ", ".join(v.voucher_no for v in matched_combo)
                    diff_rs = paise_to_rupees(abs(sum(v.amount_paise for v in matched_combo) - b_amt))
                    results.append(
                        ExceptionCandidate(
                            "bank",
                            b.txn_id,
                            "needs_review",
                            f"Possible combined settlement for {vnos} with Rs {diff_rs:.2f} difference; confirm bank charges",
                        )
                    )
                    flagged_keys.add(("bank", b.txn_id))
                    for v in matched_combo:
                        results.append(
                            ExceptionCandidate(
                                "tally",
                                v.voucher_no,
                                "needs_review",
                                f"Possible combined settlement in Bank {b.txn_id} with Rs {diff_rs:.2f} difference; confirm bank charges",
                            )
                        )
                        flagged_keys.add(("tally", v.voucher_no))
                    break

    return results
