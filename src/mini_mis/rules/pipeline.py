"""Bonus AI rule engine orchestration and SQLite persistence."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select

from mini_mis.config import resolve_db_path
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import (
    BankTransaction,
    Party,
    ReconciliationLink,
    RuleProvenance,
    SapInvoice,
    StandardRecord,
    TallyVoucher,
)
from mini_mis.rules.compiler import compile_or_load_rules
from mini_mis.rules.executor import execute_rules_on_records
from mini_mis.rules.llm_provider import RuleCompilerProvider


@dataclass
class BonusRuleReport:
    """Summary of a bonus rule compilation and standardization run."""

    db_path: Path
    rule_set_id: int
    rules_hash: str
    from_cache: bool
    compiler_model: str
    validation_status: str
    compiled_artifact_path: Path | None
    total_records: int
    by_source: dict[str, int]


def run_bonus_rule_engine(
    output_dir: Path,
    rules_path: Path,
    db_path: Path | None = None,
    *,
    provider: RuleCompilerProvider | None = None,
) -> BonusRuleReport:
    """Compile/load rules once, execute deterministically, and persist StandardRecords + provenance."""
    out_dir = Path(output_dir)
    resolved_db = resolve_db_path(out_dir, db_path)
    engine = create_db_engine(resolved_db)
    session_factory = get_session_factory(engine)

    try:
        with session_factory() as session:
            with session.begin():
                comp = compile_or_load_rules(
                    session, Path(rules_path), out_dir, provider=provider
                )
                invoices = list(session.scalars(select(SapInvoice)).all())
                vouchers = list(session.scalars(select(TallyVoucher)).all())
                bank_txns = list(session.scalars(select(BankTransaction)).all())
                parties = list(session.scalars(select(Party)).all())
                links = list(session.scalars(select(ReconciliationLink)).all())

                evaluated = execute_rules_on_records(
                    ruleset=comp.compiled_rules,
                    invoices=invoices,
                    vouchers=vouchers,
                    bank_txns=bank_txns,
                    parties=parties,
                    links=links,
                )

                # Idempotent replacement for active rule_set_id
                session.execute(
                    delete(StandardRecord).where(StandardRecord.rule_set_id == comp.rule_set_id)
                )
                session.execute(
                    delete(RuleProvenance).where(RuleProvenance.rule_set_id == comp.rule_set_id)
                )

                for rec in evaluated:
                    session.add(
                        StandardRecord(
                            rule_set_id=comp.rule_set_id,
                            source=rec.source,
                            source_id=rec.source_id,
                            txn_date=rec.txn_date,
                            party_id=rec.party_id,
                            direction=rec.direction,
                            amount_paise=rec.amount_paise,
                            category=rec.category,
                            reference=rec.reference,
                            flags=rec.flags,
                        )
                    )
                    for target_field, rule_id, explanation in rec.provenance:
                        session.add(
                            RuleProvenance(
                                rule_set_id=comp.rule_set_id,
                                source=rec.source,
                                source_id=rec.source_id,
                                target_field=target_field,
                                rule_id=rule_id,
                                explanation=explanation,
                            )
                        )
    finally:
        engine.dispose()

    by_source = dict(Counter(r.source for r in evaluated))
    return BonusRuleReport(
        db_path=resolved_db,
        rule_set_id=comp.rule_set_id,
        rules_hash=comp.rules_hash,
        from_cache=comp.from_cache,
        compiler_model=comp.compiler_model,
        validation_status=comp.validation.status,
        compiled_artifact_path=comp.compiled_artifact_path,
        total_records=len(evaluated),
        by_source=by_source,
    )
