"""Evidence-based business duplicate voucher detection."""

from __future__ import annotations

from collections import defaultdict

from mini_mis.exceptions.classifier import CoverageIndex, ExceptionCandidate
from mini_mis.reconciliation.party_resolution import normalize_party_name
from mini_mis.reconciliation.reference_extraction import extract_references


def detect_duplicate_exceptions(coverage: CoverageIndex) -> list[ExceptionCandidate]:
    """Identify confirmed duplicate Tally vouchers without flagging originals."""
    results: list[ExceptionCandidate] = []
    flagged_vouchers: set[str] = set()

    # 1. Same (date, voucher_type, party, amount) groups where fewer copies have bank links
    groups: dict[tuple[object, str, str, int], list[str]] = defaultdict(list)
    for v in sorted(coverage.vouchers.values(), key=lambda x: (x.voucher_date, x.voucher_no)):
        if v.voucher_type not in ("Receipt", "Payment"):
            continue
        party_key = v.resolved_party_id or normalize_party_name(v.party_ledger)
        sig = (v.voucher_date, v.voucher_type, party_key, v.amount_paise)
        groups[sig].append(v.voucher_no)

    for _, vnos in groups.items():
        if len(vnos) < 2:
            continue
        linked = [vno for vno in vnos if coverage.tally_bank_links.get(vno)]
        unlinked = [vno for vno in vnos if not coverage.tally_bank_links.get(vno)]
        if linked and unlinked:
            orig = linked[0]
            for dup in unlinked:
                v_obj = coverage.vouchers[dup]
                noun = "payment" if v_obj.voucher_type == "Payment" else "receipt"
                results.append(
                    ExceptionCandidate(
                        source="tally",
                        record_id=dup,
                        exception_type="duplicate",
                        note=f"Same {noun} entered twice (see {orig})",
                    )
                )
                flagged_vouchers.add(dup)

    # 2. Cross-date duplicate: unlinked voucher referencing an invoice already 100% settled
    # by an earlier bank-linked voucher of the same party and same amount.
    inv_by_ref = {inv.reference.upper(): inv for inv in coverage.invoices.values()}
    for v in sorted(coverage.vouchers.values(), key=lambda x: (x.voucher_date, x.voucher_no)):
        if v.voucher_no in flagged_vouchers or v.voucher_type not in ("Receipt", "Payment"):
            continue
        if coverage.tally_bank_links.get(v.voucher_no) or coverage.tally_sap_links.get(v.voucher_no):
            continue
        refs = extract_references(v.narration).exact_refs
        if len(refs) != 1:
            continue
        inv = inv_by_ref.get(refs[0].upper())
        if inv is None or (v.resolved_party_id and inv.party_id != v.resolved_party_id):
            continue
        prior_allocs = coverage.allocations_by_sap.get(inv.document_no, [])
        for alloc in prior_allocs:
            prior_v = coverage.vouchers.get(alloc.tally_voucher_no)
            if (
                prior_v is not None
                and prior_v.voucher_no != v.voucher_no
                and prior_v.amount_paise == v.amount_paise
                and coverage.tally_bank_links.get(prior_v.voucher_no)
            ):
                noun = "payment" if v.voucher_type == "Payment" else "receipt"
                results.append(
                    ExceptionCandidate(
                        source="tally",
                        record_id=v.voucher_no,
                        exception_type="duplicate",
                        note=f"Duplicate {noun} against {inv.reference} already settled by {prior_v.voucher_no}",
                    )
                )
                flagged_vouchers.add(v.voucher_no)
                break

    return results
