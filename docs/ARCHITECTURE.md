# Complete Project Architecture — Zenalyst Mini MIS Dashboard

## 1. High-Level System Flow

The application is a deterministic, local-first financial reconciliation and MIS reporting system built on Python 3.12, SQLite (via SQLAlchemy 2.x), integer-paise arithmetic, RapidFuzz, Google Gemini (`google-genai`), and Streamlit.

```mermaid
flowchart TD
    IN["Input Folder (sap_invoices.csv, tally_vouchers.csv, bank_statement.csv, opening_balances.json)"]
    ING["Ingestion Layer (src/mini_mis/ingestion/)"]
    DB[("SQLite Database: mini_mis.db")]
    REC1["Stage 1: SAP to Tally Reconciliation"]
    REC2["Stage 2: Tally to Bank Reconciliation"]
    EXC["Exception Classifier (src/mini_mis/exceptions/)"]
    MIS["Monthly MIS Engine (src/mini_mis/mis/)"]
    RULES["Optional Bonus AI Rule Engine (src/mini_mis/rules/)"]
    EXP["Atomic CSV & JSON Exporters (src/mini_mis/reporting/)"]
    OUT["Output Artifacts (matches.csv, exceptions.csv, mis_summary.json, standard_records.csv)"]
    UI["Single-Page Streamlit Dashboard (dashboard.py / src/mini_mis/dashboard/)"]

    IN --> ING
    ING -->|"raw_records + normalized tables"| DB
    DB --> REC1
    REC1 -->|"payment_allocations + sap-tally links"| REC2
    REC2 -->|"tally-bank links"| DB
    DB --> EXC
    EXC -->|"exceptions"| DB
    DB --> MIS
    DB --> RULES
    RULES -->|"rule_sets, standard_records, rule_provenance"| DB
    DB --> EXP
    MIS --> EXP
    EXP --> OUT
    OUT --> UI
    DB -->|"source record dates"| UI
```

---

## 2. Package & Module Breakdown (`src/mini_mis/`)

| Layer | Modules | Core Responsibility |
| --- | --- | --- |
| **CLI & Config** | `cli.py`, `config.py` | `run --input <dir> --output <dir> [--rules <file>]` entrypoint, path resolution, and pipeline orchestration. |
| **Database** | `database/connection.py`, `database/models.py` | SQLite engine/PRAGMA foreign-key setup and 12 SQLAlchemy 2.x ORM models across raw, normalized, reconciliation, MIS, and bonus rule tables. |
| **Ingestion** | `ingestion/parsers.py`, `validators.py`, `sap_loader.py`, `tally_loader.py`, `bank_loader.py`, `pipeline.py` | Multi-format date parsing, Indian digit-grouped `Decimal` $\rightarrow$ integer paise conversion, SHA-256 `record_hash` idempotency, conflict detection, and atomic loading. |
| **Reconciliation** | `reconciliation/party_resolution.py`, `reference_extraction.py`, `tds.py`, `candidates.py`, `scoring.py`, `allocations.py`, `sap_tally.py`, `bank_party_resolution.py`, `bank_reference_extraction.py`, `bank_candidates.py`, `bank_allocations.py`, `journal_matching.py`, `tally_bank.py`, `pipeline.py` | Two-stage deterministic matching (`sap` $\leftrightarrow$ `tally` and `tally` $\leftrightarrow$ `bank`) with TDS calculation, capacity tracking, clearing windows, combined/split matching, and ambiguity flagging (`needs_review`). |
| **Exceptions** | `exceptions/unmatched.py`, `duplicates.py`, `amount_mismatch.py`, `review.py`, `classifier.py`, `pipeline.py` | Coverage index over confirmed links and single-label precedence classification (`duplicate` > `amount_mismatch` > `needs_review` > `unmatched`). |
| **Monthly MIS** | `mis/periods.py`, `revenue_expenses.py`, `cash_flow.py`, `outstanding.py`, `vendors.py`, `unreconciled.py`, `calculator.py`, `pipeline.py` | Dynamic `YYYY-MM` period detection and exact paise computation of all 9 monthly CFO metrics. |
| **Bonus Rule Engine** | `rules/models.py`, `llm_provider.py`, `compiler.py`, `validator.py`, `conditions.py`, `reference_mapping.py`, `executor.py`, `pipeline.py` | Compile-once Gemini structured output (`CompiledRuleSet`), strict allowlist validation, SHA-256 `rules_hash` caching, deterministic execution, and `RuleProvenance`. |
| **Reporting** | `reporting/csv_export.py`, `json_export.py`, `standard_records_export.py` | Deterministic, atomic UTF-8 export of `matches.csv`, `exceptions.csv`, `mis_summary.json`, `compiled_rules.json`, and `standard_records.csv`. |
| **Dashboard** | `dashboard.py`, `dashboard/data_loader.py`, `formatting.py`, `components.py`, `app.py` | Read-only single-page Streamlit presentation layer with MoM KPI deltas, spotlighted Altair trends, Top 5 Vendors expense share, and searchable/exportable exceptions. |

---

## 3. Database Schema & Entity Relationships

```mermaid
erDiagram
    raw_records ||--o{ sap_invoices : "raw_record_id"
    raw_records ||--o{ tally_vouchers : "raw_record_id"
    raw_records ||--o{ bank_transactions : "raw_record_id"
    parties ||--o{ sap_invoices : "party_id"
    parties ||--o{ tally_vouchers : "resolved_party_id"
    parties ||--o{ bank_transactions : "resolved_party_id"
    sap_invoices ||--o{ payment_allocations : "sap_document_no"
    tally_vouchers ||--o{ payment_allocations : "tally_voucher_no"
    rule_sets ||--o{ standard_records : "rule_set_id"
    rule_sets ||--o{ rule_provenance : "rule_set_id"
```

- **Raw & Master Data:** `raw_records` (`UNIQUE(source, source_id, record_hash)`), `parties` (`party_id` PK), `opening_balances`.
- **Normalized Transactions:** `sap_invoices` (`document_no` PK), `tally_vouchers` (`voucher_no` PK), `bank_transactions` (`txn_id` PK, preserving `source_row_order`).
- **Reconciliation & Audit:** `reconciliation_links` (`UNIQUE(left_source, left_id, right_source, right_id)`), `payment_allocations` (cash, TDS, and settled gross paise), `exceptions` (`UNIQUE(source, record_id)`).
- **Bonus Rule Engine:** `rule_sets` (`UNIQUE(rules_hash)`), `standard_records` (`UNIQUE(rule_set_id, source, source_id)`), `rule_provenance`.
- **Precision Guarantee:** All monetary columns store integer paise (`1 INR = 100 paise`); conversion to `Decimal` rupees occurs only at ingestion parsing and final CSV/JSON/UI formatting.

---

## 4. Two-Stage Reconciliation & Exception Pipeline

1. **Stage 1 (`sap` $\leftrightarrow$ `tally`):**
   - Resolves Tally `party_ledger` to SAP `parties` using exact, normalized, reference-backed, and RapidFuzz token matching.
   - Extracts invoice/bill references from narrations and evaluates TDS-adjusted cash settlements (`Gross - round_half_up(Net * rate)` across `0%`, `0.1%`, `1%`, `2%`, `10%`).
   - Runs confidence-ordered passes (exact reference+amount $\rightarrow$ fuzzy party/reference+TDS $\rightarrow$ 1:N / N:1 subset-sum) bounded by remaining `payment_allocations` capacity; ties emit `review` (`needs_review`).
2. **Stage 2 (`tally` $\leftrightarrow$ `bank`):**
   - Normalizes directions into `in` (Tally Receipt Debit / Bank Credit) and `out` (Tally Payment Credit / Bank Debit).
   - Matches references, truncated party names, clearing-date windows, multi-line Journal bookings (bank charges/interest), combined bank transfers, and small differences ($\le ₹100$ or digit transposition $\rightarrow$ `fuzzy` + `amount_mismatch`).
3. **Exception Precedence:** Each flagged record receives at most one row in `exceptions.csv` following `duplicate` > `amount_mismatch` > `needs_review` > `unmatched`. Open/unpaid SAP invoices are preserved for AR/AP and never flagged as exceptions.

---

## 5. Bonus AI Rule Engine Architecture (`--rules`)

```mermaid
sequenceDiagram
    participant CLI as run --rules
    participant Cache as SQLite rule_sets
    participant LLM as Gemini (gemini-3.5-flash)
    participant Val as Validator
    participant Exec as Deterministic Executor

    CLI->>Cache: Lookup SHA-256(rules_text + schema_version)
    alt Cache Hit
        Cache-->>CLI: Return validated CompiledRuleSet (0 API calls)
    else Cache Miss
        CLI->>LLM: Send rules text + generic field/op schema ONLY
        LLM-->>CLI: Return structured CompiledRuleSet JSON
        CLI->>Val: Check allowlists, regexes, priority conflicts
        Val-->>Cache: Persist valid rule_set + export compiled_rules.json
    end
    CLI->>Exec: Apply rules deterministically to all DB rows
    Exec-->>CLI: Write standard_records, rule_provenance, standard_records.csv
```

- **Data Privacy Boundary:** Raw financial records and answer-key outputs are never sent to the LLM.
- **No Arbitrary Code Execution:** No `eval()`, `exec()`, or LLM-generated SQL; conditions execute strictly via allowlisted operators in `conditions.py`.

---

## 6. Production Scaling Architecture (50 Clients $\times$ 10 Lakh Txns/Month)

| Component | Current Assignment Implementation | Target Production Architecture |
| --- | --- | --- |
| **Database** | Embedded SQLite (`mini_mis.db`) per output directory | Managed PostgreSQL 16 + `PgBouncer` connection pooling |
| **Multi-Tenancy** | Single-tenant isolated DB file | `tenant_id` on all tables enforced via PostgreSQL Row-Level Security (RLS) |
| **Indexing & Partitioning** | Composite B-tree indexes on date/party/link keys | Monthly declarative range partitioning (`posting_date`/`txn_date`) + `pg_trgm` GIN indexes for fuzzy party/narration lookup |
| **Execution & Workers** | Single-process CLI pipeline | Bulk `COPY` staging + distributed task workers (Celery/Temporal) sharded by `(tenant_id, month)` |
| **Artifacts & Caching** | Local `output/` CSV/JSON + SQLite `rule_sets` | Object storage (S3/GCS) for immutable files/exports; Redis/Postgres for compiled rule cache |
