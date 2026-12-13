"""Dynamic, evidence-based party name normalization and resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Sequence

from mini_mis.database.models import Party

_LEGAL_STOPWORDS = frozenset(
    {"pvt", "ltd", "private", "limited", "llp", "inc", "corp", "co", "p", "m/s", "ms"}
)


@dataclass(frozen=True)
class PartyResolution:
    """Result of resolving a Tally ledger name against the SAP party master."""

    party_id: str | None
    party_name: str | None
    confidence: float
    method: str
    reason: str


def normalize_party_tokens(name: str) -> list[str]:
    """Normalize a party name into lowercase alphanumeric tokens without legal suffixes."""
    cleaned = name.lower().replace("&", " and ")
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    tokens = [tok for tok in cleaned.split() if tok and tok not in _LEGAL_STOPWORDS]
    return tokens


def normalize_party_name(name: str) -> str:
    """Return a canonical space-joined normalized party string."""
    return " ".join(normalize_party_tokens(name))


def _tokens_match(t1: str, t2: str) -> bool:
    """Check exact token match, abbreviation prefix (len >= 3), or shared 5+ char stem."""
    if t1 == t2:
        return True
    shorter, longer = (t1, t2) if len(t1) <= len(t2) else (t2, t1)
    if len(shorter) >= 3 and longer.startswith(shorter):
        return True
    if len(shorter) >= 6 and t1[:5] == t2[:5]:
        return True
    return False


def _initials_span(short_tok: str, tokens: list[str]) -> set[int]:
    """Return indices of consecutive tokens whose initials match short_tok (e.g., rmc -> ready mix concrete)."""
    if len(short_tok) < 2 or len(short_tok) > 4:
        return set()
    for idx in range(len(tokens) - len(short_tok) + 1):
        initials = "".join(t[0] for t in tokens[idx : idx + len(short_tok)])
        if initials == short_tok:
            return set(range(idx, idx + len(short_tok)))
    return set()


def compute_party_similarity(ledger_name: str, sap_name: str) -> float:
    """Compute deterministic similarity in [0.0, 1.0] between a ledger and SAP party name."""
    t_ledger = normalize_party_tokens(ledger_name)
    t_sap = normalize_party_tokens(sap_name)
    if not t_ledger or not t_sap:
        return 0.0

    if t_ledger == t_sap:
        return 1.0
    if sorted(t_ledger) == sorted(t_sap):
        return 0.98

    matched_ledger_idx: set[int] = set()
    matched_sap_idx: set[int] = set()

    for i, tl in enumerate(t_ledger):
        for j, ts in enumerate(t_sap):
            if _tokens_match(tl, ts):
                matched_ledger_idx.add(i)
                matched_sap_idx.add(j)
        span = _initials_span(tl, t_sap)
        if span:
            matched_ledger_idx.add(i)
            matched_sap_idx.update(span)

    for j, ts in enumerate(t_sap):
        span = _initials_span(ts, t_ledger)
        if span:
            matched_sap_idx.add(j)
            matched_ledger_idx.update(span)

    token_recall_ledger = len(matched_ledger_idx) / len(t_ledger)
    token_recall_sap = len(matched_sap_idx) / len(t_sap)
    token_f1 = (
        2 * token_recall_ledger * token_recall_sap / (token_recall_ledger + token_recall_sap)
        if (token_recall_ledger + token_recall_sap) > 0
        else 0.0
    )

    # Handle concatenated vs. split words (e.g., "earth works" vs "earthworks")
    joined_ledger = "".join(t_ledger)
    joined_sap = "".join(t_sap)
    if joined_ledger and joined_ledger in joined_sap:
        token_recall_ledger = max(token_recall_ledger, 0.95)

    seq_ratio = SequenceMatcher(None, " ".join(sorted(t_ledger)), " ".join(sorted(t_sap))).ratio()
    # Token-set style weighting: rewards 100% coverage of ledger tokens inside SAP name
    return round(0.60 * token_recall_ledger + 0.25 * token_f1 + 0.15 * seq_ratio, 4)


def resolve_party_for_voucher(
    party_ledger: str,
    voucher_type: str,
    parties: Sequence[Party],
    *,
    min_score: float = 0.78,
    min_margin: float = 0.08,
) -> PartyResolution:
    """Resolve a Tally Party Ledger to a compatible SAP Party, or leave unresolved if ambiguous."""
    if voucher_type == "Receipt":
        expected_role = "customer"
    elif voucher_type == "Payment":
        expected_role = "vendor"
    else:
        return PartyResolution(
            party_id=None,
            party_name=None,
            confidence=0.0,
            method="skipped",
            reason=f"Voucher type '{voucher_type}' is not matched to SAP parties",
        )

    compatible = [p for p in parties if p.party_type == expected_role]
    if not compatible:
        return PartyResolution(None, None, 0.0, "none", "No compatible SAP parties")

    # 1. Exact original name match
    ledger_stripped = party_ledger.strip()
    for p in compatible:
        if p.party_name.strip() == ledger_stripped:
            return PartyResolution(p.party_id, p.party_name, 1.0, "exact", "Exact party name match")

    # 2. Exact normalized name match
    norm_ledger = normalize_party_name(ledger_stripped)
    exact_norm_matches = [p for p in compatible if normalize_party_name(p.party_name) == norm_ledger]
    if len(exact_norm_matches) == 1:
        p = exact_norm_matches[0]
        return PartyResolution(
            p.party_id, p.party_name, 0.98, "normalized_exact", "Exact normalized party name match"
        )

    # 3. Token/fuzzy similarity with ambiguity margin check
    scored = sorted(
        ((compute_party_similarity(ledger_stripped, p.party_name), p) for p in compatible),
        key=lambda item: (-item[0], item[1].party_id),
    )
    best_score, best_party = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0

    if best_score >= min_score and (best_score - second_score) >= min_margin:
        return PartyResolution(
            party_id=best_party.party_id,
            party_name=best_party.party_name,
            confidence=best_score,
            method="fuzzy_tokens",
            reason=f"Token similarity {best_score:.2f} (margin {best_score - second_score:.2f})",
        )

    return PartyResolution(
        party_id=None,
        party_name=None,
        confidence=best_score,
        method="unresolved",
        reason=f"No unambiguous compatible party (best={best_score:.2f}, second={second_score:.2f})",
    )
