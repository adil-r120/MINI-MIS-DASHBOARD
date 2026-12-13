"""Deterministic rule executor converting SAP, Tally, and Bank records to StandardRecords."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from mini_mis.config import paise_to_rupees
from mini_mis.database.models import (
    BankTransaction,
    Party,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.reconciliation.bank_reference_extraction import parse_bank_description
from mini_mis.rules.conditions import evaluate_condition_group
from mini_mis.rules.models import CompiledRuleSet
from mini_mis.rules.reference_mapping import (
    build_party_invoice_lookup,
    extract_standardized_references,
)


@dataclass(frozen=True)
class EvaluatedStandardRecord:
    """In-memory standardized record with field-level rule provenance."""

    source: str
    source_id: str
    txn_date: Any
    party_id: str
    direction: str
    amount_paise: int
    category: str
    reference: str
    flags: str
    provenance: tuple[tuple[str, str, str], ...]  # (target_field, rule_id, explanation)


def _resolve_direction(source: str, ctx: dict[str, Any], ruleset: CompiledRuleSet) -> tuple[str, str]:
    for dr in ruleset.direction_rules:
        if dr.source != source:
            continue
        val = str(ctx.get(dr.source_field, "")).strip()
        if dr.equals is None or val.lower() == dr.equals.strip().lower():
            return dr.direction, dr.rule_id
    # Fallback based on standard accounting conventions
    return str(ctx["direction"]), "default_direction"


def execute_rules_on_records(
    *,
    ruleset: CompiledRuleSet,
    invoices: Sequence[SapInvoice],
    vouchers: Sequence[TallyVoucher],
    bank_txns: Sequence[BankTransaction],
    parties: Sequence[Party],
    links: Sequence[ReconciliationLink],
) -> list[EvaluatedStandardRecord]:
    """Deterministically apply a validated CompiledRuleSet to all source records."""
    parties_by_id = {p.party_id: p for p in parties}
    refs_by_party, by_party_num = build_party_invoice_lookup(invoices)

    # Build reconciliation-supported party lookup for Tally and Bank if resolved_party_id was blank
    sap_party_by_id = {inv.document_no: inv.party_id for inv in invoices}
    tally_to_sap_party: dict[str, str] = {}
    for ln in links:
        if ln.left_source == "sap" and ln.right_source == "tally" and ln.match_type != "review":
            pid = sap_party_by_id.get(ln.left_id)
            if pid:
                tally_to_sap_party[ln.right_id] = pid

    tally_party_by_vno = {
        v.voucher_no: (v.resolved_party_id or tally_to_sap_party.get(v.voucher_no, ""))
        for v in vouchers
    }
    bank_to_tally_party: dict[str, str] = {}
    for ln in links:
        if ln.left_source == "tally" and ln.right_source == "bank" and ln.match_type != "review":
            pid = tally_party_by_vno.get(ln.left_id, "")
            if pid:
                bank_to_tally_party[ln.right_id] = pid

    ordered_categories = sorted(ruleset.category_rules, key=lambda r: (r.priority, r.rule_id))
    results: list[EvaluatedStandardRecord] = []

    def _evaluate_one(
        *,
        source: str,
        source_id: str,
        txn_date: Any,
        party_id: str,
        raw_direction: str,
        amount_paise: int,
        text_fields: list[str],
        extra_ctx: dict[str, Any],
        sap_own_ref: str | None = None,
    ) -> EvaluatedStandardRecord:
        party_obj = parties_by_id.get(party_id)
        party_type = party_obj.party_type if party_obj else ""
        party_name = party_obj.party_name if party_obj else ""

        refs = extract_standardized_references(
            source=source,
            text_fields=text_fields,
            party_id=party_id,
            ref_cfg=ruleset.reference_rule,
            refs_by_party=refs_by_party,
            by_party_num=by_party_num,
            sap_own_reference=sap_own_ref,
        )
        ref_str = ruleset.reference_rule.separator.join(refs)

        ctx: dict[str, Any] = {
            "source": source,
            "direction": raw_direction,
            "amount": float(paise_to_rupees(amount_paise)),
            "has_party": bool(party_id),
            "party_type": party_type,
            "party_name": party_name,
            "text": " ".join(
                t for t in ([party_name, *text_fields] if source == "sap" else text_fields) if t
            ),
            "has_reference": bool(refs),
            "reference_count": len(refs),
            **extra_ctx,
        }

        direction, dir_rule_id = _resolve_direction(source, ctx, ruleset)
        ctx["direction"] = direction

        assigned_cat = ruleset.default_category
        cat_rule_id = "default_category"
        cat_expl = "Fallback default category"
        for cr in ordered_categories:
            if source not in cr.sources:
                continue
            if evaluate_condition_group(cr.condition, ctx):
                assigned_cat = cr.category
                cat_rule_id = cr.rule_id
                cat_expl = cr.description or f"Matched category rule {cr.rule_id}"
                break

        matched_flags: set[str] = set()
        flag_prov: list[str] = []
        for fr in ruleset.flag_rules:
            if source not in fr.sources:
                continue
            if evaluate_condition_group(fr.condition, ctx):
                matched_flags.add(fr.flag_name)
                flag_prov.append(fr.rule_id)

        flags_str = ";".join(sorted(matched_flags))
        prov = (
            ("direction", dir_rule_id, f"Assigned direction '{direction}'"),
            ("amount", f"{source}_amount", f"Selected positive amount {paise_to_rupees(amount_paise):.2f}"),
            ("party_id", ruleset.party_rule.rule_id, f"Resolved party_id='{party_id}'"),
            ("category", cat_rule_id, cat_expl),
            ("reference", ruleset.reference_rule.rule_id, f"Extracted '{ref_str}'"),
            ("flags", ",".join(sorted(flag_prov)) or "none", f"Flags='{flags_str}'"),
        )

        return EvaluatedStandardRecord(
            source=source,
            source_id=source_id,
            txn_date=txn_date,
            party_id=party_id,
            direction=direction,
            amount_paise=abs(amount_paise),
            category=assigned_cat,
            reference=ref_str,
            flags=flags_str,
            provenance=prov,
        )

    for inv in sorted(invoices, key=lambda x: (x.posting_date, x.document_no)):
        raw_dir = "in" if inv.document_type == "Sales" else "out"
        results.append(
            _evaluate_one(
                source="sap",
                source_id=inv.document_no,
                txn_date=inv.posting_date,
                party_id=inv.party_id,
                raw_direction=raw_dir,
                amount_paise=inv.gross_amount_paise,
                text_fields=[inv.reference],
                extra_ctx={
                    "document_type": inv.document_type,
                    "voucher_type": "",
                    "narration": "",
                    "description": "",
                    "party_ledger": "",
                    "ref_cheque_no": "",
                    "transfer_mode": "",
                },
                sap_own_ref=inv.reference,
            )
        )

    for v in sorted(vouchers, key=lambda x: (x.voucher_date, x.voucher_no)):
        raw_dir = "in" if v.debit_paise is not None else "out"
        pid = v.resolved_party_id or tally_to_sap_party.get(v.voucher_no, "")
        results.append(
            _evaluate_one(
                source="tally",
                source_id=v.voucher_no,
                txn_date=v.voucher_date,
                party_id=pid,
                raw_direction=raw_dir,
                amount_paise=v.amount_paise,
                text_fields=[v.party_ledger, v.narration],
                extra_ctx={
                    "document_type": "",
                    "voucher_type": v.voucher_type,
                    "narration": v.narration,
                    "description": "",
                    "party_ledger": v.party_ledger,
                    "ref_cheque_no": "",
                    "transfer_mode": "",
                },
            )
        )

    for b in sorted(bank_txns, key=lambda x: (x.txn_date, x.source_row_order)):
        raw_dir = "in" if b.credit_paise is not None else "out"
        pid = b.resolved_party_id or bank_to_tally_party.get(b.txn_id, "")
        parsed = parse_bank_description(b.description, b.ref_cheque_no)
        results.append(
            _evaluate_one(
                source="bank",
                source_id=b.txn_id,
                txn_date=b.txn_date,
                party_id=pid,
                raw_direction=raw_dir,
                amount_paise=b.amount_paise,
                text_fields=[b.description, b.ref_cheque_no or ""],
                extra_ctx={
                    "document_type": "",
                    "voucher_type": "",
                    "narration": "",
                    "description": b.description,
                    "party_ledger": "",
                    "ref_cheque_no": b.ref_cheque_no or "",
                    "transfer_mode": parsed.transfer_mode,
                },
            )
        )

    return results
