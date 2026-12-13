"""Multi-pass deterministic SAP-to-Tally reconciliation engine."""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from mini_mis.database.models import BankTransaction, Party, SapInvoice, TallyVoucher
from mini_mis.reconciliation.allocations import AllocationTracker
from mini_mis.reconciliation.candidates import (
    CandidateIndex,
    build_candidate_index,
    compatible_doc_type,
    detect_held_duplicate_vouchers,
)
from mini_mis.reconciliation.party_resolution import resolve_party_for_voucher
from mini_mis.reconciliation.reference_extraction import ExtractedReferences, extract_references
from mini_mis.reconciliation.scoring import (
    LinkDecision,
    score_exact_reference_match,
    score_fuzzy_reference_match,
    score_party_amount_match,
)
from mini_mis.reconciliation.tds import (
    DEFAULT_ROUNDING_TOLERANCE_PAISE,
    calculate_tds_paise,
    match_settlement_amount,
    supported_rates_for_doc_type,
)


def _find_matching_refs(
    refs: tuple[str, ...],
    voucher: TallyVoucher,
    index: CandidateIndex,
    tracker: AllocationTracker,
) -> list[SapInvoice]:
    """Resolve extracted reference strings to compatible open SAP invoices."""
    doc_type = compatible_doc_type(voucher.voucher_type)
    if doc_type is None:
        return []

    matched: list[SapInvoice] = []
    for ref in refs:
        candidates = [
            inv
            for inv in index.by_reference.get(ref.upper(), [])
            if inv.document_type == doc_type
            and tracker.is_invoice_open(inv.document_no)
            and inv.posting_date <= voucher.voucher_date
        ]
        if voucher.resolved_party_id:
            candidates = [c for c in candidates if c.party_id == voucher.resolved_party_id]
        if len(candidates) == 1 and candidates[0] not in matched:
            matched.append(candidates[0])
    return matched


def _resolve_party_from_ref_if_needed(
    voucher: TallyVoucher,
    refs: ExtractedReferences,
    index: CandidateIndex,
) -> str | None:
    """If voucher party is unresolved, infer party_id from an unambiguous exact reference."""
    if voucher.resolved_party_id is not None:
        return voucher.resolved_party_id
    doc_type = compatible_doc_type(voucher.voucher_type)
    if doc_type is None or not refs.exact_refs:
        return None
    party_ids: set[str] = set()
    for ref in refs.exact_refs:
        for inv in index.by_reference.get(ref.upper(), []):
            if inv.document_type == doc_type and inv.posting_date <= voucher.voucher_date:
                party_ids.add(inv.party_id)
    if len(party_ids) == 1:
        return next(iter(party_ids))
    return None


def _match_combined_invoices(
    invoices: list[SapInvoice],
    voucher_cash_paise: int,
    tracker: AllocationTracker,
) -> list[tuple[SapInvoice, int, int]] | None:
    """Check if a set of invoices settles voucher_cash_paise (gross or with supported TDS).

    Returns list of (invoice, cash_paise, tds_paise) or None.
    """
    if not invoices:
        return None

    # Try uniform TDS rate across the invoices first (most common)
    doc_type = invoices[0].document_type
    for rate in supported_rates_for_doc_type(doc_type):
        allocs: list[tuple[SapInvoice, int, int]] = []
        total_cash = 0
        valid = True
        for inv in invoices:
            tds = calculate_tds_paise(inv.net_amount_paise, rate)
            cash = inv.gross_amount_paise - tds
            if cash + tds > tracker.remaining_invoice_gross[inv.document_no]:
                valid = False
                break
            allocs.append((inv, cash, tds))
            total_cash += cash
        if valid and abs(voucher_cash_paise - total_cash) <= DEFAULT_ROUNDING_TOLERANCE_PAISE:
            # Adjust rounding residual onto the largest invoice cash if non-zero
            diff = voucher_cash_paise - total_cash
            if diff != 0:
                idx = max(range(len(allocs)), key=lambda i: allocs[i][1])
                inv_i, c_i, t_i = allocs[idx]
                if c_i + diff + t_i <= tracker.remaining_invoice_gross[inv_i.document_no]:
                    allocs[idx] = (inv_i, c_i + diff, t_i)
                else:
                    continue
            return allocs
    return None


def reconcile_sap_to_tally(
    invoices: list[SapInvoice],
    vouchers: list[TallyVoucher],
    parties: list[Party],
    bank_txns: list[BankTransaction],
) -> tuple[list[LinkDecision], AllocationTracker]:
    """Execute deterministic multi-pass SAP-to-Tally reconciliation."""
    index = build_candidate_index(invoices)
    invoices_by_id = {inv.document_no: inv for inv in invoices}
    vouchers_sorted = sorted(vouchers, key=lambda v: (v.voucher_date, v.voucher_no))
    vouchers_by_id = {v.voucher_no: v for v in vouchers_sorted}

    extracted_by_vno: dict[str, ExtractedReferences] = {}
    for v in vouchers_sorted:
        if v.voucher_type in ("Receipt", "Payment"):
            res = resolve_party_for_voucher(v.party_ledger, v.voucher_type, parties)
            if res.party_id is not None:
                v.resolved_party_id = res.party_id
            refs = extract_references(v.narration)
            extracted_by_vno[v.voucher_no] = refs
            if v.resolved_party_id is None:
                inferred = _resolve_party_from_ref_if_needed(v, refs, index)
                if inferred is not None:
                    v.resolved_party_id = inferred

    held_duplicates = detect_held_duplicate_vouchers(vouchers_sorted, bank_txns)
    tracker = AllocationTracker(invoices_by_id, vouchers_by_id)
    links: list[LinkDecision] = []

    def eligible_vouchers() -> list[TallyVoucher]:
        return [
            v
            for v in vouchers_sorted
            if v.voucher_type in ("Receipt", "Payment")
            and v.voucher_no not in held_duplicates
            and tracker.is_voucher_available(v.voucher_no)
        ]

    # Pass 1: Strong single exact-reference 1-to-1 matching (full or partial)
    for v in eligible_vouchers():
        refs = extracted_by_vno[v.voucher_no]
        if len(refs.exact_refs) != 1:
            continue
        matched_invs = _find_matching_refs(refs.exact_refs, v, index, tracker)
        if len(matched_invs) != 1:
            continue
        inv = matched_invs[0]
        v_cash = tracker.remaining_voucher_cash[v.voucher_no]
        rem_gross = tracker.remaining_invoice_gross[inv.document_no]

        tds_res = match_settlement_amount(
            document_type=inv.document_type,
            net_amount_paise=inv.net_amount_paise,
            gross_amount_paise=inv.gross_amount_paise,
            cash_amount_paise=v_cash,
        )
        if tds_res.matched and (v_cash + tds_res.expected_tds_paise) <= rem_gross:
            mtype, conf, reason = score_exact_reference_match(
                is_partial=refs.has_partial_indicator, ref=inv.reference
            )
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=v_cash,
                tds_paise=tds_res.expected_tds_paise,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass1_exact_ref"))
        elif refs.has_partial_indicator and v_cash < rem_gross:
            mtype, conf, reason = score_exact_reference_match(is_partial=True, ref=inv.reference)
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=v_cash,
                tds_paise=0,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass1_partial_ref"))
        elif abs(v_cash - tds_res.expected_cash_paise) <= 10000 and rem_gross == inv.gross_amount_paise:
            # Explicit exact reference with small discrepancy (e.g. voucher typo vs bank)
            mtype, conf, reason = score_exact_reference_match(is_partial=False, ref=inv.reference)
            alloc_cash = min(v_cash, rem_gross)
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=alloc_cash,
                tds_paise=0,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass1_ref_discrepancy"))

    # Pass 2: Explicit multi-reference combined payments
    for v in eligible_vouchers():
        refs = extracted_by_vno[v.voucher_no]
        if len(refs.exact_refs) < 2:
            continue
        matched_invs = _find_matching_refs(refs.exact_refs, v, index, tracker)
        if len(matched_invs) < 2:
            continue
        allocs = _match_combined_invoices(matched_invs, tracker.remaining_voucher_cash[v.voucher_no], tracker)
        if allocs is None:
            continue
        for inv, cash_p, tds_p in allocs:
            mtype, conf, reason = score_exact_reference_match(is_partial=False, ref=inv.reference)
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=cash_p,
                tds_paise=tds_p,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass2_multi_ref"))

    # Pass 3: Party + exact gross / supported TDS 1-to-1 matching
    for v in eligible_vouchers():
        if not v.resolved_party_id:
            continue
        doc_type = compatible_doc_type(v.voucher_type)
        v_cash = tracker.remaining_voucher_cash[v.voucher_no]
        candidates: list[tuple[SapInvoice, int, bool]] = []
        for inv in index.by_party.get(v.resolved_party_id, []):
            if inv.document_type != doc_type or inv.posting_date > v.voucher_date:
                continue
            if tracker.remaining_invoice_gross[inv.document_no] != inv.gross_amount_paise:
                continue
            tds_res = match_settlement_amount(
                document_type=inv.document_type,
                net_amount_paise=inv.net_amount_paise,
                gross_amount_paise=inv.gross_amount_paise,
                cash_amount_paise=v_cash,
            )
            if tds_res.matched:
                candidates.append((inv, tds_res.expected_tds_paise, tds_res.is_exact_gross))

        if len(candidates) == 1:
            inv, tds_p, is_exact_gross = candidates[0]
            mtype, conf, reason = score_party_amount_match(is_exact_gross=is_exact_gross)
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=v_cash,
                tds_paise=tds_p,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass3_party_amount"))
        elif len(candidates) > 1:
            # Ambiguous identical-amount invoices: emit review links without allocating
            for inv, _, _ in candidates:
                links.append(
                    LinkDecision(
                        inv.document_no,
                        v.voucher_no,
                        "review",
                        0.5,
                        "Multiple open invoices for party match same settlement amount",
                        "pass3_ambiguous_review",
                    )
                )

    # Pass 4a: Fuzzy/mistyped references (e.g. transposed FY 62-27 / 26-72)
    for v in eligible_vouchers():
        refs = extracted_by_vno[v.voucher_no]
        if not refs.fuzzy_refs:
            continue
        matched_invs = _find_matching_refs(refs.fuzzy_refs, v, index, tracker)
        if len(matched_invs) != 1:
            continue
        inv = matched_invs[0]
        v_cash = tracker.remaining_voucher_cash[v.voucher_no]
        tds_res = match_settlement_amount(
            document_type=inv.document_type,
            net_amount_paise=inv.net_amount_paise,
            gross_amount_paise=inv.gross_amount_paise,
            cash_amount_paise=v_cash,
        )
        if tds_res.matched and (v_cash + tds_res.expected_tds_paise) <= tracker.remaining_invoice_gross[inv.document_no]:
            mtype, conf, reason = score_fuzzy_reference_match(ref=inv.reference)
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=v_cash,
                tds_paise=tds_res.expected_tds_paise,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass4_fuzzy_ref"))

    # Pass 4b: Completing partial settlements without explicit reference
    for v in eligible_vouchers():
        if not v.resolved_party_id:
            continue
        doc_type = compatible_doc_type(v.voucher_type)
        v_cash = tracker.remaining_voucher_cash[v.voucher_no]
        partial_matches: list[tuple[SapInvoice, int]] = []
        for inv in index.by_party.get(v.resolved_party_id, []):
            if inv.document_type != doc_type or inv.posting_date > v.voucher_date:
                continue
            prior_cash = tracker.invoice_cash_applied[inv.document_no]
            if prior_cash == 0 or not tracker.is_invoice_open(inv.document_no):
                continue
            total_cash = prior_cash + v_cash
            tds_res = match_settlement_amount(
                document_type=inv.document_type,
                net_amount_paise=inv.net_amount_paise,
                gross_amount_paise=inv.gross_amount_paise,
                cash_amount_paise=total_cash,
            )
            if tds_res.matched and (v_cash + tds_res.expected_tds_paise) <= tracker.remaining_invoice_gross[inv.document_no]:
                partial_matches.append((inv, tds_res.expected_tds_paise))

        if len(partial_matches) == 1:
            inv, tds_p = partial_matches[0]
            mtype, conf, reason = score_party_amount_match(is_exact_gross=False, is_partial=True)
            tracker.allocate(
                sap_document_no=inv.document_no,
                tally_voucher_no=v.voucher_no,
                cash_paise=v_cash,
                tds_paise=tds_p,
            )
            links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass4_partial_complete"))

    # Pass 4c: Pair of partial-payment vouchers without references settling one open invoice
    partial_by_party: dict[tuple[str, str], list[TallyVoucher]] = defaultdict(list)
    for v in eligible_vouchers():
        if v.resolved_party_id and extracted_by_vno[v.voucher_no].has_partial_indicator:
            partial_by_party[(v.resolved_party_id, v.voucher_type)].append(v)

    for (party_id, v_type), pv_list in sorted(partial_by_party.items()):
        if len(pv_list) < 2:
            continue
        doc_type = compatible_doc_type(v_type)
        open_invs = [
            inv
            for inv in index.by_party.get(party_id, [])
            if inv.document_type == doc_type
            and tracker.remaining_invoice_gross[inv.document_no] == inv.gross_amount_paise
        ]
        for v1, v2 in combinations(pv_list, 2):
            if not (tracker.is_voucher_available(v1.voucher_no) and tracker.is_voucher_available(v2.voucher_no)):
                continue
            combined_cash = tracker.remaining_voucher_cash[v1.voucher_no] + tracker.remaining_voucher_cash[v2.voucher_no]
            later_date = max(v1.voucher_date, v2.voucher_date)
            matches_for_pair: list[tuple[SapInvoice, int]] = []
            for inv in open_invs:
                if inv.posting_date > min(v1.voucher_date, v2.voucher_date):
                    continue
                if tracker.remaining_invoice_gross[inv.document_no] != inv.gross_amount_paise:
                    continue
                tds_res = match_settlement_amount(
                    document_type=inv.document_type,
                    net_amount_paise=inv.net_amount_paise,
                    gross_amount_paise=inv.gross_amount_paise,
                    cash_amount_paise=combined_cash,
                )
                if tds_res.matched and inv.posting_date <= later_date:
                    matches_for_pair.append((inv, tds_res.expected_tds_paise))
            if len(matches_for_pair) == 1:
                inv, tds_p = matches_for_pair[0]
                mtype, conf, reason = score_party_amount_match(is_exact_gross=False, is_partial=True)
                tracker.allocate(
                    sap_document_no=inv.document_no,
                    tally_voucher_no=v1.voucher_no,
                    cash_paise=tracker.remaining_voucher_cash[v1.voucher_no],
                    tds_paise=0,
                )
                tracker.allocate(
                    sap_document_no=inv.document_no,
                    tally_voucher_no=v2.voucher_no,
                    cash_paise=tracker.remaining_voucher_cash[v2.voucher_no],
                    tds_paise=tds_p,
                )
                links.append(LinkDecision(inv.document_no, v1.voucher_no, mtype, conf, reason, "pass4c_paired_partial"))
                links.append(LinkDecision(inv.document_no, v2.voucher_no, mtype, conf, reason, "pass4c_paired_partial"))

    # Pass 5: Bounded subset-sum combined payments without explicit references
    for v in eligible_vouchers():
        if not v.resolved_party_id:
            continue
        doc_type = compatible_doc_type(v.voucher_type)
        v_cash = tracker.remaining_voucher_cash[v.voucher_no]
        open_invs = [
            inv
            for inv in index.by_party.get(v.resolved_party_id, [])
            if inv.document_type == doc_type
            and inv.posting_date <= v.voucher_date
            and tracker.remaining_invoice_gross[inv.document_no] == inv.gross_amount_paise
        ]
        if len(open_invs) < 2 or len(open_invs) > 15:
            continue

        valid_subsets: list[list[tuple[SapInvoice, int, int]]] = []
        max_k = min(5, len(open_invs))
        for k in range(2, max_k + 1):
            for combo in combinations(open_invs, k):
                allocs = _match_combined_invoices(list(combo), v_cash, tracker)
                if allocs is not None:
                    valid_subsets.append(allocs)
                    if len(valid_subsets) > 1:
                        break
            if len(valid_subsets) > 1:
                break

        if len(valid_subsets) == 1:
            for inv, cash_p, tds_p in valid_subsets[0]:
                mtype, conf, reason = score_party_amount_match(is_exact_gross=False)
                tracker.allocate(
                    sap_document_no=inv.document_no,
                    tally_voucher_no=v.voucher_no,
                    cash_paise=cash_p,
                    tds_paise=tds_p,
                )
                links.append(LinkDecision(inv.document_no, v.voucher_no, mtype, conf, reason, "pass5_combined_subset"))

    return links, tracker
