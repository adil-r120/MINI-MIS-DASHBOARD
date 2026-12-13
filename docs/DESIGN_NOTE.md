# Design Note — Zenalyst Mini MIS Dashboard

## 1. System Architecture & Idempotency
The system is a deterministic Python 3.12 pipeline with modular stages (`ingestion`, `reconciliation`, `exceptions`, `mis`, `rules`, `reporting`, `dashboard`). Source CSVs and `opening_balances.json` are first stored verbatim in `raw_records` with a SHA-256 `record_hash` (`UNIQUE(source, source_id, record_hash)`), preventing duplicate inserts on re-runs while surfacing conflicting payloads for the same `source_id`. Monetary values are parsed via `Decimal` and stored/calculated exclusively as integer paise (`BIGINT`/`INTEGER`) to eliminate binary floating-point rounding drift.

## 2. Database Schema, Relationships & Indexes
- **Core Normalized Tables:** `parties` (`party_id` PK), `sap_invoices` (`document_no` PK, `party_id` FK), `tally_vouchers` (`voucher_no` PK, nullable `resolved_party_id` FK), `bank_transactions` (`txn_id` PK, nullable `resolved_party_id` FK), `opening_balances`.
- **Reconciliation & Audit Tables:** `reconciliation_links` (`UNIQUE(left_source, left_id, right_source, right_id)` supporting 1:1, 1:N, N:M across `sap`$\leftrightarrow$`tally` and `tally`$\leftrightarrow$`bank`), `payment_allocations` (tracks `allocated_cash_paise`, `allocated_tds_paise`, `settled_gross_paise` per invoice–voucher pair), `exceptions` (`UNIQUE(source, record_id)` enforcing at most one exception per record).
- **Bonus Rule-Engine Tables:** `rule_sets` (`UNIQUE(rules_hash)` cache), `standard_records` (`UNIQUE(rule_set_id, source, source_id)`), `rule_provenance` (field-level rule attribution).
- **Key Indexes:** `(document_type, posting_date)` and `(party_id, posting_date)` on `sap_invoices` (for monthly MIS revenue/expenses/AR/AP cutoffs); `(voucher_type, voucher_date)` and `(resolved_party_id, voucher_date)` on `tally_vouchers`; `(txn_date, source_row_order)` on `bank_transactions` (for month-end closing balance ordering); `(left_source, left_id)` and `(right_source, right_id)` on `reconciliation_links`.

## 3. Reconciliation Strategy
1. **Stage 1 (`sap` $\leftrightarrow$ `tally`):** Deterministic multi-pass matching ordered by confidence—exact reference + amount (`1.0`), party + extracted/partial reference + TDS-adjusted amount (`Gross - round_half_up(Net * rate)` for `0%, 0.1%, 1%, 2%, 10%`), and 1:N/N:1 subset-sum passes bounded by remaining capacity in `payment_allocations`.
2. **Stage 2 (`tally` $\leftrightarrow$ `bank`):** Normalizes directions (`in`/`out`), matches exact/fuzzy references and RapidFuzz-resolved truncated party names within clearing windows, handles multi-line Journal bookings (bank charges/interest) and combined bank transfers, and flags small discrepancies ($\le ₹100$ or digit transposition) as `fuzzy` + `amount_mismatch`. Equal-score ambiguities emit `needs_review` instead of guessing.
3. **Bonus AI Rules:** Plain-English rules are compiled **once** via Gemini (`gemini-3.5-flash`) into a Pydantic-validated JSON `CompiledRuleSet` (strict field/operator allowlists, no `eval`/`exec`), cached by `rules_hash`, and executed deterministically in Python.

## 4. Scaling to 50 Clients × 10 Lakh (1M) Transactions / Month
| Dimension | Current Implementation (Single-Client) | Proposed Production Architecture (50 Clients × 1M Txns/Mo) |
| --- | --- | --- |
| **Storage Engine** | Local SQLite file (`mini_mis.db`) | Managed PostgreSQL 16 with connection pooling (`PgBouncer`) |
| **Multi-Tenancy** | Single database per output folder | `tenant_id` column on all tables + Row-Level Security (RLS) |
| **Partitioning & Indexes** | Standard B-tree indexes | Monthly declarative range partitioning (`posting_date`/`txn_date`) + `pg_trgm` GIN indexes for fuzzy party/narration lookup |
| **Ingestion & Compute** | In-process SQLAlchemy ORM | Bulk `COPY` staging + set-based SQL / vectorized batch passes via distributed worker queue (Celery/Temporal) per tenant-month |
| **Caching & Artifacts** | Local JSON/CSV + SQLite `rule_sets` | Object storage (S3/GCS) for immutable raw files & exports; Redis/Postgres for compiled rule-set cache |

## 5. Key Engineering Trade-offs
- **SQLite vs. PostgreSQL:** SQLite enables zero-setup, single-command offline reproducibility for the assignment; PostgreSQL is required in production for concurrent multi-tenant writes, RLS, and partitioned 50M-row/month scale.
- **Deterministic Multi-Pass Rules vs. ML/Per-Row LLM:** Deterministic passes guarantee auditability (`reason`, `RuleProvenance`), integer-paise exactness, and repeatability, whereas per-row LLM calls are non-deterministic and cost-prohibitive at 1M+ rows/month.
- **Compile-Once LLM Rules:** Calling Gemini once per `rules_hash` turns natural-language rule changes into auditable JSON without sacrificing deterministic execution.
