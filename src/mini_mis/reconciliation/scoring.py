"""Deterministic confidence and match-type scoring policy."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LinkDecision:
    """Represents a scored SAP-to-Tally link prior to persistence."""

    sap_document_no: str
    tally_voucher_no: str
    match_type: str  # 'exact' | 'fuzzy' | 'review'
    confidence: float
    reason: str
    pass_name: str


def score_exact_reference_match(*, is_partial: bool, ref: str) -> tuple[str, float, str]:
    """Score a match backed by an exact invoice reference in narration."""
    if is_partial:
        return "exact", 1.0, f"Reference {ref} in narration; part payment"
    return "exact", 1.0, f"Reference {ref} in narration"


def score_party_amount_match(*, is_exact_gross: bool, is_partial: bool = False) -> tuple[str, float, str]:
    """Score a match backed by party identity, amount (gross or net of TDS), and date."""
    if is_exact_gross and not is_partial:
        return "exact", 1.0, "Same party, gross amount and compatible date"
    if is_partial:
        return "fuzzy", 0.85, "Party, amount (net of TDS) and date; part payment"
    return "fuzzy", 0.85, "Party, amount (net of TDS) and date"


def score_fuzzy_reference_match(*, ref: str) -> tuple[str, float, str]:
    """Score a match backed by a mistyped/fuzzy reference plus party and amount."""
    return "fuzzy", 0.85, f"Fuzzy reference {ref}, party and amount match"
