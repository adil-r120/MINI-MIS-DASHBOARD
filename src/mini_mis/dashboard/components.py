"""Pure data-preparation and filtering helpers for the Streamlit dashboard."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pandas as pd

from mini_mis.dashboard.data_loader import DashboardData, ExceptionItem
from mini_mis.dashboard.formatting import format_inr, format_month_label


def build_revenue_expenses_df(data: DashboardData) -> pd.DataFrame:
    """Prepare chronological Revenue vs Expenses DataFrame from mis_summary.json."""
    rows = []
    for ym in data.months:
        m = data.mis_by_month[ym]
        label = format_month_label(ym)
        rows.append({"Month Key": ym, "Month": label, "Series": "Revenue", "Amount": float(m["revenue"])})
        rows.append({"Month Key": ym, "Month": label, "Series": "Expenses", "Amount": float(m["expenses"])})
    return pd.DataFrame(rows)


def build_net_cash_flow_df(data: DashboardData) -> pd.DataFrame:
    """Prepare chronological Net Cash Flow DataFrame preserving negative values."""
    rows = []
    for ym in data.months:
        val = float(data.mis_by_month[ym]["net_cash_flow"])
        rows.append(
            {
                "Month Key": ym,
                "Month": format_month_label(ym),
                "Net Cash Flow": val,
                "Direction": "Positive" if val >= 0 else "Negative",
            }
        )
    return pd.DataFrame(rows)


def build_closing_balance_df(data: DashboardData) -> pd.DataFrame:
    """Prepare chronological Closing Bank Balance DataFrame."""
    rows = [
        {
            "Month Key": ym,
            "Month": format_month_label(ym),
            "Closing Bank Balance": float(data.mis_by_month[ym]["closing_bank_balance"]),
        }
        for ym in data.months
    ]
    return pd.DataFrame(rows)


def build_receivables_payables_df(data: DashboardData) -> pd.DataFrame:
    """Prepare chronological Receivables vs Payables Outstanding DataFrame."""
    rows = []
    for ym in data.months:
        m = data.mis_by_month[ym]
        label = format_month_label(ym)
        rows.append(
            {
                "Month Key": ym,
                "Month": label,
                "Series": "Receivables Outstanding",
                "Amount": float(m["receivables_outstanding"]),
            }
        )
        rows.append(
            {
                "Month Key": ym,
                "Month": label,
                "Series": "Payables Outstanding",
                "Amount": float(m["payables_outstanding"]),
            }
        )
    return pd.DataFrame(rows)


def build_top_vendors_df(data: DashboardData, month_key: str) -> pd.DataFrame:
    """Build Top 5 Vendors table for month_key preserving exact JSON order."""
    vendors: list[dict[str, Any]] = data.mis_by_month[month_key]["top_5_vendors"]  # type: ignore[assignment]
    rows = [
        {
            "Rank": idx,
            "Vendor": item["vendor"],
            "Net Purchase Amount": format_inr(item["net_amount"]),
        }
        for idx, item in enumerate(vendors, start=1)
    ]
    return pd.DataFrame(rows, columns=["Rank", "Vendor", "Net Purchase Amount"])


def get_month_exceptions(
    data: DashboardData,
    month_key: str,
) -> tuple[list[ExceptionItem], list[ExceptionItem]]:
    """Return (month_exceptions, unresolved_date_exceptions) for month_key."""
    matched = [e for e in data.exceptions if e.month_key == month_key]
    unresolved = [e for e in data.exceptions if e.month_key is None]
    return matched, unresolved


def summarize_exception_types(items: list[ExceptionItem]) -> dict[str, int]:
    """Count exceptions by official exception_type."""
    counts = Counter(e.exception_type for e in items)
    return {
        "unmatched": counts.get("unmatched", 0),
        "duplicate": counts.get("duplicate", 0),
        "amount_mismatch": counts.get("amount_mismatch", 0),
        "needs_review": counts.get("needs_review", 0),
    }


def filter_exceptions_df(
    items: list[ExceptionItem],
    *,
    source_filter: str = "All",
    type_filter: str = "All",
) -> pd.DataFrame:
    """Filter exception items and format for display."""
    rows = []
    for e in items:
        if source_filter != "All" and e.source != source_filter:
            continue
        if type_filter != "All" and e.exception_type != type_filter:
            continue
        rows.append(
            {
                "Source": e.source,
                "Record ID": e.record_id,
                "Exception Type": e.exception_type,
                "Date": e.record_date.isoformat() if e.record_date else "Unresolved",
                "Note": e.note,
            }
        )
    return pd.DataFrame(rows, columns=["Source", "Record ID", "Exception Type", "Date", "Note"])
