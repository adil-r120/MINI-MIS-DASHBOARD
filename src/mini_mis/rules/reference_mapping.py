"""Configurable reference extraction and party-scoped normalization for bonus rules."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Sequence

from mini_mis.database.models import SapInvoice
from mini_mis.rules.models import ReferenceRuleConfig

_GEN_VENDOR_RE = re.compile(r"\b([A-Za-z]{2,6})[\s\-/]+(\d{2,5})[\s\-/]+(\d{2}-\d{2})\b")
_SHORT_NUM_RE = re.compile(r"(?<![/\-])\b(\d{3,5})\b(?![/\-])")
_SHORT_PREFIX_NUM_RE = re.compile(r"\b([A-Za-z]{2,6})[\s\-]*(\d{2,5})\b(?!\s*/\s*\d{2}-\d{2})")


def build_party_invoice_lookup(
    invoices: Sequence[SapInvoice],
) -> tuple[dict[str, set[str]], dict[str, dict[str, list[str]]]]:
    """Build lookup maps: party_id -> {refs}, and party_id -> {bill_number -> [refs]}."""
    refs_by_party: dict[str, set[str]] = defaultdict(set)
    by_party_num: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    for inv in invoices:
        ref = inv.reference.strip()
        refs_by_party[inv.party_id].add(ref)
        # Extract trailing/core numeric token from SAP ref (e.g., 2113 from INV-2113, 636 from GPS/636/26-27)
        if "/" in ref:
            parts = ref.split("/")
            if len(parts) >= 2 and parts[1].isdigit():
                by_party_num[inv.party_id][parts[1]].append(ref)
        elif "-" in ref:
            tail = ref.split("-")[-1]
            if tail.isdigit():
                by_party_num[inv.party_id][tail].append(ref)

    return dict(refs_by_party), {k: dict(v) for k, v in by_party_num.items()}


def extract_standardized_references(
    *,
    source: str,
    text_fields: Sequence[str],
    party_id: str,
    ref_cfg: ReferenceRuleConfig,
    refs_by_party: dict[str, set[str]],
    by_party_num: dict[str, dict[str, list[str]]],
    sap_own_reference: str | None = None,
) -> list[str]:
    """Extract and normalize references per compiled ReferenceRuleConfig."""
    if source == "sap" and sap_own_reference:
        return [sap_own_reference.strip()]

    combined = " ".join(t for t in text_fields if t).strip()
    if not combined:
        return []

    found: set[str] = set()
    party_refs = refs_by_party.get(party_id, set())
    party_nums = by_party_num.get(party_id, {})

    # 1. Customer-style prefix references (e.g., INV-2113)
    prefix_stem = re.escape(ref_cfg.customer_prefix.rstrip("-_/")) if ref_cfg.customer_prefix else "INV"
    sales_re = re.compile(rf"\b{prefix_stem}[\s\-_/]*(\d{{3,6}})\b", re.IGNORECASE)
    for m in sales_re.finditer(combined):
        candidate = f"{ref_cfg.customer_prefix}{m.group(1)}"
        if not ref_cfg.require_sap_party_match or candidate in party_refs:
            found.add(candidate)

    # 2. Vendor-style full references (e.g., SBC/897/26-27)
    for m in _GEN_VENDOR_RE.finditer(combined):
        prefix = m.group(1).upper()
        number = m.group(2)
        fy = m.group(3)
        candidate = f"{prefix}/{number}/{fy}"
        if candidate in party_refs or not ref_cfg.require_sap_party_match:
            found.add(candidate)

    # 3. Prefix+number without FY (e.g., SDEC-366, RKLC811) or standalone bill number (e.g., 636)
    if party_id and party_nums:
        for m in _SHORT_PREFIX_NUM_RE.finditer(combined):
            pref = m.group(1).upper()
            num = m.group(2)
            for sap_ref in party_nums.get(num, ()):
                if sap_ref.startswith(f"{pref}/"):
                    found.add(sap_ref)

        for m in _SHORT_NUM_RE.finditer(combined):
            num = m.group(1)
            matches = [
                r
                for r in party_nums.get(num, [])
                if "/" in r or r.startswith(ref_cfg.customer_prefix)
            ]
            if len(matches) == 1:
                found.add(matches[0])

    return sorted(found) if ref_cfg.sort_refs else list(found)
