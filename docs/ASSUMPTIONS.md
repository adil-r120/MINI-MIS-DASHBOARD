# Assumptions, Confirmed Facts & Unresolved Questions

This document strictly separates **confirmed facts** (directly observed in company-provided files) from **proposed assumptions** and **unresolved questions** (primarily due to the missing official assignment PDF).

---

## 1. Confirmed Facts (with Evidence)

1. **Opening Balances:** `opening_balances.json` confirms Tally and Bank agreed at `36,450,000.00` on `2026-06-30` (`as_of: 2026-07-01`).
2. **Bank Running Balance Integrity:** Across all 981 rows in `bank_statement.csv`, `Balance = prev_balance + Credit - Debit` holds with 0 discrepancies.
3. **SAP Arithmetic Integrity:** Across all 1,179 rows in `sap_invoices.csv`, `Net Amount + GST Amount == Gross Amount` holds with 0 discrepancies.
4. **MIS Revenue & Expenses:** In `answer_key_july/mis_summary.json`, `revenue` (`49,632,299.00`) equals the exact sum of July Sales `Net Amount`, and `expenses` (`40,326,028.86`) equals the exact sum of July Purchase `Net Amount` (excluding GST).
5. **MIS Cash Flow & Closing Balance:** `net_cash_flow` (`-19,604,077.61`) equals July Bank `sum(Credit) - sum(Debit)`, and `closing_bank_balance` (`16,845,922.39`) equals `opening_balance + net_cash_flow`.
6. **MIS Outstanding AR/AP:** `receivables_outstanding` (`100,053,528.96`) and `payables_outstanding` (`45,643,027.69`) sum the full `Gross Amount` of all invoices posted $\le$ month-end that have not been fully settled (net of TDS) by Tally vouchers dated $\le$ month-end. Partial settlements that do not complete the invoice by month-end leave the invoice at its full `Gross Amount`.
7. **Top 5 Vendors:** Ranked descending by sum of `Net Amount` of Purchase invoices posted in the target month.
8. **Unreconciled Count & Amount:** Evaluates bank lines dated within the reporting month that have no confirmed `tally` $\leftrightarrow$ `bank` link to a Tally voucher dated $\le$ month-end (`review` links excluded). In July, this yields `count = 1`, `amount = 590.0` (an unbooked bank charge line).
9. **Tally Date Formats:** `tally_vouchers.csv` contains two date formats: `D-Mon-YY` (732 rows) and `YYYY-MM-DD` (53 rows).
10. **Two-Stage Matching:** `matches.csv` contains only `sap` $\leftrightarrow$ `tally` and `tally` $\leftrightarrow$ `bank` links; there are no direct `sap` $\leftrightarrow$ `bank` links.
11. **Month-Boundary Rule for `matches.csv`:** Includes all `sap` $\leftrightarrow$ `tally` links where Tally date is in the target month, and all `tally` $\leftrightarrow$ `bank` links where **either** Tally date **or** Bank date is in the target month.

---

## 2. Resolved & Remaining Questions (Updated in Phase 2)

1. **CLI Command & Flags (Resolved by PDF):** The official command is `run --input <folder> --output <folder>` (and `--rules <rules file>` for the bonus). No `--month` flag is requested; the pipeline must process all applicable reporting months.
2. **Dashboard Scope (Resolved by PDF):** One page with a month filter showing MIS figures, a trend across the months, and the list of exceptions; numbers must match the output files.
3. **Pre-July 2026 Invoices:** Confirmed for July: treating all 301 pre-July SAP invoices as 100% open on `2026-07-01` reproduces July `receivables_outstanding` and `payables_outstanding` to the exact paisa (`₹0.00` difference).
4. **TDS Rounding & Rates (Confirmed in Phase 3):** TDS is computed on `Net Amount` and rounded to the nearest rupee (`ROUND_HALF_UP`). Supported rates (`Sales`: `0%, 2%`; `Purchase`: `0%, 0.1%, 1%, 2%, 10%`) matched 216/216 non-partial, non-mismatch 1-to-1 July links with `0.00` paise error. Unseen October parties could potentially introduce other rates if not covered by explicit references.
5. **Bank Charges / Minor Short-Payments Tolerance:** Small 1-to-1 `tally` $\leftrightarrow$ `bank` differences ($\le ₹100$ or digit transposition $\le ₹500$) are matched as `fuzzy` (`0.8`) in `pass8_amount_discrepancy` and flagged as `amount_mismatch`. Combined bank lines with small discrepancies or larger date offsets outside the clearing window are preserved unmatched for review.
6. **Unreconciled Count & Amount Scope (Confirmed in Phase 6):** `unreconciled_count` and `unreconciled_amount` evaluate bank lines dated within the reporting month that have no confirmed `tally` $\leftrightarrow$ `bank` link to a Tally voucher dated $\le$ month-end (`review` links excluded).
7. **Duplicate Detection Criteria:** Duplicate detection requires matching `(date, voucher_type, party, amount)` or an already-settled invoice reference plus verifying that only the original voucher is backed by a bank transaction (`duplicate` is reported on the later copy).

---

## 3. Proposed Assumptions for Phase 2+ (Pending Confirmation or Configurable)

- **CLI Reporting Scope:** `run --input <folder> --output <folder>` dynamically detects and outputs all reporting months present in the supplied dataset without hard-coded month names.
- **TDS Matching:** Instead of hardcoding a single TDS rate, test candidate TDS rates (`0%`, `0.1%`, `1%`, `2%`, `5%`, `10%`) within a small rounding tolerance (e.g., `₹2.00`) when reference matching is absent, and also allow explicit reference matches regardless of TDS rate.
- **Amount Mismatch Window:** Flag `tally` $\leftrightarrow$ `bank` pairs with identical party, compatible direction, tight date window ($\le 3$ days), and small absolute difference (e.g., $\le ₹100$ or digit transposition) as `fuzzy` (`0.80`) + `amount_mismatch` exception.
- **Duplicate Rule:** Only classify a later Tally voucher as `duplicate` when an earlier voucher has identical `(date, voucher_type, resolved_party_id, amount)` (and matching ref if present) AND the bank statement does not contain a second matching transaction.
