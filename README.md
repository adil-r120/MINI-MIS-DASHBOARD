# Zenalyst Mini MIS Dashboard

Automated financial ingestion, two-stage reconciliation, exception classification, monthly MIS reporting, single-page Streamlit dashboard, and optional Gemini-compiled natural-language AI rule engine across SAP invoices, Tally vouchers, and Bank statements.

## Technology Stack

- **Language & Runtime:** Python 3.12 (`requires-python >= 3.11`)
- **Database & ORM:** SQLite (local embedded storage) via SQLAlchemy 2.x
- **Financial Precision:** Integer paise (`int`) internally; Python `Decimal` parsing/formatting at I/O boundaries
- **Fuzzy Matching:** RapidFuzz token similarity
- **Dashboard:** Streamlit (single-page UI) + Pandas
- **Bonus Rule Engine:** `google-genai` (`gemini-3.5-flash` default) + Pydantic v2
- **CLI & Testing:** `argparse`, `pytest`

## Architecture

1. **Ingestion (`src/mini_mis/ingestion/`):** Parses CSVs and `opening_balances.json`, preserves raw payloads in `raw_records` (SHA-256 `record_hash` idempotency + conflict detection), and populates normalized tables (`parties`, `sap_invoices`, `tally_vouchers`, `bank_transactions`).
2. **Two-Stage Reconciliation (`src/mini_mis/reconciliation/`):**
   - **Stage 1 (`sap` $\leftrightarrow$ `tally`):** Matches Sales/Purchase invoices to Receipts/Payments using exact/normalized party names, extracted invoice/bill references, TDS-adjusted settlement amounts, and remaining allocation capacity.
   - **Stage 2 (`tally` $\leftrightarrow$ `bank`):** Matches Tally Receipts/Payments/Journals to Bank Credits/Debits using normalized `in`/`out` directions, party/reference extraction, clearing-date windows, combined/split matching, and small amount discrepancies ($\le ₹100$ or digit transposition).
3. **Exception Classification (`src/mini_mis/exceptions/`):** Assigns at most one exception per record (`duplicate` > `amount_mismatch` > `needs_review` > `unmatched`).
4. **Monthly MIS (`src/mini_mis/mis/`):** Dynamically detects `YYYY-MM` reporting periods and computes all 9 required MIS metrics.
5. **Bonus AI Rule Engine (`src/mini_mis/rules/`):** Compiles plain-English rules once via Gemini into a validated JSON `CompiledRuleSet`, caches by `rules_hash` in SQLite, and executes deterministically in Python with field-level `RuleProvenance`.
6. **Dashboard (`src/mini_mis/dashboard/`, `dashboard.py`):** Single-page Streamlit view reading directly from `mis_summary.json`, `exceptions.csv`, and SQLite.

## Installation

```bash
python -m venv .venv
```

Activate the environment:
- **Windows (PowerShell):** `.venv\Scripts\Activate.ps1`
- **Linux / macOS:** `source .venv/bin/activate`

Install package and dependencies:

```bash
pip install -e ".[dev]"
```

## Required Input Files

The `--input` directory must contain:
- `sap_invoices.csv`
- `tally_vouchers.csv`
- `bank_statement.csv`
- `opening_balances.json`

## Execution Commands

### Core Pipeline (No API Key Required)

```bash
run --input Zenalyst_MIS_Assignment_Data --output output
```

Generates `matches.csv`, `exceptions.csv`, `mis_summary.json`, and `mini_mis.db` in `output/`.

### Bonus AI Rule Engine (`--rules`)

Configure `GEMINI_API_KEY` (see `.env.example`; required only for uncached rule compilation):

```bash
run --input Zenalyst_MIS_Assignment_Data --output output --rules 1_add_to_candidate_data_folder/bonus/rules_sample.md
```

Additionally generates `standard_records.csv` and `compiled_rules.json` in `output/`.

### Streamlit Dashboard

```bash
streamlit run dashboard.py
```

Custom output directory:

```bash
streamlit run dashboard.py -- --output path/to/output
```

## Output Schemas

- `matches.csv`: `match_id,left_source,left_id,right_source,right_id,match_type,confidence,reason` (`sap` $\leftrightarrow$ `tally` and `tally` $\leftrightarrow$ `bank` only).
- `exceptions.csv`: `source,record_id,exception_type,note` (`unmatched`, `duplicate`, `amount_mismatch`, `needs_review`; max 1 per record).
- `mis_summary.json`: Keyed by `YYYY-MM`, containing `revenue`, `expenses`, `net_cash_flow`, `closing_bank_balance`, `receivables_outstanding`, `payables_outstanding`, `top_5_vendors`, `unreconciled_count`, `unreconciled_amount`.
- `standard_records.csv` (Bonus): `source,source_id,txn_date,party_id,direction,amount,category,reference,flags`.

## Reconciliation Strategy & Financial Assumptions

- **Multi-pass deterministic matching:** High-precision exact reference + amount passes execute before party + TDS + date-window fuzzy passes; equally plausible ambiguous candidates emit `review` (`needs_review`) instead of guessing.
- **TDS:** Computed on SAP `Net Amount`, rounded half-up to the nearest rupee (`Sales`: `0%, 2%`; `Purchase`: `0%, 0.1%, 1%, 2%, 10%`).
- **Pre-July Open Invoices & Month-End Cutoff:** Pre-July invoices are treated as open on `2026-07-01`. Partially settled invoices remain at full `Gross Amount` in `receivables_outstanding` / `payables_outstanding` until fully settled (net of TDS) by Tally vouchers dated $\le$ month-end.
- **Unreconciled Bank Lines:** `unreconciled_count` and `unreconciled_amount` sum absolute amounts of bank lines in the month lacking a confirmed `tally` $\leftrightarrow$ `bank` link to a Tally voucher dated $\le$ month-end.
- See [ARCHITECTURE.md](docs/ARCHITECTURE.md), [DESIGN_NOTE.md](docs/DESIGN_NOTE.md), [ASSUMPTIONS.md](docs/ASSUMPTIONS.md), and [RULE_ENGINE.md](docs/RULE_ENGINE.md) for full details.

## Automated Testing & Validation Results

Run the standalone unit/synthetic test suite (no company data required):

```bash
pytest -v -k "not full_company and not full_dataset and not company_output"
```

Run the full test suite (requires the local `Zenalyst_MIS_Assignment_Data/` and `1_add_to_candidate_data_folder/` folders, which are excluded from Git):

```bash
pytest -v
```

Observed local validation results (July 2026 answer key):
- **Automated Tests:** `51/51` passing (`pytest -v`).
- **Reconciliation (`matches.csv`):** `591/591` July links (F1 `1.0000`); `1,821` total links (`825` SAP–Tally, `996` Tally–Bank, `825` payment allocations).
- **Exceptions (`exceptions.csv`):** `5/5` July exceptions (F1 `1.0000`); `25` total exceptions across Jul–Sep.
- **Monthly MIS (`mis_summary.json`):** `9/9` July metrics exact (`₹0.00` variance).
- **Bonus Rule Engine (`standard_records.csv`):** `874/874` (`100.00%`) offline mocked accuracy; `811/874` (`92.79%`) on the final submitted live `gemini-3.5-flash` run (`871/874` / `99.66%` on an earlier live run; `0` missing/unexpected July rows).

## Known Limitations

- Live `gemini-3.5-flash` compilation exhibits minor non-determinism across separate live runs (`811/874` / `92.79%` on the submitted compilation; `871/874` / `99.66%` on an earlier run) on unexpanded vendor/bank shorthands rather than hard-coding aliases.
- Illustrative vendor reference pattern templates in plain-English rules emit a `valid_with_warnings` notice during validation and rely on dynamic regex pattern extraction at execution time.
- Unseen datasets (e.g., October) may introduce new vendor TDS rates or party abbreviations outside the July–September patterns.
