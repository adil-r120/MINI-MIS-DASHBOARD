"""End-to-end idempotent ingestion pipeline for Phase 2."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from mini_mis.config import resolve_db_path, rupees_to_paise
from mini_mis.database.connection import get_session_factory, init_db
from mini_mis.database.models import OpeningBalance
from mini_mis.ingestion.bank_loader import load_bank_statement
from mini_mis.ingestion.sap_loader import load_sap_invoices
from mini_mis.ingestion.tally_loader import load_tally_vouchers
from mini_mis.ingestion.validators import (
    IngestionValidationError,
    LoadStats,
    validate_bank_running_balance,
    validate_sap_arithmetic,
)


@dataclass
class IngestionReport:
    """Summary of an ingestion pipeline execution."""

    db_path: Path
    opening_balance_date: date
    opening_balance_paise: int
    sap_stats: LoadStats
    tally_stats: LoadStats
    bank_stats: LoadStats
    sap_arithmetic_discrepancies: list[dict[str, object]]
    bank_balance_discrepancies: list[dict[str, object]]


def load_opening_balance(session: Session, json_path: Path) -> OpeningBalance:
    """Load opening_balances.json idempotently."""
    if not json_path.exists():
        raise FileNotFoundError(f"Opening balances file not found: {json_path}")

    with json_path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)

    as_of_raw = data.get("as_of")
    tally_raw = data.get("tally_bank_ledger_opening_balance")
    bank_raw = data.get("bank_statement_opening_balance")
    if as_of_raw is None or tally_raw is None or bank_raw is None:
        raise IngestionValidationError(f"Missing required keys in {json_path.name}")

    as_of = date.fromisoformat(str(as_of_raw))
    tally_paise = rupees_to_paise(Decimal(str(tally_raw)))
    bank_paise = rupees_to_paise(Decimal(str(bank_raw)))
    note = data.get("note")

    existing = session.scalars(
        select(OpeningBalance).where(OpeningBalance.as_of_date == as_of)
    ).first()
    if existing is not None:
        if (
            existing.tally_opening_balance_paise != tally_paise
            or existing.bank_opening_balance_paise != bank_paise
        ):
            raise IngestionValidationError(
                f"Conflicting opening balance for {as_of} in {json_path.name}"
            )
        return existing

    ob = OpeningBalance(
        as_of_date=as_of,
        tally_opening_balance_paise=tally_paise,
        bank_opening_balance_paise=bank_paise,
        note=str(note) if note is not None else None,
        source_file=json_path.name,
    )
    session.add(ob)
    session.flush()
    return ob


def run_ingestion(
    input_dir: Path,
    output_dir: Path,
    db_path: Path | None = None,
) -> IngestionReport:
    """Initialize SQLite schema and idempotently ingest all source files from input_dir."""
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    resolved_db = resolve_db_path(output_dir, db_path)
    engine = init_db(resolved_db)
    session_factory = get_session_factory(engine)

    try:
        with session_factory() as session:
            with session.begin():
                ob = load_opening_balance(session, input_dir / "opening_balances.json")
                sap_stats = load_sap_invoices(session, input_dir / "sap_invoices.csv")
                tally_stats = load_tally_vouchers(session, input_dir / "tally_vouchers.csv")
                bank_stats = load_bank_statement(session, input_dir / "bank_statement.csv")

            sap_discrepancies = validate_sap_arithmetic(session)
            bank_discrepancies = validate_bank_running_balance(session)
    finally:
        engine.dispose()

    return IngestionReport(
        db_path=resolved_db,
        opening_balance_date=ob.as_of_date,
        opening_balance_paise=ob.bank_opening_balance_paise,
        sap_stats=sap_stats,
        tally_stats=tally_stats,
        bank_stats=bank_stats,
        sap_arithmetic_discrepancies=sap_discrepancies,
        bank_balance_discrepancies=bank_discrepancies,
    )
