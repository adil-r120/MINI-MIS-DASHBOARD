"""CLI entrypoint for the Zenalyst Mini MIS Dashboard (`run --input ... --output ... [--rules ...]`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from mini_mis.config import paise_to_rupees
from mini_mis.exceptions.pipeline import run_exception_detection
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.mis.pipeline import run_mis_calculations
from mini_mis.reconciliation.pipeline import run_full_reconciliation
from mini_mis.reporting.csv_export import export_exceptions_csv, export_matches_csv
from mini_mis.reporting.json_export import export_mis_summary_json
from mini_mis.reporting.standard_records_export import export_standard_records_csv
from mini_mis.rules.llm_provider import RuleCompilationError
from mini_mis.rules.pipeline import run_bonus_rule_engine
from mini_mis.rules.validator import RuleValidationError


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="run",
        description="Zenalyst Mini MIS Dashboard — Financial Reconciliation, MIS & Bonus Rule CLI",
    )
    parser.add_argument(
        "--input",
        required=True,
        type=Path,
        help="Path to input folder containing SAP, Tally, Bank CSVs and opening_balances.json",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Path to output folder for database, matches.csv, exceptions.csv, and mis_summary.json",
    )
    parser.add_argument(
        "--rules",
        required=False,
        default=None,
        type=Path,
        help="Optional path to natural-language rules markdown file for bonus standard_records.csv",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the core pipeline and optional bonus AI rule engine."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.input.exists() or not args.input.is_dir():
        print(f"Error: input folder does not exist: {args.input}", file=sys.stderr)
        return 1

    if args.rules is not None and not args.rules.exists():
        print(f"Error: rules file does not exist: {args.rules}", file=sys.stderr)
        return 1

    ing_report = run_ingestion(input_dir=args.input, output_dir=args.output)
    rec_report = run_full_reconciliation(output_dir=args.output, db_path=ing_report.db_path)
    exc_report = run_exception_detection(output_dir=args.output, db_path=ing_report.db_path)
    mis_report = run_mis_calculations(output_dir=args.output, db_path=ing_report.db_path)

    matches_path = export_matches_csv(output_dir=args.output, db_path=ing_report.db_path)
    exceptions_path = export_exceptions_csv(output_dir=args.output, db_path=ing_report.db_path)
    mis_path = export_mis_summary_json(mis_report, output_dir=args.output)

    print("Zenalyst Mini MIS — Core Pipeline Complete")
    print(f"Database: {ing_report.db_path}")
    print(
        f"Opening Balance ({ing_report.opening_balance_date}): "
        f"INR {paise_to_rupees(ing_report.opening_balance_paise):,.2f}"
    )
    for stats in (ing_report.sap_stats, ing_report.tally_stats, ing_report.bank_stats):
        print(
            f"  [{stats.source}] total={stats.total_rows}, "
            f"inserted={stats.inserted}, unchanged={stats.unchanged}, "
            f"conflicts={len(stats.conflicts)}"
        )

    print(
        f"Reconciliation: total_links={rec_report.total_links} "
        f"(sap_tally={rec_report.sap_tally_links}, tally_bank={rec_report.tally_bank_links}), "
        f"exact={rec_report.exact_links}, fuzzy={rec_report.fuzzy_links}, "
        f"review={rec_report.review_links}, allocations={rec_report.allocations_count}"
    )
    print(
        f"Exceptions: total={exc_report.total_exceptions}, "
        f"by_source={exc_report.by_source}, by_type={exc_report.by_type}"
    )
    months_str = ", ".join(e.period.key for e in mis_report.entries)
    print(f"MIS Months Computed: [{months_str}]")
    print(f"Exported: {matches_path}, {exceptions_path}, {mis_path}")

    if args.rules is not None:
        try:
            bonus_report = run_bonus_rule_engine(
                output_dir=args.output,
                rules_path=args.rules,
                db_path=ing_report.db_path,
            )
            std_path = export_standard_records_csv(
                output_dir=args.output,
                rule_set_id=bonus_report.rule_set_id,
                db_path=ing_report.db_path,
            )
        except (RuleCompilationError, RuleValidationError, FileNotFoundError) as exc:
            print(f"Error in bonus rule engine: {exc}", file=sys.stderr)
            return 1

        print(
            f"Bonus Rule Engine: rule_set_id={bonus_report.rule_set_id}, "
            f"from_cache={bonus_report.from_cache}, model={bonus_report.compiler_model}, "
            f"status={bonus_report.validation_status}, total_records={bonus_report.total_records}, "
            f"by_source={bonus_report.by_source}"
        )
        print(f"Exported Bonus: {std_path}, {bonus_report.compiled_artifact_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
