"""Deterministic CSV exporters for matches.csv and exceptions.csv."""

from __future__ import annotations

import csv
from pathlib import Path

from sqlalchemy import select

from mini_mis.config import resolve_db_path
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import ExceptionRecord, ReconciliationLink

MATCHES_COLUMNS: tuple[str, ...] = (
    "match_id",
    "left_source",
    "left_id",
    "right_source",
    "right_id",
    "match_type",
    "confidence",
    "reason",
)

EXCEPTIONS_COLUMNS: tuple[str, ...] = (
    "source",
    "record_id",
    "exception_type",
    "note",
)


def export_matches_csv(output_dir: Path, db_path: Path | None = None) -> Path:
    """Export reconciliation_links to output_dir/matches.csv with exact company schema."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / "matches.csv"

    resolved_db = resolve_db_path(output_dir, db_path)
    engine = create_db_engine(resolved_db)
    try:
        with get_session_factory(engine)() as session:
            links = list(
                session.scalars(
                    select(ReconciliationLink).order_by(
                        ReconciliationLink.match_id,
                        ReconciliationLink.left_source,
                        ReconciliationLink.left_id,
                        ReconciliationLink.right_source,
                        ReconciliationLink.right_id,
                    )
                ).all()
            )
    finally:
        engine.dispose()

    with out_file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(MATCHES_COLUMNS)
        for ln in links:
            writer.writerow(
                [
                    ln.match_id,
                    ln.left_source,
                    ln.left_id,
                    ln.right_source,
                    ln.right_id,
                    ln.match_type,
                    ln.confidence,
                    ln.reason,
                ]
            )
    return out_file


def export_exceptions_csv(output_dir: Path, db_path: Path | None = None) -> Path:
    """Export exceptions to output_dir/exceptions.csv with exact company schema."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / "exceptions.csv"

    resolved_db = resolve_db_path(output_dir, db_path)
    engine = create_db_engine(resolved_db)
    try:
        with get_session_factory(engine)() as session:
            exceptions = list(
                session.scalars(
                    select(ExceptionRecord).order_by(
                        ExceptionRecord.source,
                        ExceptionRecord.record_id,
                    )
                ).all()
            )
    finally:
        engine.dispose()

    with out_file.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(EXCEPTIONS_COLUMNS)
        for exc in exceptions:
            writer.writerow([exc.source, exc.record_id, exc.exception_type, exc.note])
    return out_file
