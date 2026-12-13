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


def _style_chart(chart: alt.Chart) -> alt.Chart:
    """Apply consistent neutral financial typography and axis styling."""
    return (
        chart.configure_axis(
            labelColor="#475569",
            titleColor="#334155",
            gridColor="#E2E8F0",
            domainColor="#CBD5E1",
            labelFontSize=11,
            titleFontSize=11,
        )
        .configure_legend(
            orient="top",
            title=None,
            labelColor="#334155",
            labelFontSize=11,
        )
        .configure_view(strokeWidth=0)
    )


def _mom_inr_delta(curr: float, prev: float | None) -> str | None:
    """Format month-over-month INR change with explicit sign."""
    if prev is None:
        return None
    diff = curr - prev
    formatted = format_inr(abs(diff))
    return f"+{formatted}" if diff >= 0 else f"-{formatted}"


def render_dashboard(output_dir: Path | None = None) -> None:
    """Render the single-page Mini MIS Dashboard."""
    st.set_page_config(
        page_title="Mini MIS Dashboard",
        layout="wide",
    )

    st.markdown(
        """
        <style>
        .block-container {
            padding-top: 1.4rem;
            padding-bottom: 2.2rem;
            max-width: 1380px;
        }
        div[data-testid="stMetric"] {
            background-color: #F8FAFC;
            border: 1px solid #E2E8F0;
            border-left: 3px solid #1D4ED8;
            border-radius: 6px;
            padding: 14px 16px;
            min-height: 112px;
            height: 100%;
            box-sizing: border-box;
            display: flex;
            flex-direction: column;
            justify-content: space-between;
            transition: border-color 0.15s ease;
        }
        div[data-testid="stMetric"]:hover {
            border-color: #CBD5E1;
            border-left-color: #1E40AF;
        }
        div[data-testid="stMetricLabel"] {
            color: #475569;
            font-size: 0.78rem;
            font-weight: 600;
            letter-spacing: 0.02em;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }
        div[data-testid="stMetricValue"] {
            color: #0F172A;
            font-size: clamp(1.02rem, 1.3vw, 1.26rem);
            font-weight: 700;
            font-variant-numeric: tabular-nums;
            white-space: nowrap;
        }
        div[data-testid="stMetricDelta"] {
            font-size: 0.76rem;
            font-variant-numeric: tabular-nums;
            white-space: nowrap;
        }
        h1 {
            font-size: 1.75rem !important;
            font-weight: 700 !important;
            color: #0F172A;
            margin-bottom: 0.1rem !important;
        }
        h2, h3 {
            color: #0F172A;
            font-weight: 600 !important;
        }
        .section-sub {
            color: #64748B;
            font-size: 0.85rem;
            margin-top: -0.45rem;
            margin-bottom: 0.75rem;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )

    resolved_out = output_dir if output_dir is not None else _resolve_output_dir()

    try:
        data = _cached_load(str(resolved_out), _file_stamp(resolved_out))
    except DashboardDataError as exc:
        st.title("Mini MIS Dashboard")
        st.error(str(exc))
        st.stop()
        return

    # Header bar with aligned Reporting Month selector
    hdr_left, hdr_right = st.columns([3.2, 1], vertical_alignment="bottom")
    with hdr_left:
        st.title("Mini MIS Dashboard")
        st.caption(
            f"Monthly Financial Summary & Reconciliation  ·  "
            f"{len(data.months)} reporting month(s) loaded"
        )
    with hdr_right:
        month_options = list(data.months)
        selected_month = st.selectbox(
            "Reporting Month",
            options=month_options,
            index=len(month_options) - 1,
            format_func=format_month_label,
        )

    for warn in data.warnings:
        st.warning(warn)

    selected_idx = month_options.index(selected_month)
    prev_month = month_options[selected_idx - 1] if selected_idx > 0 else None
    selected_label = format_month_label(selected_month)
    m = data.mis_by_month[selected_month]
    pm = data.mis_by_month[prev_month] if prev_month else None

    st.divider()
    st.subheader(f"Key Financial Metrics — {selected_label}")
    if prev_month:
        st.markdown(
            f'<div class="section-sub">Deltas compared against {format_month_label(prev_month)}</div>',
            unsafe_allow_html=True,
        )

    # Balanced 4x2 KPI grid with MoM context
    r1_c1, r1_c2, r1_c3, r1_c4 = st.columns(4, gap="medium")
    r1_c1.metric(
        "Revenue",
        format_inr(m["revenue"]),
        delta=_mom_inr_delta(float(m["revenue"]), float(pm["revenue"]) if pm else None),
        help="Net amount (before GST) of SAP sales invoices posted in the month",
    )
    r1_c2.metric(
        "Expenses",
        format_inr(m["expenses"]),
        delta=_mom_inr_delta(float(m["expenses"]), float(pm["expenses"]) if pm else None),
        delta_color="inverse",
        help="Net amount of SAP purchase invoices posted in the month",
    )
    r1_c3.metric(
        "Net Cash Flow",
        format_inr(m["net_cash_flow"]),
        delta=_mom_inr_delta(float(m["net_cash_flow"]), float(pm["net_cash_flow"]) if pm else None),
        help="Bank credits minus bank debits in the month",
    )
    r1_c4.metric(
        "Closing Bank Balance",
        format_inr(m["closing_bank_balance"]),
        delta=_mom_inr_delta(
            float(m["closing_bank_balance"]), float(pm["closing_bank_balance"]) if pm else None
        ),
        help="Balance on the last bank transaction of the month",
    )

    r2_c1, r2_c2, r2_c3, r2_c4 = st.columns(4, gap="medium")
    r2_c1.metric(
        "Receivables Outstanding",
        format_inr(m["receivables_outstanding"]),
        delta=_mom_inr_delta(
            float(m["receivables_outstanding"]), float(pm["receivables_outstanding"]) if pm else None
        ),
        delta_color="off",
        help="Gross amount of sales invoices not fully received by month end",
    )
    r2_c2.metric(
        "Payables Outstanding",
        format_inr(m["payables_outstanding"]),
        delta=_mom_inr_delta(
            float(m["payables_outstanding"]), float(pm["payables_outstanding"]) if pm else None
        ),
        delta_color="inverse",
        help="Gross amount of purchase invoices not fully paid by month end",
    )
    curr_unrec_cnt = int(m["unreconciled_count"])
    prev_unrec_cnt = int(pm["unreconciled_count"]) if pm else None
    r2_c3.metric(
        "Unreconciled Bank Count",
        f"{curr_unrec_cnt}",
        delta=f"{curr_unrec_cnt - prev_unrec_cnt:+d}" if prev_unrec_cnt is not None else None,
        delta_color="inverse",
        help="Bank lines in the month with no confirmed link to the books by month end",
    )
    r2_c4.metric(
        "Unreconciled Bank Amount",
        format_inr(m["unreconciled_amount"]),
        delta=_mom_inr_delta(
            float(m["unreconciled_amount"]), float(pm["unreconciled_amount"]) if pm else None
        ),
        delta_color="inverse",
        help="Sum of absolute amounts of unreconciled bank lines in the month",
    )

    with st.expander("Metric Definitions & Accounting Conventions", expanded=False):
        st.markdown(
            "- **Revenue / Expenses:** Net amount (excluding GST) of SAP Sales / Purchase invoices posted in the month.\n"
            "- **Net Cash Flow & Closing Bank Balance:** Monthly bank credits minus debits, and closing balance on the month's final bank line.\n"
            "- **Receivables / Payables Outstanding:** Full gross amount of open invoices posted on or before month-end that are not yet fully settled (net of TDS) by Tally vouchers dated on or before month-end.\n"
            "- **Unreconciled Bank Lines:** Bank transactions in the month with no confirmed link to Tally by month-end."
        )

    st.divider()
    st.subheader("Historical Financial Trends (All Available Months)")
    st.markdown(
        f'<div class="section-sub">Selected month ({selected_label}) is highlighted across all charts</div>',
        unsafe_allow_html=True,
    )

    ch1, ch2 = st.columns(2)
    with ch1:
        with st.container(border=True):
            st.markdown("**Revenue vs Expenses (INR)**")
            rev_exp_df = build_revenue_expenses_df(data)
            rev_exp_chart = _style_chart(
                alt.Chart(rev_exp_df)
                .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
                .encode(
                    x=alt.X(
                        "Month:N",
                        sort=list(rev_exp_df["Month"].unique()),
                        title=None,
                        axis=alt.Axis(labelAngle=0),
                    ),
                    xOffset="Series:N",
                    y=alt.Y("Amount:Q", title="INR (₹)", axis=alt.Axis(format="~s")),
                    color=alt.Color(
                        "Series:N",
                        scale=alt.Scale(domain=["Revenue", "Expenses"], range=["#1D4ED8", "#64748B"]),
                    ),
                    opacity=alt.condition(
                        alt.datum.Month == selected_label, alt.value(1.0), alt.value(0.55)
                    ),
                    tooltip=["Month", "Series", alt.Tooltip("Amount:Q", format=",.2f")],
                )
                .properties(height=280)
            )
            st.altair_chart(rev_exp_chart, use_container_width=True)

    with ch2:
        with st.container(border=True):
            st.markdown("**Net Cash Flow Trend (INR)**")
            ncf_df = build_net_cash_flow_df(data)
            bars = (
                alt.Chart(ncf_df)
                .mark_bar(size=44, cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
                .encode(
                    x=alt.X(
                        "Month:N",
                        sort=list(ncf_df["Month"]),
                        title=None,
                        axis=alt.Axis(labelAngle=0),
                    ),
                    y=alt.Y("Net Cash Flow:Q", title="INR (₹)", axis=alt.Axis(format="~s")),
                    color=alt.Color(
                        "Direction:N",
                        scale=alt.Scale(domain=["Positive", "Negative"], range=["#15803D", "#B91C1C"]),
                        legend=None,
                    ),
                    opacity=alt.condition(
                        alt.datum.Month == selected_label, alt.value(1.0), alt.value(0.55)
                    ),
                    tooltip=["Month", alt.Tooltip("Net Cash Flow:Q", format=",.2f")],
                )
            )
            zero_rule = alt.Chart(ncf_df).mark_rule(color="#94A3B8", strokeDash=[4, 4]).encode(y=alt.datum(0))
            st.altair_chart(_style_chart((bars + zero_rule).properties(height=280)), use_container_width=True)

    ch3, ch4 = st.columns(2)
    with ch3:
        with st.container(border=True):
            st.markdown("**Closing Bank Balance Trend (INR)**")
            bal_df = build_closing_balance_df(data)
            line_base = alt.Chart(bal_df).encode(
                x=alt.X("Month:N", sort=list(bal_df["Month"]), title=None, axis=alt.Axis(labelAngle=0)),
                y=alt.Y("Closing Bank Balance:Q", title="INR (₹)", axis=alt.Axis(format="~s")),
                tooltip=["Month", alt.Tooltip("Closing Bank Balance:Q", format=",.2f")],
            )
            bal_line = line_base.mark_line(strokeWidth=2.5, color="#1E3A5F")
            bal_pts = line_base.mark_point(filled=True, color="#1E3A5F").encode(
                size=alt.condition(alt.datum.Month == selected_label, alt.value(130), alt.value(55))
            )
            st.altair_chart(_style_chart((bal_line + bal_pts).properties(height=280)), use_container_width=True)

    with ch4:
        with st.container(border=True):
            st.markdown("**Receivables vs Payables Outstanding (INR)**")
            rp_df = build_receivables_payables_df(data)
            rp_base = alt.Chart(rp_df).encode(
                x=alt.X(
                    "Month:N",
                    sort=list(rp_df["Month"].unique()),
                    title=None,
                    axis=alt.Axis(labelAngle=0),
                ),
                y=alt.Y("Amount:Q", title="INR (₹)", axis=alt.Axis(format="~s")),
                color=alt.Color(
                    "Series:N",
                    scale=alt.Scale(
                        domain=["Receivables Outstanding", "Payables Outstanding"],
                        range=["#1D4ED8", "#B45309"],
                    ),
                ),
                tooltip=["Month", "Series", alt.Tooltip("Amount:Q", format=",.2f")],
            )
            rp_line = rp_base.mark_line(strokeWidth=2.5)
            rp_pts = rp_base.mark_point(filled=True).encode(
                size=alt.condition(alt.datum.Month == selected_label, alt.value(120), alt.value(55))
            )
            st.altair_chart(_style_chart((rp_line + rp_pts).properties(height=280)), use_container_width=True)

    st.caption("Note: Receivables & Payables Outstanding follow the full-gross open-invoice convention.")

    st.divider()
    st.subheader(f"Top 5 Vendors — {selected_label}")
    with st.container(border=True):
        vendors_df = build_top_vendors_df(data, selected_month)
        if vendors_df.empty:
            st.info("No qualifying vendor purchases recorded for this month.")
        else:
            raw_vendors = m["top_5_vendors"]
            total_exp = float(m["expenses"])
            denom = total_exp if total_exp > 0 else sum(float(i["net_amount"]) for i in raw_vendors) or 1.0
            shares = [round((float(item["net_amount"]) / denom) * 100.0, 1) for item in raw_vendors]
            max_share = max(shares, default=1.0) or 1.0
            display_vendors = vendors_df.copy()
            display_vendors["Share of Expenses"] = shares
            st.dataframe(
                display_vendors,
                use_container_width=True,
                hide_index=True,
                height=212,
                column_config={
                    "Rank": st.column_config.NumberColumn("Rank", width=65, format="%d"),
                    "Vendor": st.column_config.TextColumn("Vendor"),
                    "Net Purchase Amount": st.column_config.TextColumn("Net Purchase Amount"),
                    "Share of Expenses": st.column_config.ProgressColumn(
                        "Share of Expenses",
                        help="Vendor net purchase as a percentage of total monthly expenses",
                        min_value=0.0,
                        max_value=round(max_share * 1.25, 1),
                        format="%.1f%%",
                    ),
                },
            )

    st.divider()
    st.subheader(f"Reconciliation Exceptions — {selected_label}")
    month_exc, unresolved_exc = get_month_exceptions(data, selected_month)
    type_counts = summarize_exception_types(month_exc)

    ec1, ec2, ec3, ec4, ec5 = st.columns(5, gap="small")
    ec1.metric("Month Exceptions", len(month_exc))
    ec2.metric("Unmatched", type_counts["unmatched"])
    ec3.metric("Duplicate", type_counts["duplicate"])
    ec4.metric("Amount Mismatch", type_counts["amount_mismatch"])
    ec5.metric("Needs Review", type_counts["needs_review"])

    with st.container(border=True):
        f1, f2, f3, f4 = st.columns([1, 1, 1.4, 0.7], vertical_alignment="bottom")
        src_filter = f1.selectbox("Filter by Source", ["All", "bank", "tally", "sap"])
        type_filter = f2.selectbox(
            "Filter by Exception Type",
            ["All", "unmatched", "duplicate", "amount_mismatch", "needs_review"],
        )
        search_q = f3.text_input("Search Record ID or Note", placeholder="e.g. PMT-1841 or bank charge")

        exc_df = filter_exceptions_df(month_exc, source_filter=src_filter, type_filter=type_filter)
        if search_q.strip():
            q = search_q.strip().lower()
            mask = exc_df["Record ID"].str.lower().str.contains(q, na=False) | exc_df[
                "Note"
            ].str.lower().str.contains(q, na=False)
            exc_df = exc_df[mask].reset_index(drop=True)

        with f4:
            st.download_button(
                "Export CSV",
                data=exc_df.to_csv(index=False).encode("utf-8"),
                file_name=f"exceptions_{selected_month}.csv",
                mime="text/csv",
                use_container_width=True,
                disabled=exc_df.empty,
            )

        st.caption(f"Showing {len(exc_df)} of {len(month_exc)} exception(s) for {selected_label}")
        if exc_df.empty:
            st.info("No exceptions match the selected filters for this month.")
        else:
            exc_height = min(480, 38 + 35 * len(exc_df))
            st.dataframe(
                exc_df,
                use_container_width=True,
                hide_index=True,
                height=exc_height,
            )

    if unresolved_exc:
        st.warning(
            f"{len(unresolved_exc)} exception(s) could not be mapped to a source date in SQLite."
        )
        st.dataframe(filter_exceptions_df(unresolved_exc), use_container_width=True, hide_index=True)
