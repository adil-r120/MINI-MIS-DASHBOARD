"""Single-page Streamlit Mini MIS Dashboard application."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import altair as alt
import streamlit as st

from mini_mis.dashboard.components import (
    build_closing_balance_df,
    build_net_cash_flow_df,
    build_receivables_payables_df,
    build_revenue_expenses_df,
    build_top_vendors_df,
    filter_exceptions_df,
    get_month_exceptions,
    summarize_exception_types,
)
from mini_mis.dashboard.data_loader import DashboardData, DashboardDataError, load_dashboard_data
from mini_mis.dashboard.formatting import format_inr, format_month_label


def _resolve_output_dir() -> Path:
    """Resolve configurable output directory from CLI args, env var, or default 'output'."""
    argv = sys.argv[1:]
    for idx, arg in enumerate(argv):
        if arg == "--output" and idx + 1 < len(argv):
            return Path(argv[idx + 1])
        if arg.startswith("--output="):
            return Path(arg.split("=", 1)[1])
    env_dir = os.environ.get("MINI_MIS_OUTPUT_DIR")
    if env_dir:
        return Path(env_dir)
    return Path("output")


def _file_stamp(output_dir: Path) -> tuple[float, float, float]:
    """Return mtime tuple for cache invalidation when output files are regenerated."""
    def _mtime(p: Path) -> float:
        return p.stat().st_mtime if p.exists() else 0.0

    return (
        _mtime(output_dir / "mis_summary.json"),
        _mtime(output_dir / "exceptions.csv"),
        _mtime(output_dir / "mini_mis.db"),
    )


@st.cache_data(show_spinner=False)
def _cached_load(output_dir_str: str, stamp: tuple[float, float, float]) -> DashboardData:
    del stamp  # Used only as cache key
    return load_dashboard_data(Path(output_dir_str))


def render_dashboard(output_dir: Path | None = None) -> None:
    """Render the single-page Mini MIS Dashboard."""
    st.set_page_config(
        page_title="Mini MIS Dashboard",
        layout="wide",
    )

    st.markdown(
        """
        <style>
        div[data-testid="stMetric"] {
            background-color: #F8FAFC;
            border: 1px solid #E2E8F0;
            border-radius: 4px;
            padding: 12px 16px;
        }
        div[data-testid="stMetricValue"] {
            color: #0F172A;
            font-size: 1.5rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    resolved_out = output_dir if output_dir is not None else _resolve_output_dir()

    st.title("Mini MIS Dashboard")
    st.caption("Monthly Financial Summary & Reconciliation")

    try:
        data = _cached_load(str(resolved_out), _file_stamp(resolved_out))
    except DashboardDataError as exc:
        st.error(str(exc))
        st.stop()
        return

    for warn in data.warnings:
        st.warning(warn)

    # Dynamic month selector (chronological, defaulting to latest month)
    month_options = list(data.months)
    selected_month = st.selectbox(
        "Reporting Month",
        options=month_options,
        index=len(month_options) - 1,
        format_func=format_month_label,
    )
    selected_label = format_month_label(selected_month)
    m = data.mis_by_month[selected_month]

    st.divider()
    st.subheader(f"Key Financial Metrics — {selected_label}")

    r1_c1, r1_c2, r1_c3 = st.columns(3)
    r1_c1.metric(
        "Revenue",
        format_inr(m["revenue"]),
        help="Net amount (before GST) of SAP sales invoices posted in the month",
    )
    r1_c2.metric(
        "Expenses",
        format_inr(m["expenses"]),
        help="Net amount of SAP purchase invoices posted in the month",
    )
    r1_c3.metric(
        "Net Cash Flow",
        format_inr(m["net_cash_flow"]),
        help="Bank credits minus bank debits in the month",
    )

    r2_c1, r2_c2, r2_c3 = st.columns(3)
    r2_c1.metric(
        "Closing Bank Balance",
        format_inr(m["closing_bank_balance"]),
        help="Balance on the last bank transaction of the month",
    )
    r2_c2.metric(
        "Receivables Outstanding",
        format_inr(m["receivables_outstanding"]),
        help="Gross amount of sales invoices not fully received by month end",
    )
    r2_c3.metric(
        "Payables Outstanding",
        format_inr(m["payables_outstanding"]),
        help="Gross amount of purchase invoices not fully paid by month end",
    )

    r3_c1, r3_c2, _ = st.columns(3)
    r3_c1.metric(
        "Unreconciled Bank Count",
        f"{int(m['unreconciled_count'])}",
        help="Bank lines in the month with no confirmed link to the books by month end",
    )
    r3_c2.metric(
        "Unreconciled Bank Amount",
        format_inr(m["unreconciled_amount"]),
        help="Sum of absolute amounts of unreconciled bank lines in the month",
    )

    st.divider()
    st.subheader("Historical Financial Trends (All Available Months)")

    ch1, ch2 = st.columns(2)
    with ch1:
        st.markdown("**Revenue vs Expenses (INR)**")
        rev_exp_df = build_revenue_expenses_df(data)
        rev_exp_chart = (
            alt.Chart(rev_exp_df)
            .mark_bar()
            .encode(
                x=alt.X("Month:N", sort=list(rev_exp_df["Month"].unique()), title=None),
                xOffset="Series:N",
                y=alt.Y("Amount:Q", title="INR (₹)"),
                color=alt.Color(
                    "Series:N",
                    scale=alt.Scale(domain=["Revenue", "Expenses"], range=["#2563EB", "#64748B"]),
                ),
                tooltip=["Month", "Series", alt.Tooltip("Amount:Q", format=",.2f")],
            )
            .properties(height=300)
        )
        st.altair_chart(rev_exp_chart, use_container_width=True)

    with ch2:
        st.markdown("**Net Cash Flow Trend (INR)**")
        ncf_df = build_net_cash_flow_df(data)
        bars = (
            alt.Chart(ncf_df)
            .mark_bar()
            .encode(
                x=alt.X("Month:N", sort=list(ncf_df["Month"]), title=None),
                y=alt.Y("Net Cash Flow:Q", title="INR (₹)"),
                color=alt.Color(
                    "Direction:N",
                    scale=alt.Scale(domain=["Positive", "Negative"], range=["#15803D", "#B91C1C"]),
                    legend=None,
                ),
                tooltip=["Month", alt.Tooltip("Net Cash Flow:Q", format=",.2f")],
            )
        )
        zero_rule = alt.Chart(ncf_df).mark_rule(color="#94A3B8", strokeDash=[4, 4]).encode(y=alt.datum(0))
        st.altair_chart((bars + zero_rule).properties(height=300), use_container_width=True)

    ch3, ch4 = st.columns(2)
    with ch3:
        st.markdown("**Closing Bank Balance Trend (INR)**")
        bal_df = build_closing_balance_df(data)
        bal_chart = (
            alt.Chart(bal_df)
            .mark_line(point=True, color="#1E3A5F")
            .encode(
                x=alt.X("Month:N", sort=list(bal_df["Month"]), title=None),
                y=alt.Y("Closing Bank Balance:Q", title="INR (₹)"),
                tooltip=["Month", alt.Tooltip("Closing Bank Balance:Q", format=",.2f")],
            )
            .properties(height=300)
        )
        st.altair_chart(bal_chart, use_container_width=True)

    with ch4:
        st.markdown("**Receivables vs Payables Outstanding (INR)**")
        rp_df = build_receivables_payables_df(data)
        rp_chart = (
            alt.Chart(rp_df)
            .mark_line(point=True)
            .encode(
                x=alt.X("Month:N", sort=list(rp_df["Month"].unique()), title=None),
                y=alt.Y("Amount:Q", title="INR (₹)"),
                color=alt.Color(
                    "Series:N",
                    scale=alt.Scale(
                        domain=["Receivables Outstanding", "Payables Outstanding"],
                        range=["#2563EB", "#B45309"],
                    ),
                ),
                tooltip=["Month", "Series", alt.Tooltip("Amount:Q", format=",.2f")],
            )
            .properties(height=300)
        )
        st.altair_chart(rp_chart, use_container_width=True)
        st.caption("Outstanding figures follow the company's full-gross open-invoice convention.")

    st.divider()
    st.subheader(f"Top 5 Vendors — {selected_label}")
    vendors_df = build_top_vendors_df(data, selected_month)
    if vendors_df.empty:
        st.info("No qualifying vendor purchases recorded for this month.")
    else:
        st.dataframe(vendors_df, use_container_width=True, hide_index=True)

    st.divider()
    st.subheader(f"Reconciliation Exceptions — {selected_label}")
    month_exc, unresolved_exc = get_month_exceptions(data, selected_month)
    type_counts = summarize_exception_types(month_exc)

    ec1, ec2, ec3, ec4, ec5 = st.columns(5)
    ec1.metric("Month Exceptions", len(month_exc))
    ec2.metric("Unmatched", type_counts["unmatched"])
    ec3.metric("Duplicate", type_counts["duplicate"])
    ec4.metric("Amount Mismatch", type_counts["amount_mismatch"])
    ec5.metric("Needs Review", type_counts["needs_review"])

    f1, f2 = st.columns(2)
    src_filter = f1.selectbox("Filter by Source", ["All", "bank", "tally", "sap"])
    type_filter = f2.selectbox(
        "Filter by Exception Type",
        ["All", "unmatched", "duplicate", "amount_mismatch", "needs_review"],
    )

    exc_df = filter_exceptions_df(month_exc, source_filter=src_filter, type_filter=type_filter)
    if exc_df.empty:
        st.info("No exceptions match the selected filters for this month.")
    else:
        st.dataframe(
            exc_df,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Note": st.column_config.TextColumn("Note", width="large"),
            },
        )

    if unresolved_exc:
        st.warning(
            f"{len(unresolved_exc)} exception(s) could not be mapped to a source date in SQLite."
        )
        st.dataframe(filter_exceptions_df(unresolved_exc), use_container_width=True, hide_index=True)
