"""Dynamic party resolution for truncated and uppercase bank descriptions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from mini_mis.database.models import Party
from mini_mis.reconciliation.party_resolution import (
    compute_party_similarity,
    normalize_party_tokens,
)


@dataclass(frozen=True)
class BankPartyResolution:
    """Result of resolving a bank description party segment to a SAP Party."""

    party_id: str | None
    party_name: str | None
    confidence: float
    method: str


def compute_truncated_party_similarity(bank_party_text: str, sap_party_name: str) -> float:
    """Compute similarity handling bank-truncated trailing words (e.g., 'PROPERTI', 'L', 'AN')."""
    base_score = compute_party_similarity(bank_party_text, sap_party_name)
    t_bank = normalize_party_tokens(bank_party_text)
    t_sap = normalize_party_tokens(sap_party_name)
    if not t_bank or not t_sap:
        return base_score

    # If the last bank token was truncated (even to 1-2 chars like 'L' or 'AN'),
    # check if dropping or prefix-matching the last token aligns cleanly with SAP tokens.
    matched = 0
    for idx, tb in enumerate(t_bank):
        is_last = idx == len(t_bank) - 1
        found = False
        for ts in t_sap:
            if tb == ts:
                found = True
                break
            if len(tb) >= 3 and ts.startswith(tb):
                found = True
                break
            if is_last and len(tb) >= 1 and ts.startswith(tb):
                found = True
                break
        if not found and tb == "sai" and any(ts.startswith("sai") for ts in t_sap):
            found = True
        if found:
            matched += 1

    # Also handle concatenated/split tokens like "SAI KRUPA" vs "Saikrupa"
    joined_bank = "".join(t_bank)
    joined_sap = "".join(t_sap)
    if joined_bank and (joined_sap.startswith(joined_bank) or joined_bank in joined_sap):
        return max(base_score, 0.94)

    coverage = matched / len(t_bank)
    # Require at least 2 meaningful tokens or exact single-token match to avoid false positives
    if len(t_bank) >= 2 and coverage >= 0.99:
        return max(base_score, 0.90)
    return base_score


def resolve_party_for_bank_line(
    party_segment: str | None,
    direction: str,
    parties: Sequence[Party],
    *,
    min_score: float = 0.78,
    min_margin: float = 0.08,
) -> BankPartyResolution:
    """Resolve a bank party segment to a compatible SAP customer ('in') or vendor ('out')."""
    if not party_segment:
        return BankPartyResolution(None, None, 0.0, "none")

    expected_role = "customer" if direction == "in" else "vendor"
    compatible = [p for p in parties if p.party_type == expected_role]
    if not compatible:
        return BankPartyResolution(None, None, 0.0, "none")

    scored = sorted(
        (
            (compute_truncated_party_similarity(party_segment, p.party_name), p)
            for p in compatible
        ),
        key=lambda item: (-item[0], item[1].party_id),
    )
    best_score, best_party = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    if best_score >= min_score and (best_score - second_score) >= min_margin:
        return BankPartyResolution(
            party_id=best_party.party_id,
            party_name=best_party.party_name,
            confidence=best_score,
            method="bank_fuzzy_tokens",
        )
    return BankPartyResolution(None, None, best_score, "unresolved")
