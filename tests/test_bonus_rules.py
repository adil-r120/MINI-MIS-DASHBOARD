"""Automated tests for Phase 9 Bonus AI Rule Engine (compiler, validator, executor, CLI)."""

from __future__ import annotations

import csv
import hashlib
from pathlib import Path

import pytest
from sqlalchemy import func, select

from mini_mis.cli import main as cli_main
from mini_mis.database.connection import create_db_engine, get_session_factory
from mini_mis.database.models import RuleProvenance, RuleSet
from mini_mis.exceptions.pipeline import run_exception_detection
from mini_mis.ingestion.pipeline import run_ingestion
from mini_mis.reconciliation.pipeline import run_full_reconciliation
from mini_mis.reporting.standard_records_export import (
    STANDARD_RECORDS_COLUMNS,
    export_standard_records_csv,
)
from mini_mis.rules.models import (
    AmountRule,
    CategoryRule,
    CompiledRuleSet,
    Condition,
    ConditionGroup,
    DirectionRule,
    FlagRule,
    PartyRuleConfig,
    ReferenceRuleConfig,
)
from mini_mis.rules.pipeline import run_bonus_rule_engine
from mini_mis.rules.validator import RuleValidationError, validate_rule_set

COMPANY_DATA_DIR = Path(__file__).resolve().parents[1] / "Zenalyst_MIS_Assignment_Data"
BONUS_DIR = Path(__file__).resolve().parents[1] / "1_add_to_candidate_data_folder" / "bonus"


class _CountingProvider:
    def __init__(self, ruleset: CompiledRuleSet) -> None:
        self.model_name = "mock-test-model"
        self._ruleset = ruleset
        self.calls = 0

    def compile_rules(self, rules_markdown: str) -> CompiledRuleSet:
        self.calls += 1
        return self._ruleset


def _basic_ruleset(
    *,
    sales_cat: str = "Sales_Rev",
    high_threshold: float = 10000.0,
    high_flag: str = "large_txn",
    cust_prefix: str = "INV-",
) -> CompiledRuleSet:
    return CompiledRuleSet(
        schema_version="1.0",
        direction_rules=[
            DirectionRule(rule_id="d1", source="sap", source_field="document_type", equals="Sales", direction="in"),
            DirectionRule(rule_id="d2", source="sap", source_field="document_type", equals="Purchase", direction="out"),
        ],
        amount_rules=[
            AmountRule(rule_id="a1", source="sap", amount_field="gross_amount"),
            AmountRule(rule_id="a2", source="tally", amount_field="voucher_amount"),
            AmountRule(rule_id="a3", source="bank", amount_field="txn_amount"),
        ],
        party_rule=PartyRuleConfig(),
        reference_rule=ReferenceRuleConfig(customer_prefix=cust_prefix),
        category_rules=[
            CategoryRule(
                rule_id="c1", priority=10, description="Sales",
                sources=["sap"],
                condition=ConditionGroup(all=[Condition(field="document_type", op="eq", value="Sales")]),
                category=sales_cat,
            ),
            CategoryRule(
                rule_id="c2", priority=20, description="Purchase",
                sources=["sap"],
                condition=ConditionGroup(all=[Condition(field="document_type", op="eq", value="Purchase")]),
                category="Vendor_Spend",
            ),
            CategoryRule(
                rule_id="c3", priority=30, description="Bank charge",
                sources=["tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="text", op="any_keyword", value=["charge"])]),
                category="Bank_Fee",
            ),
        ],
        flag_rules=[
            FlagRule(
                rule_id="f1", flag_name=high_flag,
                sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="amount", op="gte", value=high_threshold)]),
            ),
            FlagRule(
                rule_id="f2", flag_name="alpha_flag",
                sources=["sap"],
                condition=ConditionGroup(all=[Condition(field="document_type", op="eq", value="Sales")]),
            ),
        ],
    )


def test_rule_validator_rejects_unsafe_or_contradictory_rules() -> None:
    bad_op = CompiledRuleSet(
        category_rules=[
            CategoryRule(
                rule_id="bad1", priority=1,
                condition=ConditionGroup(all=[Condition(field="amount", op="eval_exec", value="1")]),
                category="X",
            )
        ]
    )
    with pytest.raises(RuleValidationError, match="unsupported operator"):
        validate_rule_set(bad_op)

    bad_regex = CompiledRuleSet(
        category_rules=[
            CategoryRule(
                rule_id="bad2", priority=1,
                condition=ConditionGroup(all=[Condition(field="text", op="regex", value="[unclosed")]),
                category="X",
            )
        ]
    )
    with pytest.raises(RuleValidationError, match="invalid regex"):
        validate_rule_set(bad_regex)

    conflict = CompiledRuleSet(
        category_rules=[
            CategoryRule(rule_id="r1", priority=1, sources=["sap"], category="CatA"),
            CategoryRule(rule_id="r2", priority=1, sources=["sap"], category="CatB"),
        ]
    )
    with pytest.raises(RuleValidationError, match="Contradictory category"):
        validate_rule_set(conflict)


def test_compilation_caching_changed_rules_and_provenance(
    synthetic_input_dir: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    ing = run_ingestion(synthetic_input_dir, out)
    run_full_reconciliation(out, db_path=ing.db_path)

    rules_file = tmp_path / "rules_v1.md"
    rules_file.write_text("1. Sales are Sales_Rev.\n2. >= 10000 is large_txn.", encoding="utf-8")

    prov1 = _CountingProvider(_basic_ruleset(sales_cat="Sales_Rev", high_threshold=10000.0, high_flag="large_txn"))
    rep1 = run_bonus_rule_engine(out, rules_file, db_path=ing.db_path, provider=prov1)
    assert rep1.from_cache is False
    assert prov1.calls == 1
    assert rep1.total_records == 9
    assert (out / "compiled_rules.json").exists()

    # Second run with same rules must hit cache and make 0 LLM calls
    rep2 = run_bonus_rule_engine(out, rules_file, db_path=ing.db_path, provider=prov1)
    assert rep2.from_cache is True
    assert prov1.calls == 1

    std1 = export_standard_records_csv(out, rep1.rule_set_id, db_path=ing.db_path)
    with std1.open("r", encoding="utf-8") as f:
        rows1 = list(csv.DictReader(f))
        assert tuple(rows1[0].keys()) == STANDARD_RECORDS_COLUMNS
    sap_sales = next(r for r in rows1 if r["source"] == "sap" and r["source_id"] == "9000000001")
    assert sap_sales["category"] == "Sales_Rev"
    assert sap_sales["flags"] == "alpha_flag;large_txn"  # Sorted semicolon-separated

    # Change rules: rename category, raise threshold above 11800, change prefix to BILL-
    rules_file.write_text("1. Sales are Top_Line.\n2. >= 50000 is mega_txn.\n3. Prefix BILL-", encoding="utf-8")
    prov2 = _CountingProvider(
        _basic_ruleset(sales_cat="Top_Line", high_threshold=50000.0, high_flag="mega_txn", cust_prefix="BILL-")
    )
    rep3 = run_bonus_rule_engine(out, rules_file, db_path=ing.db_path, provider=prov2)
    assert rep3.from_cache is False
    assert rep3.rule_set_id != rep1.rule_set_id

    std2 = export_standard_records_csv(out, rep3.rule_set_id, db_path=ing.db_path)
    with std2.open("r", encoding="utf-8") as f:
        rows2 = list(csv.DictReader(f))
    assert len(rows2) == 9  # Active rule set only, no duplicate rows across rule versions
    sap_sales2 = next(r for r in rows2 if r["source"] == "sap" and r["source_id"] == "9000000001")
    assert sap_sales2["category"] == "Top_Line"
    assert sap_sales2["flags"] == "alpha_flag"  # mega_txn threshold 50000 not met
    tally_rct = next(r for r in rows2 if r["source"] == "tally" and r["source_id"] == "RCT-0001")
    assert tally_rct["reference"] == ""  # Customer prefix changed to BILL-, so INV-0001 not matched

    # Verify provenance stored in SQLite
    engine = create_db_engine(ing.db_path)
    try:
        with get_session_factory(engine)() as s:
            assert s.scalar(select(func.count(RuleSet.id))) == 2
            prov_rows = s.scalars(
                select(RuleProvenance).where(
                    RuleProvenance.rule_set_id == rep3.rule_set_id,
                    RuleProvenance.source == "sap",
                    RuleProvenance.source_id == "9000000001",
                )
            ).all()
            assert len(prov_rows) == 6
    finally:
        engine.dispose()


def test_cli_missing_api_key_for_rules_and_core_works_without_key(
    synthetic_input_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    out = tmp_path / "cli_out"

    # Core CLI without --rules must succeed with no API key
    assert cli_main(["--input", str(synthetic_input_dir), "--output", str(out)]) == 0
    assert (out / "mis_summary.json").exists()
    assert not (out / "standard_records.csv").exists()

    # Bonus CLI with --rules and no API key (uncached) must fail cleanly
    rules_file = tmp_path / "rules.md"
    rules_file.write_text("Some rules", encoding="utf-8")
    assert cli_main(["--input", str(synthetic_input_dir), "--output", str(out), "--rules", str(rules_file)]) == 1
    assert not (out / "standard_records.csv").exists()


@pytest.mark.skipif(
    not (COMPANY_DATA_DIR.exists() and (BONUS_DIR / "expected_july_standard_records.csv").exists()),
    reason="Company dataset or bonus expected CSV not present",
)
def test_full_dataset_bonus_july_validation_and_determinism(tmp_path: Path) -> None:
    out = tmp_path / "bonus_out"
    ing = run_ingestion(COMPANY_DATA_DIR, out)
    run_full_reconciliation(out, db_path=ing.db_path)
    run_exception_detection(out, db_path=ing.db_path)

    # Generic rule representation of rules_sample.md (no expected CSV used)
    sample_compiled = CompiledRuleSet(
        schema_version="1.0",
        direction_rules=[
            DirectionRule(rule_id="d_sap_in", source="sap", source_field="document_type", equals="Sales", direction="in"),
            DirectionRule(rule_id="d_sap_out", source="sap", source_field="document_type", equals="Purchase", direction="out"),
        ],
        amount_rules=[
            AmountRule(rule_id="a_sap", source="sap", amount_field="gross_amount"),
            AmountRule(rule_id="a_tally", source="tally", amount_field="voucher_amount"),
            AmountRule(rule_id="a_bank", source="bank", amount_field="txn_amount"),
        ],
        category_rules=[
            CategoryRule(
                rule_id="c_rev", priority=10, sources=["sap"],
                condition=ConditionGroup(all=[Condition(field="document_type", op="eq", value="Sales")]),
                category="Revenue",
            ),
            CategoryRule(
                rule_id="c_col", priority=20, sources=["tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="direction", op="eq", value="in"),
                    Condition(field="party_type", op="eq", value="customer"),
                ]),
                category="Collections",
            ),
            CategoryRule(
                rule_id="c_prof", priority=28, sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="party_type", op="eq", value="vendor"),
                    Condition(field="party_name", op="any_keyword", value=[
                        "consultant", "architect", "surveyor", "security", "testing", "laborator"
                    ]),
                ]),
                category="Professional fees",
            ),
            CategoryRule(
                rule_id="c_sub", priority=29, sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="party_type", op="eq", value="vendor"),
                    Condition(field="party_name", op="any_keyword", value=[
                        "labour", "contractor", "shuttering", "bar bending", "fabrication",
                        "painting", "earthwork", "excavation", "civil"
                    ]),
                ]),
                category="Subcontract",
            ),
            CategoryRule(
                rule_id="c_mat", priority=30, sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="party_type", op="eq", value="vendor"),
                    Condition(field="party_name", op="any_keyword", value=[
                        "cement", "steel", "sand", "aggregate", "ready mix", "rmc", "brick", "block",
                        "hardware", "electrical", "cable", "plumbing", "paint", "tile", "glass",
                        "timber", "granite", "waterproof", "plywood"
                    ]),
                ]),
                category="Materials",
            ),
            CategoryRule(
                rule_id="c_eq", priority=32, sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="party_type", op="eq", value="vendor"),
                    Condition(field="party_name", op="any_keyword", value=[
                        "earthmover", "crane", "transit mixer", "scaffold", "equipment"
                    ]),
                ]),
                category="Equipment hire",
            ),
            CategoryRule(
                rule_id="c_log", priority=34, sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="party_type", op="eq", value="vendor"),
                    Condition(field="party_name", op="any_keyword", value=[
                        "transport", "roadline", "fuel", "logistics", "diesel"
                    ]),
                ]),
                category="Logistics",
            ),
            CategoryRule(
                rule_id="c_chg", priority=39, sources=["tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="text", op="any_keyword", value=["bank charge", "chgs", "charge"])]),
                category="Bank charges",
            ),
            CategoryRule(
                rule_id="c_pay", priority=40, sources=["tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="text", op="any_keyword", value=["salar", "bulk sal"])]),
                category="Payroll",
            ),
            CategoryRule(
                rule_id="c_stat", priority=41, sources=["tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="text", op="any_keyword", value=["gst", "tds", "pf", "esi", "epfo", "tax pmt", "cbdt"])]),
                category="Statutory",
            ),
            CategoryRule(
                rule_id="c_rent", priority=42, sources=["tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="text", op="any_keyword", value=["rent"])]),
                category="Rent",
            ),
            CategoryRule(
                rule_id="c_fin", priority=43, sources=["tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="text", op="any_keyword", value=["loan", "emi"])]),
                category="Finance cost",
            ),
            CategoryRule(
                rule_id="c_int", priority=45, sources=["tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="direction", op="eq", value="in"),
                    Condition(field="text", op="any_keyword", value=["interest", "int cr"]),
                ]),
                category="Interest income",
            ),
        ],
        flag_rules=[
            FlagRule(
                rule_id="f_hv", flag_name="high_value", sources=["sap", "tally", "bank"],
                condition=ConditionGroup(all=[Condition(field="amount", op="gte", value=1000000)]),
            ),
            FlagRule(
                rule_id="f_nr", flag_name="no_reference", sources=["tally", "bank"],
                condition=ConditionGroup(all=[
                    Condition(field="has_party", op="is_true"),
                    Condition(field="has_reference", op="is_false"),
                ]),
            ),
            FlagRule(
                rule_id="f_chq", flag_name="cheque", sources=["tally", "bank"],
                condition=ConditionGroup(any=[
                    Condition(field="transfer_mode", op="in", value=["CHQ", "CLG"]),
                    Condition(field="text", op="any_keyword", value=["chq", "cheque"]),
                ]),
            ),
        ],
    )

    provider = _CountingProvider(sample_compiled)
    rep1 = run_bonus_rule_engine(out, BONUS_DIR / "rules_sample.md", db_path=ing.db_path, provider=provider)
    csv1 = export_standard_records_csv(out, rep1.rule_set_id, db_path=ing.db_path)
    h1 = hashlib.sha256(csv1.read_bytes()).hexdigest()

    # Second run must hit cache and produce byte-identical standard_records.csv
    rep2 = run_bonus_rule_engine(out, BONUS_DIR / "rules_sample.md", db_path=ing.db_path, provider=provider)
    assert rep2.from_cache is True
    assert provider.calls == 1
    csv2 = export_standard_records_csv(out, rep2.rule_set_id, db_path=ing.db_path)
    h2 = hashlib.sha256(csv2.read_bytes()).hexdigest()
    assert h1 == h2

    with (BONUS_DIR / "expected_july_standard_records.csv").open("r", encoding="utf-8-sig") as f:
        expected = {(r["source"], r["source_id"]): r for r in csv.DictReader(f)}
    with csv1.open("r", encoding="utf-8") as f:
        pred_july = {
            (r["source"], r["source_id"]): r
            for r in csv.DictReader(f)
            if "2026-07-01" <= r["txn_date"] <= "2026-07-31"
        }

    assert set(pred_july.keys()) == set(expected.keys())
    for k, exp_row in expected.items():
        assert pred_july[k] == exp_row
