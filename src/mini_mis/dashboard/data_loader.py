"""Read-only loader and validator for mis_summary.json, exceptions.csv, and SQLite dates."""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mini_mis.config import DEFAULT_DB_FILENAME
from mini_mis.reporting.csv_export import EXCEPTIONS_COLUMNS

_MONTH_KEY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_VALID_SOURCES = frozenset({"sap", "tally", "bank"})
_VALID_EXCEPTION_TYPES = frozenset(
    {"unmatched", "duplicate", "amount_mismatch", "needs_review"}
)
_REQUIRED_NUMERIC_MIS_FIELDS: tuple[str, ...] = (
    "revenue",
    "expenses",
    "net_cash_flow",
    "closing_bank_balance",
    "receivables_outstanding",
    "payables_outstanding",
    "unreconciled_amount",
)


class DashboardDataError(ValueError):
    """Raised when required generated MIS outputs are missing or invalid."""


@dataclass(frozen=True)
class ExceptionItem:
    """Exception row enriched with resolved source-record date for month filtering."""

    source: str
    record_id: str
    exception_type: str
    note: str
    record_date: date | None
    month_key: str | None


@dataclass(frozen=True)
class DashboardData:
    """Validated, read-only data bundle powering the Streamlit dashboard."""

    output_dir: Path
    months: tuple[str, ...]
    mis_by_month: dict[str, dict[str, object]]
    exceptions: tuple[ExceptionItem, ...]
    warnings: tuple[str, ...]


def _validate_number(val: object, *, field: str, month: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise DashboardDataError(
            f"Invalid numeric value for '{field}' in month '{month}': {val!r}"
        )
    fval = float(val)
    if not math.isfinite(fval):
        raise DashboardDataError(
            f"Non-finite numeric value for '{field}' in month '{month}': {val!r}"
        )
    return fval


def _validate_mis_json(mis_path: Path) -> tuple[tuple[str, ...], dict[str, dict[str, object]]]:
    if not mis_path.exists():
        raise DashboardDataError(
            f"Generated MIS output was not found at '{mis_path}'. "
            "Run the core processing command first: run --input <folder> --output <folder>"
        )
    try:
        raw = json.loads(mis_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DashboardDataError(f"Invalid JSON in '{mis_path}': {exc}") from exc

    if not isinstance(raw, dict) or not raw:
        raise DashboardDataError(f"'{mis_path}' must contain at least one reporting month.")

    validated: dict[str, dict[str, object]] = {}
    for ym, entry in raw.items():
        if not isinstance(ym, str) or not _MONTH_KEY_RE.match(ym):
            raise DashboardDataError(f"Invalid reporting month key in '{mis_path}': {ym!r}")
        if not isinstance(entry, dict):
            raise DashboardDataError(f"Month '{ym}' entry must be a JSON object.")

        for field in _REQUIRED_NUMERIC_MIS_FIELDS:
            if field not in entry:
                raise DashboardDataError(f"Missing required MIS field '{field}' in month '{ym}'.")
            _validate_number(entry[field], field=field, month=ym)

        if "unreconciled_count" not in entry:
            raise DashboardDataError(f"Missing required MIS field 'unreconciled_count' in '{ym}'.")
        uc = entry["unreconciled_count"]
        if isinstance(uc, bool) or not isinstance(uc, int):
            raise DashboardDataError(
                f"Field 'unreconciled_count' in '{ym}' must be an integer, got {uc!r}"
            )

        if "top_5_vendors" not in entry or not isinstance(entry["top_5_vendors"], list):
            raise DashboardDataError(f"Missing or invalid 'top_5_vendors' list in '{ym}'.")
        for idx, v_item in enumerate(entry["top_5_vendors"]):
            if not isinstance(v_item, dict) or "vendor" not in v_item or "net_amount" not in v_item:
                raise DashboardDataError(f"Invalid vendor item #{idx + 1} in '{ym}'.")
            if not isinstance(v_item["vendor"], str):
                raise DashboardDataError(f"Invalid vendor name in '{ym}': {v_item['vendor']!r}")
            _validate_number(v_item["net_amount"], field=f"top_5_vendors[{idx}].net_amount", month=ym)

        validated[ym] = entry

    months_ordered = tuple(sorted(validated.keys()))
    return months_ordered, validated


def _load_source_dates(db_path: Path) -> tuple[dict[tuple[str, str], date], str | None]:
    """Read-only lookup of source record dates from SQLite."""
    if not db_path.exists():
        return {}, (
            f"SQLite database '{db_path}' was not found; exception dates cannot be resolved "
            "and all exceptions will be shown as unresolved."
        )

    uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
    date_map: dict[tuple[str, str], date] = {}
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        for doc_no, p_date in conn.execute("SELECT document_no, posting_date FROM sap_invoices"):
            date_map[("sap", doc_no)] = date.fromisoformat(str(p_date))
        for vno, v_date in conn.execute("SELECT voucher_no, voucher_date FROM tally_vouchers"):
            date_map[("tally", vno)] = date.fromisoformat(str(v_date))
        for tid, t_date in conn.execute("SELECT txn_id, txn_date FROM bank_transactions"):
            date_map[("bank", tid)] = date.fromisoformat(str(t_date))
    except Exception as exc:
        return {}, f"Could not read exception dates from '{db_path}': {exc}"
    finally:
        if conn is not None:
            conn.close()

    return date_map, None


def _load_exceptions(
    exc_path: Path,
    date_map: dict[tuple[str, str], date],
) -> tuple[tuple[ExceptionItem, ...], list[str]]:
    if not exc_path.exists():
        raise DashboardDataError(
            f"Generated exceptions file was not found at '{exc_path}'. "
            "Run the core processing command first: run --input <folder> --output <folder>"
        )

    warnings: list[str] = []
    items: list[ExceptionItem] = []
    with exc_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames or tuple(reader.fieldnames) != EXCEPTIONS_COLUMNS:
            raise DashboardDataError(
                f"Invalid exceptions.csv columns in '{exc_path}': expected {EXCEPTIONS_COLUMNS}, "
                f"got {tuple(reader.fieldnames or ())}"
            )
        for row_num, row in enumerate(reader, start=2):
            src = (row.get("source") or "").strip()
            rid = (row.get("record_id") or "").strip()
            etype = (row.get("exception_type") or "").strip()
            note = (row.get("note") or "").strip()

            if src not in _VALID_SOURCES:
                raise DashboardDataError(f"Row {row_num} in '{exc_path}': invalid source '{src}'")
            if etype not in _VALID_EXCEPTION_TYPES:
                raise DashboardDataError(
                    f"Row {row_num} in '{exc_path}': invalid exception_type '{etype}'"
                )
            if not rid:
                raise DashboardDataError(f"Row {row_num} in '{exc_path}': blank record_id")

            rec_date = date_map.get((src, rid))
            ym = rec_date.strftime("%Y-%m") if rec_date is not None else None
            if rec_date is None:
                warnings.append(f"Could not resolve date for {src} record '{rid}'.")

            items.append(
                ExceptionItem(
                    source=src,
                    record_id=rid,
                    exception_type=etype,
                    note=note,
                    record_date=rec_date,
                    month_key=ym,
                )
            )

    return tuple(items), warnings


def load_dashboard_data(
    output_dir: Path,
    db_path: Path | None = None,
) -> DashboardData:
    """Load and validate all dashboard inputs without modifying any source or output files."""
    out_dir = Path(output_dir)
    mis_path = out_dir / "mis_summary.json"
    exc_path = out_dir / "exceptions.csv"
    resolved_db = Path(db_path) if db_path is not None else (out_dir / DEFAULT_DB_FILENAME)

    months, mis_by_month = _validate_mis_json(mis_path)
    date_map, db_warning = _load_source_dates(resolved_db)
    exceptions, exc_warnings = _load_exceptions(exc_path, date_map)

    all_warnings: list[str] = []
    if db_warning:
        all_warnings.append(db_warning)
    all_warnings.extend(exc_warnings)

    return DashboardData(
        output_dir=out_dir,
        months=months,
        mis_by_month=mis_by_month,
        exceptions=exceptions,
        warnings=tuple(all_warnings),
    )
