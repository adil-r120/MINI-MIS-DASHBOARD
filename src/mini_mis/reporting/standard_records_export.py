"""Atomic CSV exporter for bonus standard_records.csv."""

from __future__ import annotations

import csv
import os
import tempfile
from pathlib import Path

from sqlalchemy import select

from mini_mis.config import paise_to_rupees, resolve_db_path
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import StandardRecord

STANDARD_RECORDS_COLUMNS: tuple[str, ...] = (
    "source",
    "source_id",
    "txn_date",
    "party_id",
    "direction",
    "amount",
    "category",
    "reference",
    "flags",
)


def export_standard_records_csv(
    output_dir: Path,
    rule_set_id: int,
    db_path: Path | None = None,
) -> Path:
    """Export active rule_set_id StandardRecords atomically to standard_records.csv."""
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "standard_records.csv"

    resolved_db = resolve_db_path(out_dir, db_path)
    engine = create_db_engine(resolved_db)
    try:
        with get_session_factory(engine)() as session:
            records = list(
                session.scalars(
                    select(StandardRecord)
                    .where(StandardRecord.rule_set_id == rule_set_id)
                    .order_by(StandardRecord.txn_date, StandardRecord.source, StandardRecord.source_id)
                ).all()
            )
    finally:
        engine.dispose()

    fd, tmp_name = tempfile.mkstemp(prefix=".std_", suffix=".tmp", dir=str(out_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(STANDARD_RECORDS_COLUMNS)
            for rec in records:
                writer.writerow(
                    [
                        rec.source,
                        rec.source_id,
                        rec.txn_date.isoformat(),
                        rec.party_id,
                        rec.direction,
                        f"{paise_to_rupees(rec.amount_paise):.2f}",
                        rec.category,
                        rec.reference,
                        rec.flags,
                    ]
                )
        os.replace(tmp_name, out_file)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return out_file
