"""Invoice and bill reference extraction and normalization from narrations."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Sales invoice pattern: INV-2101, Inv 2101, INV2101, etc.
_SALES_REF_RE = re.compile(r"\bINV[\s\-_/]*(\d{3,6})\b", re.IGNORECASE)

# Purchase bill pattern: SBC/897/26-27, MSW/719/62-27 (mistyped FY), etc.
_PURCHASE_REF_RE = re.compile(
    r"\b([A-Za-z]{2,6})[\s\-/]+(\d{2,5})[\s\-/]+(\d{2}-\d{2})\b"
)

_PARTIAL_RE = re.compile(r"\bpart(?:\s+payment)?\b", re.IGNORECASE)


@dataclass(frozen=True)
class ExtractedReferences:
    """Normalized references and settlement hints extracted from a Tally narration."""

    exact_refs: tuple[str, ...]
    fuzzy_refs: tuple[str, ...]
    has_partial_indicator: bool

    @property
    def all_refs(self) -> tuple[str, ...]:
        """Return all extracted references (exact first, then fuzzy)."""
        return self.exact_refs + tuple(r for r in self.fuzzy_refs if r not in self.exact_refs)


def _is_valid_fy(fy: str) -> bool:
    """Return True if fy is a valid consecutive financial year pair like 26-27 or 27-28."""
    parts = fy.split("-")
    if len(parts) != 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return False
    return int(parts[1]) == (int(parts[0]) + 1) % 100


def extract_references(narration: str) -> ExtractedReferences:
    """Extract normalized SAP-compatible invoice/bill references from narration text."""
    text = narration or ""
    exact: list[str] = []
    fuzzy: list[str] = []

    for match in _SALES_REF_RE.finditer(text):
        norm = f"INV-{match.group(1)}"
        if norm not in exact:
            exact.append(norm)

    for match in _PURCHASE_REF_RE.finditer(text):
        prefix = match.group(1).upper()
        number = match.group(2)
        fy = match.group(3)
        if _is_valid_fy(fy):
            norm = f"{prefix}/{number}/{fy}"
            if norm not in exact:
                exact.append(norm)
        else:
            # Mistyped FY (e.g., 62-27, 26-72, 27-27) -> fuzzy candidate
            norm = f"{prefix}/{number}/26-27"
            if norm not in fuzzy:
                fuzzy.append(norm)

    has_partial = bool(_PARTIAL_RE.search(text))
    return ExtractedReferences(
        exact_refs=tuple(exact),
        fuzzy_refs=tuple(fuzzy),
        has_partial_indicator=has_partial,
    )
