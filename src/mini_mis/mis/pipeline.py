"""Read-only database pipeline for monthly MIS calculation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from mini_mis.config import resolve_db_path
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import (
    BankTransaction,
    OpeningBalance,
    Party,
    PaymentAllocation,
    ReconciliationLink,
    SapInvoice,
    TallyVoucher,
)
from mini_mis.mis.calculator import MonthlyMisEntry, compute_monthly_mis


@dataclass
class MisReport:
    """Summary of computed monthly MIS entries."""

    db_path: Path
    entries: list[MonthlyMisEntry]

    def to_summary_dict(self) -> dict[str, dict[str, object]]:
        """Return the complete YYYY-MM keyed dictionary for mis_summary.json."""
        return {entry.period.key: entry.to_json_dict() for entry in self.entries}


def run_mis_calculations(
    output_dir: Path,
    db_path: Path | None = None,
) -> MisReport:
    """Read normalized & reconciled tables and compute monthly MIS summaries."""
    resolved_db = resolve_db_path(Path(output_dir), db_path)
    engine = create_db_engine(resolved_db)
    try:
        with get_session_factory(engine)() as session:
            opening = session.scalars(
                select(OpeningBalance).order_by(OpeningBalance.as_of_date)
            ).first()
            invoices = list(session.scalars(select(SapInvoice)).all())
            vouchers = list(session.scalars(select(TallyVoucher)).all())
            bank_txns = list(session.scalars(select(BankTransaction)).all())
            parties = list(session.scalars(select(Party)).all())
            links = list(session.scalars(select(ReconciliationLink)).all())
            allocations = list(session.scalars(select(PaymentAllocation)).all())
    finally:
        engine.dispose()

    entries = compute_monthly_mis(
        opening_balance=opening,
        invoices=invoices,
        vouchers=vouchers,
        bank_txns=bank_txns,
        parties=parties,
        links=links,
        allocations=allocations,
    )
    return MisReport(db_path=resolved_db, entries=entries)
