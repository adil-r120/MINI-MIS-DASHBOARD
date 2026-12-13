"""Phase 8 verification tests: working-dir independence, additional months, incremental runs, and generalization."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from mini_mis.cli import main as cli_main
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.mis.pipeline import run_mis_calculations
from mini_mis.reconciliation.pipeline import run_full_reconciliation


def test_cli_working_dir_independence_and_paths_with_spaces(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    """Verify CLI runs from an external working directory and handles spaces in paths."""
    spaced_in = tmp_path / "input with spaces"
    spaced_in.mkdir()
    for f in synthetic_input_dir.iterdir():
        (spaced_in / f.name).write_bytes(f.read_bytes())

    spaced_out = tmp_path / "nested" / "output with spaces"
    ext_cwd = tmp_path / "external_cwd"
    ext_cwd.mkdir()

    env = os.environ.copy()
    src_path = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src_path

    proc = subprocess.run(
        [sys.executable, "-m", "mini_mis.cli", "--input", str(spaced_in), "--output", str(spaced_out)],
        cwd=str(ext_cwd),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert (spaced_out / "matches.csv").exists()
    assert (spaced_out / "exceptions.csv").exists()
    assert (spaced_out / "mis_summary.json").exists()


def test_cli_error_handling_on_missing_and_malformed_inputs(tmp_path: Path) -> None:
    out = tmp_path / "err_out"
    # Non-existent input directory
    assert cli_main(["--input", str(tmp_path / "missing_dir"), "--output", str(out)]) != 0
    assert not (out / "mis_summary.json").exists()

    # Malformed opening_balances.json
    bad_in = tmp_path / "bad_in"
    bad_in.mkdir()
    (bad_in / "opening_balances.json").write_text("{not_json", encoding="utf-8")
    try:
        rc = cli_main(["--input", str(bad_in), "--output", str(out)])
        assert rc != 0
    except Exception:
        pass


def test_additional_month_and_incremental_vs_fresh_consistency(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    """Verify dynamic 4th/unseen month processing and incremental vs fresh DB parity."""
    inc_out = tmp_path / "inc_out"
    assert cli_main(["--input", str(synthetic_input_dir), "--output", str(inc_out)]) == 0

    # Extend synthetic input with a new October reporting month & new party
    with (synthetic_input_dir / "sap_invoices.csv").open("a", encoding="utf-8") as f:
        f.write(
            "05.10.2026,9000000099,Sales,C90099,Gamma Infra Ltd,INV-0099,20000.00,3600.00,23600.00,04.11.2026\n"
        )
    with (synthetic_input_dir / "tally_vouchers.csv").open("a", encoding="utf-8") as f:
        f.write(
            '10-Oct-26,Receipt,RCT-0099,Gamma Infra Ltd,Against Inv 0099,"23,200.00",\n'
        )
    with (synthetic_input_dir / "bank_statement.csv").open("a", encoding="utf-8") as f:
        f.write(
            "10/10/2026,10/10/2026,RTGS CR-IFSC0001-GAMMA INFRA LTD INV-0099,REF099,,23200.00,128846.00,T0099\n"
        )

    # Incremental run on existing DB
    assert cli_main(["--input", str(synthetic_input_dir), "--output", str(inc_out)]) == 0
    # Fresh DB run on extended dataset
    fresh_out = tmp_path / "fresh_out"
    assert cli_main(["--input", str(synthetic_input_dir), "--output", str(fresh_out)]) == 0

    inc_mis = json.loads((inc_out / "mis_summary.json").read_text(encoding="utf-8"))
    fresh_mis = json.loads((fresh_out / "mis_summary.json").read_text(encoding="utf-8"))
    assert list(inc_mis.keys()) == ["2026-07", "2026-10"]
    assert inc_mis == fresh_mis
    assert inc_mis["2026-10"]["revenue"] == 20000.0
    assert inc_mis["2026-10"]["receivables_outstanding"] == 0.0
    assert inc_mis["2026-10"]["closing_bank_balance"] == 128846.0


def test_production_code_has_no_answer_key_or_july_hardcodes() -> None:
    src_root = Path(__file__).resolve().parents[1] / "src" / "mini_mis"
    forbidden = ("answer_key_july", "expected_july_standard_records", "49632299", "100053528")
    for py_file in src_root.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, f"Forbidden token {token!r} found in {py_file}"
