"""Deterministic parsing of bank statement descriptions and reference numbers."""

from __future__ import annotations

import re
from dataclasses import dataclass

from mini_mis.reconciliation.reference_extraction import extract_references

_CHQ_NO_RE = re.compile(r"\b(?:chq|cheque)\s*(?:no\.?|#)?\s*(\d{5,8})\b", re.IGNORECASE)
_RTGS_NEFT_RE = re.compile(r"^(RTGS|NEFT)\s+(CR|DR)-(?:[A-Z0-9]+-)?(.+)$", re.IGNORECASE)
_CHQ_CLG_RE = re.compile(r"^(CHQ\s+PAID|CLG\s+CR)-(\d+)-(.+)$", re.IGNORECASE)
_TRAILING_REF_RE = re.compile(
    r"(?:\s+(?:PART|INV[\s\-_/]*\d+|BILL[\s\-_/]*\d+|[A-Z]{2,6}/\d+/\d{2}-\d{2}|[A-Z]{2,6}[\-]?\d{2,5}|\d{3,6}))+\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedBankDescription:
    """Structured metadata extracted from a bank statement line."""

    transfer_mode: str
    party_segment: str | None
    cheque_no: str | None
    invoice_refs: tuple[str, ...]
    trailing_numbers: tuple[str, ...]
    is_bank_charge: bool
    is_regular_bank_charge: bool
    is_interest: bool
    operating_category: str | None


def extract_cheque_from_narration(narration: str) -> str | None:
    """Extract a cheque number from a Tally narration if present."""
    match = _CHQ_NO_RE.search(narration or "")
    return match.group(1) if match else None


def parse_bank_description(description: str, ref_cheque_no: str | None) -> ParsedBankDescription:
    """Parse bank description into mode, party text, refs, and charge/operating flags."""
    desc = (description or "").strip()
    upper = desc.upper()

    is_regular_charge = (
        upper.startswith("RTGS CHGS")
        or upper.startswith("NEFT CHGS")
        or upper.startswith("SMS ALERT CHGS")
    )
    is_bank_charge = is_regular_charge or ("CHGS" in upper or "CHARGE" in upper)
    is_interest = "SWEEP FD INT" in upper or "INTEREST" in upper

    operating_category: str | None = None
    if upper.startswith("TAX PMT") or "CBDT" in upper or "ITNS281" in upper:
        operating_category = "tds"
    elif upper.startswith("EPFO") or "TRRN" in upper:
        operating_category = "pf_esi"
    elif upper.startswith("GST PMT") or "CPIN" in upper:
        operating_category = "gst"
    elif "LOAN" in upper or upper.startswith("ECS DR"):
        operating_category = "loan"
    elif upper.startswith("BULK SAL"):
        operating_category = "salary"
    elif " RENT " in f" {upper} " and not is_bank_charge:
        operating_category = "rent"

    transfer_mode = "OTHER"
    party_segment: str | None = None
    cheque_no: str | None = None

    m_rtgs = _RTGS_NEFT_RE.match(desc)
    m_chq = _CHQ_CLG_RE.match(desc)
    if m_rtgs:
        transfer_mode = m_rtgs.group(1).upper()
        raw_party = m_rtgs.group(3).strip()
        party_segment = _TRAILING_REF_RE.sub("", raw_party).strip() or raw_party
    elif m_chq:
        transfer_mode = "CHQ" if "CHQ" in m_chq.group(1).upper() else "CLG"
        cheque_no = m_chq.group(2).strip()
        raw_party = m_chq.group(3).strip()
        party_segment = _TRAILING_REF_RE.sub("", raw_party).strip() or raw_party
    elif is_bank_charge:
        transfer_mode = "BANK_CHARGE"
    elif is_interest:
        transfer_mode = "SWEEP_FD"
    elif operating_category:
        transfer_mode = operating_category.upper()

    if cheque_no is None and ref_cheque_no and ref_cheque_no.strip().isdigit():
        cheque_no = ref_cheque_no.strip()

    ext_refs = extract_references(desc)
    trailing_nums = tuple(re.findall(r"\b(\d{3,6})\b", desc))

    return ParsedBankDescription(
        transfer_mode=transfer_mode,
        party_segment=party_segment,
        cheque_no=cheque_no,
        invoice_refs=ext_refs.all_refs,
        trailing_numbers=trailing_nums,
        is_bank_charge=is_bank_charge,
        is_regular_bank_charge=is_regular_charge,
        is_interest=is_interest,
        operating_category=operating_category,
    )
