# AI Rule Engine — Zenalyst Mini MIS Dashboard (Bonus)

## 1. Architecture: Compile Once, Execute Deterministically

The bonus rule engine (`src/mini_mis/rules/`) separates **LLM rule interpretation** from **deterministic Python execution**:

1. **Compilation (`compiler.py`, `llm_provider.py`):** Reads the plain-English rules markdown file, computes its SHA-256 `rules_hash` (including `COMPILER_SCHEMA_VERSION`), and checks SQLite `rule_sets`. If uncached, it sends **only** the rule text and generic field/operator schema metadata (never raw financial records or answer-key data) to Google Gemini (`google-genai` SDK, `response_schema=CompiledRuleSet`, `temperature=0.0`).
2. **Validation (`validator.py`):** Validates the Pydantic `CompiledRuleSet` against strict field and operator allowlists (no `eval()`/`exec()`), compiles regex patterns, rejects duplicate `rule_id`s or contradictory category assignments, and exports `compiled_rules.json`.
3. **Execution (`executor.py`, `conditions.py`, `reference_mapping.py`):** Evaluates direction, positive amount, canonical SAP `party_id`, priority-ordered categories, party-scoped reference normalization, and sorted `;`-separated flags deterministically in Python across all `sap_invoices`, `tally_vouchers`, and `bank_transactions` rows, storing `StandardRecord` and field-level `RuleProvenance` in SQLite.
4. **Export (`reporting/standard_records_export.py`):** Atomically exports `standard_records.csv` with exact columns: `source,source_id,txn_date,party_id,direction,amount,category,reference,flags`.

---

## 2. Environment Configuration & CLI

- `GEMINI_API_KEY`: Required only when `--rules` is passed and no cached compilation exists for `rules_hash`.
- `GEMINI_MODEL`: Optional model override (default: `gemini-3.5-flash`).
- Core CLI (no API key required):
  ```bash
  run --input <folder> --output <folder>
  ```
- Bonus CLI:
  ```bash
  run --input <folder> --output <folder> --rules <rules.md>
  ```

---

## 3. Verified Results & Limitations

- **Live `gemini-3.5-flash` validation (July subset, offline comparison):**
  - Final submitted live compilation (`output/standard_records.csv`): `811/874` (`92.79%`) complete-row accuracy (`100%` on `source`, `source_id`, `txn_date`, `party_id`, `direction`, `amount`, `reference`, `flags`; `811/874` on `category`; `0` missing/unexpected rows; `valid_with_warnings`).
  - Earlier live compilation run: `871/874` (`99.66%`) complete-row accuracy.
  - Variance across separate live compilations reflects LLM non-determinism on unexpanded vendor/bank shorthands rather than hard-coded aliases.
- **Validation warnings:** Illustrative vendor reference format templates in plain-English rules trigger a `valid_with_warnings` diagnostic because execution uses dynamic regex pattern matching for vendor bills.
- **Offline mocked validation:** `874/874` (`100.00%`) complete-row accuracy.
- **Cache & changed-rule behavior:** Identical rules reuse SQLite `rule_sets` with `0` API calls and byte-identical output; modified rules recompile dynamically into a new `rule_set_id`.
