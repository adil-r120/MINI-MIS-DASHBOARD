"""Transactional exception classification and persistence pipeline."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select

from mini_mis.config import resolve_db_path
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import (
    BankTransaction,
    ExceptionRecord,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.exceptions.amount_mismatch import detect_amount_mismatches
from mini_mis.exceptions.classifier import (
    build_coverage_index,
    resolve_exception_precedence,
)
from mini_mis.exceptions.duplicates import detect_duplicate_exceptions
from mini_mis.exceptions.review import detect_needs_review
from mini_mis.exceptions.unmatched import detect_unmatched_exceptions


@dataclass
class ExceptionReport:
    """Summary of classified exceptions persisted to SQLite."""

    db_path: Path
    total_exceptions: int
    by_source: dict[str, int]
    by_type: dict[str, int]


def run_exception_detection(
    output_dir: Path,
    db_path: Path | None = None,
) -> ExceptionReport:
    """Classify and idempotently persist exceptions from reconciliation results."""
    resolved_db = resolve_db_path(Path(output_dir), db_path)
    engine = create_db_engine(resolved_db)
    session_factory = get_session_factory(engine)

    try:
        with session_factory() as session:
            with session.begin():
                invoices = list(session.scalars(select(SapInvoice)).all())
                vouchers = list(session.scalars(select(TallyVoucher)).all())
                bank_txns = list(session.scalars(select(BankTransaction)).all())
                links = list(session.scalars(select(ReconciliationLink)).all())
                allocations = list(session.scalars(select(PaymentAllocation)).all())

                coverage = build_coverage_index(invoices, vouchers, bank_txns, links, allocations)

                dup_cands = detect_duplicate_exceptions(coverage)
                mismatch_cands = detect_amount_mismatches(coverage)

                higher_keys = {(c.source, c.record_id) for c in dup_cands + mismatch_cands}
                review_cands = detect_needs_review(coverage, already_flagged=higher_keys)

                all_higher_keys = higher_keys | {(c.source, c.record_id) for c in review_cands}
                unmatched_cands = detect_unmatched_exceptions(
                    coverage, already_flagged=all_higher_keys
                )

                final_exceptions = resolve_exception_precedence(
                    dup_cands + mismatch_cands + review_cands + unmatched_cands
                )

                session.execute(delete(ExceptionRecord))
                for exc in final_exceptions:
                    session.add(
                        ExceptionRecord(
                            source=exc.source,
                            record_id=exc.record_id,
                            exception_type=exc.exception_type,
                            note=exc.note,
                        )
                    )
    finally:
        engine.dispose()

    by_source = dict(Counter(e.source for e in final_exceptions))
    by_type = dict(Counter(e.exception_type for e in final_exceptions))
    return ExceptionReport(
        db_path=resolved_db,
        total_exceptions=len(final_exceptions),
        by_source=by_source,
        by_type=by_type,
    )
