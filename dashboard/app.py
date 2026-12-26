"""Zippto Night Owl — Executive BI Dashboard (Streamlit + Plotly).

Run from repository root:
    python -m streamlit run dashboard/app.py

Reads only reviewed public-safe aggregate CSVs in reports/aggregates/.
Never joins dashboard_kpis.csv and dashboard_daily.csv.
"""

from __future__ import annotations

import html
import sys
from io import BytesIO
from pathlib import Path

import pandas as pd
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from dashboard.presentation import masthead, sparkline, weekly_series  # noqa: E402
from dashboard.charts import (  # noqa: E402
    make_arm_orders_by_week_chart,
    make_city_profitability_chart,
    make_daily_contribution_chart,
    make_weekly_demand_chart,
    make_weekly_experiment_chart,
)
from dashboard.metrics import (  # noqa: E402
    ARM_LABELS,
    ARM_OPTIONS,
    ASSIGNED_USERS,
    BAND_LABELS,
    BAND_OPTIONS,
    CITY_LABELS,
    CITY_OPTIONS,
    DAILY_CSV,
    DAYTIME_COMPARISONS_CSV,
    DEFAULT_FILTERS,
    EXPERIMENT_RESULTS_CSV,
    KPI_CSV,
    TOTAL_USERS,
    WEEKLY_EFFECTS_CSV,
    WEEK_OPTIONS,
    aggregate_daily,
    build_week_labels,
    filter_daily,
    format_drilldown_display,
    format_inr,
    format_int,
    format_pct,
    format_pct_points,
    load_daily,
    load_experiment_csv,
    load_kpis,
    reconcile_all_selections,
    select_kpi_row,
    study_windows_match,
    summarize_daily,
)

st.set_page_config(
    page_title="Zippto Night Owl",
    layout="wide",
    initial_sidebar_state="collapsed",
)

PLOTLY_CONFIG = {
    "displaylogo": False,
    "modeBarButtonsToRemove": [
        "select2d",
        "lasso2d",
        "autoScale2d",
        "toggleSpikelines",
    ],
}


# ---------------------------------------------------------------------------
# Cached data loading (public aggregate CSVs only; never joined)
# ---------------------------------------------------------------------------
@st.cache_data(show_spinner=False, max_entries=3)
def get_dashboard_data(kpi_bytes: bytes, daily_bytes: bytes) -> dict:
    kpis = load_kpis(BytesIO(kpi_bytes))
    daily = load_daily(BytesIO(daily_bytes))
    checks = reconcile_all_selections(kpis, daily)
    if not checks["ok"]:
        raise ValueError("Daily totals do not match the KPI export")
    return {
        "kpis": kpis,
        "daily": daily,
        "week_labels": build_week_labels(daily),
        "all_recon": checks,
    }


@st.cache_data(show_spinner=False, max_entries=6)
def get_study_data(name: str, content: bytes) -> pd.DataFrame:
    return load_experiment_csv(name, content)


DATA_ERRORS = (OSError, ValueError, TypeError, KeyError, OverflowError)
CONTROL_DEFAULTS = {
    **{f"filter_{name}": value for name, value in DEFAULT_FILTERS.items()},
    "drill_level": "City",
    "daily_metric_choice": "CM per order (₹)",
}


def _reset_global_filters() -> None:
    st.session_state.update(CONTROL_DEFAULTS)


def _render_kpi_card(
    label: str,
    value: str,
    sub: str,
    tooltip: str,
    accent: str = "accent-slate",
    val_class: str = "",
    series=None,
) -> str:
    if series:
        tooltip += " Sparkline shows weeks 1–8 on a separate scale for this metric."
    return (
        f'<div class="z-kpi-card {accent}" title="{html.escape(tooltip)}">'
        f'<div class="z-kpi-label">{html.escape(label)}</div>'
        f'<div class="z-kpi-value {val_class}">{html.escape(value)}</div>'
        f'<div class="z-kpi-sub">{html.escape(sub)}</div>'
        f"{sparkline(series)}"
        f"</div>"
    )


def _format_ci_pair(low: float, high: float, unit: str) -> str:
    if pd.isna(low):
        return "N/A"
    if unit == "INR":
        return f"[{format_inr(low)}, {format_inr(high)}]"
    if unit == "%":
        return f"[{low:+.2f} pp, {high:+.2f} pp]"
    return f"[{low:+.4f}, {high:+.4f}]"


def _format_p(p: float) -> str:
    """Display executive-readable p-values without extreme scientific notation."""
    if pd.isna(p):
        return "N/A"
    if float(p) < 0.0001:
        return "< 0.0001"
    return f"{float(p):.4f}"


def _format_experiment_table(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Metric": df["metric"].values,
            "Control": [
                format_inr(v) if u == "INR" else (f"{v:.2f}%" if u == "%" else f"{v:.4f}")
                for v, u in zip(df["control"], df["unit"])
            ],
            "Free Delivery": [
                format_inr(v) if u == "INR" else (f"{v:.2f}%" if u == "%" else f"{v:.4f}")
                for v, u in zip(df["treatment"], df["unit"])
            ],
            "Δ Free − Control": [
                format_inr(v, signed=True)
                if u == "INR"
                else (f"{v:+.2f} pp" if u == "%" else f"{v:+.4f}")
                for v, u in zip(df["difference"], df["unit"])
            ],
            "95% CI": [
                _format_ci_pair(lo, hi, u)
                for lo, hi, u in zip(df["low"], df["high"], df["unit"])
            ],
            "Lift": [
                format_pct_points(v, decimals=2, signed=True) for v in df["lift_pct"]
            ],
            "Holm p": [_format_p(p) for p in df["holm_p"]],
        }
    )


# ---------------------------------------------------------------------------
# Tab 1: Executive Overview
# ---------------------------------------------------------------------------
def render_executive_overview(data: dict, palette) -> None:
    kpis_df: pd.DataFrame = data["kpis"]
    daily_df: pd.DataFrame = data["daily"]
    week_labels: dict[int, str] = data["week_labels"]

    with st.container(key="filter_row"):
        city = st.selectbox("City", CITY_OPTIONS, format_func=CITY_LABELS.get, key="filter_city")
        band = st.selectbox("Hour band", BAND_OPTIONS, format_func=BAND_LABELS.get, key="filter_band")
        week = st.selectbox("Launch week", WEEK_OPTIONS, format_func=week_labels.get, key="filter_week")
        arm = st.selectbox("Experiment group", ARM_OPTIONS, format_func=ARM_LABELS.get, key="filter_arm")
        st.button("Reset", icon=":material/restart_alt:", on_click=_reset_global_filters,
                  help="Restore the night view, city breakdown and daily contribution per order.")

    kpi = select_kpi_row(kpis_df, city, band, week, arm)
    daily_slice = filter_daily(daily_df, city, band, week, arm)
    series = weekly_series(kpis_df, city, band, week, arm)

    if arm != "All":
        scope_note = (
            "Both groups pay the same daytime fee." if band == "Day"
            else "Unallocated empty store-night costs apply only under <em>All groups</em>."
        )
        st.markdown(
            '<div class="z-note">'
            "<strong>Observational group view:</strong> Displays the realized order mix for "
            f"<em>{html.escape(ARM_LABELS[arm])}</em>. {scope_note} "
            "For causal per-user impact of free delivery, see the "
            "<strong>Experiment</strong> tab."
            "</div>",
            unsafe_allow_html=True,
        )

    # 6 KPI Cards
    cm_val = kpi["cm_per_order"]
    cm_accent = "accent-teal" if (cm_val is not None and cm_val >= 0) else "accent-rose"
    cm_class = "val-pos" if (cm_val is not None and cm_val >= 0) else "val-neg"
    if cm_val is None:
        cm_accent, cm_class = "accent-slate", ""

    cards_html = (
        '<div class="z-kpi-grid">'
        + _render_kpi_card(
            "Contribution / order",
            format_inr(cm_val),
            f"{format_inr(kpi['margin'])} total",
            "Net revenue less rider, packaging and applicable night store costs, per delivery.",
            series=series.get("cm_per_order"),
            accent=f"featured {cm_accent}",
            val_class=cm_class,
        )
        + _render_kpi_card(
            "Delivered orders",
            format_int(kpi["orders"]),
            f"{format_int(kpi['buyers'])} unique buyers",
            "Genuine post-launch deliveries (includes fully refunded orders), placed in IST.",
            series=series.get("orders"),
        )
        + _render_kpi_card(
            "Gross GMV",
            format_inr(kpi["gmv"], decimals=2),
            "Before refunds",
            "Gross Merchandise Value before refunds. Official contribution uses Gross GMV − discount.",
            series=series.get("gmv"),
            accent="z-money",
        )
        + _render_kpi_card(
            "Average order value",
            format_inr(kpi["aov"], decimals=2),
            "Gross GMV ÷ orders",
            "Weighted average order value across all deliveries in the selected view.",
            series=series.get("aov"),
            accent="accent-slate",
        )
        + _render_kpi_card(
            "Repeat rate",
            format_pct(kpi["repeat_rate"], decimals=2),
            f"{format_int(kpi['repeat_buyers'])} of {format_int(kpi['buyers'])} buyers",
            "Share of unique buyers in this exact view with ≥ 2 delivered orders.",
            series=series.get("repeat_rate"),
            accent="accent-slate",
        )
        + _render_kpi_card(
            "On-time rate",
            format_pct(kpi["on_time_rate"], decimals=2),
            {"Day": "10-minute promise", "Night": "15-minute promise", "All": "Day 10 min · Night 15 min"}[band],
            f"{format_int(kpi['on_time'])} of {format_int(kpi['orders'])} deliveries met their order-level delivery promise.",
            series=series.get("on_time_rate"),
            accent="accent-slate",
        )
        + "</div>"
    )
    st.markdown(cards_html, unsafe_allow_html=True)

    daily_cm = aggregate_daily(daily_slice, ["order_date"])["contribution"]
    rate = kpi["cm_pct_gmv"]
    if rate is None:
        insight = f"Total contribution was {format_inr(kpi['margin'])}."
    elif rate == 0:
        insight = "The selection broke even."
    else:
        insight = f"Contribution was {format_inr(rate * 100, signed=True)} per ₹100 of gross GMV."
    profitable = int(daily_cm.gt(0).sum())
    if len(daily_cm) and daily_cm.lt(0).all():
        day_summary = f"Losses on all {len(daily_cm)} days."
    else:
        day_summary = f"Positive on {profitable} of {len(daily_cm)} days."
    trend_label = "W1–W8" if not week else f"Week {week}"
    st.markdown(
        '<div class="z-takeaway z-brief">'
        f'<span><strong>{insight}</strong> <span>{day_summary}</span></span>'
        f'<span>{html.escape(CITY_LABELS[city])} · {band if band != "All" else "All bands"} · '
        f'{trend_label} · {html.escape(ARM_LABELS[arm])}</span>'
        '</div>', unsafe_allow_html=True,
    )

    left_col, right_col = st.columns([1.0, 1.15], gap="small")
    with left_col:
        with st.container(border=True, key="panel_city"):
            sub_city = (
                ("Rupees per order after rider and packaging costs." if band == "Day"
                 else "Rupees per order after delivery and night store costs.")
                if city == "All"
                else f"Filtered to {city}. Select 'All cities' to compare all four markets."
            )
            st.markdown(
                '<div class="z-section-title">Contribution by city</div>'
                f'<div class="z-section-sub">{html.escape(sub_city)}</div>',
                unsafe_allow_html=True,
            )
            fig_city = make_city_profitability_chart(daily_slice, palette=palette)
            st.plotly_chart(fig_city, width="stretch", theme=None, config=PLOTLY_CONFIG)

    with right_col:
        with st.container(border=True, key="panel_week"):
            sub_week = (
                "Delivered orders by launch week, Monday to Sunday."
                if week == 0
                else f"Filtered to {week_labels[week]}. Select 'All weeks' to view the 8-week trend."
            )
            if band == "All":
                sub_week += " Compare the total with day and night volumes."
            st.markdown(
                '<div class="z-section-title">Weekly demand</div>'
                f'<div class="z-section-sub">{html.escape(sub_week)}</div>',
                unsafe_allow_html=True,
            )
            fig_week = make_weekly_demand_chart(daily_slice, band=band, palette=palette)
            st.plotly_chart(fig_week, width="stretch", theme=None, config=PLOTLY_CONFIG)

    # Row 2 Chart: Daily contribution
    with st.container(border=True, key="panel_daily"):
        dc_head, dc_toggle = st.columns([3.0, 1.35], vertical_alignment="center")
        with dc_head:
            st.markdown(
                '<div class="z-section-title">Daily contribution</div>'
                '<div class="z-section-sub">'
                "Teal marks break-even or better. Red marks a loss."
                "</div>",
                unsafe_allow_html=True,
            )
        with dc_toggle:
            daily_metric_choice = st.radio(
                "Display metric",
                options=("CM per order (₹)", "Total contribution (₹)"),
                horizontal=True,
                label_visibility="collapsed",
                key="daily_metric_choice",
            )
        metric_key = "cm_per_order" if daily_metric_choice.startswith("CM") else "contribution"
        fig_daily = make_daily_contribution_chart(
            daily_slice,
            metric=metric_key, palette=palette,
            weighted_cm_per_order=kpi["cm_per_order"],
        )
        st.plotly_chart(fig_daily, width="stretch", theme=None, config=PLOTLY_CONFIG)

    # Row 3: Streamlined Drill-Down (strictly driven by main top filters)
    render_drilldown(daily_slice)
    render_study_context(kpis_df)


def render_drilldown(daily_slice: pd.DataFrame) -> None:
    """Single clean drill-down toolbar driven strictly by the top global filters."""
    with st.container(border=True, key="panel_breakdown"):
        st.markdown(
            '<div class="z-section-title">Order breakdown</div>'
            '<div class="z-section-sub">'
            "Explore orders, gross GMV, net contribution, and contribution per order for the active filters above."
            "</div>",
            unsafe_allow_html=True,
        )

        d1, d2 = st.columns([3.0, 0.9], vertical_alignment="bottom")
        with d1:
            level = st.radio(
                "Break down by",
                options=("City", "Week", "Order Date"),
                horizontal=True,
                key="drill_level",
            )

        if level == "City":
            grouped = aggregate_daily(daily_slice, ["city"]).sort_values(
                "cm_per_order", ascending=True
            )
        elif level == "Week":
            grouped = aggregate_daily(daily_slice, ["city", "week", "week_start"]).sort_values(
                ["city", "week"]
            )
        else:
            grouped = aggregate_daily(daily_slice, ["city", "week", "order_date"]).sort_values(
                ["city", "order_date"]
            )

        summary = summarize_daily(daily_slice)
        display_df = format_drilldown_display(grouped, total_orders=summary["orders"])
        csv_bytes = grouped.to_csv(index=False).encode("utf-8")

        with d2:
            st.download_button(
                "Download CSV",
                data=csv_bytes,
                file_name=f"zippto_breakdown_{level.lower().replace(' ', '_')}.csv",
                mime="text/csv",
                width="stretch",
            )

        if display_df.empty:
            st.info("No records match the active filters.")
        else:
            height_px = min(440, max(165, 38 + 35 * len(display_df)))
            st.dataframe(
                display_df,
                hide_index=True,
                width="stretch",
                height=height_px,
                column_config={
                    "Orders": st.column_config.NumberColumn(format="localized"),
                    "Week": st.column_config.NumberColumn(format="W%d"),
                    "Share": st.column_config.NumberColumn("Order share", format="percent"),
                    "On-Time": st.column_config.NumberColumn(format="percent"),
                    **{name: st.column_config.DatetimeColumn(format="DD MMM YYYY", width=130)
                       for name in ("Week Start", "Order Date")},
                    **{name: st.column_config.NumberColumn(format="₹%.2f", width=138)
                       for name in ("Gross GMV", "AOV", "Contribution", "CM / Order")},
                },
            )

        cm_color = "var(--good)" if (summary["cm_per_order"] or 0) >= 0 else "var(--bad)"
        st.markdown(
            '<div class="z-total-strip">'
            '<span><strong>Total for current selection:</strong></span>'
            f'<span>Orders: <b>{format_int(summary["orders"])}</b></span>'
            f'<span>Gross GMV: <b>{format_inr(summary["gmv"])}</b></span>'
            f'<span>Contribution: <b style="color:{cm_color};">{format_inr(summary["contribution"])}</b></span>'
            f'<span>CM / order: <b style="color:{cm_color};">{format_inr(summary["cm_per_order"])}</b></span>'
            f'<span>On-time: <b>{format_pct(summary["on_time_rate"])}</b></span>'
            "</div>",
            unsafe_allow_html=True,
        )


def render_study_context(kpis_df: pd.DataFrame) -> None:
    night = select_kpi_row(kpis_df, "All", "Night", 0, "All")
    day = select_kpi_row(kpis_df, "All", "Day", 0, "All")
    # The common-threshold statistic comes from reports/unit_economics.md.
    st.markdown(
        '<div class="z-note"><strong>Network-wide study · all eight weeks · fixed across filters</strong><br>'
        f"Night contribution averaged {format_inr(night['cm_per_order'])} per order versus "
        f"{format_inr(day['cm_per_order'])} by day. "
        f"At night, {format_pct(night['on_time_rate'])} met the 15-minute promise. "
        f"By day, {format_pct(day['on_time_rate'])} met the 10-minute promise. "
        "Under the same 10-minute threshold, <strong>28.35%</strong> of night orders were on time.</div>",
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Tab 2: Randomized Free-Delivery Experiment (ITT)
# ---------------------------------------------------------------------------
def _holm_label(row: pd.Series) -> str:
    if pd.isna(row.holm_p):
        return "Unavailable"
    return "Significant" if row.holm_p < 0.05 else "Inconclusive"


def _direction(delta: float) -> str:
    return "higher" if delta > 0 else "lower" if delta < 0 else "unchanged"


def render_experiment_tab(data: dict, palette) -> None:
    exp_results: pd.DataFrame | None = data["exp_results"]
    weekly_effects: pd.DataFrame | None = data["weekly_effects"]
    daytime_comp: pd.DataFrame | None = data["daytime_comp"]

    if (exp_results is None or weekly_effects is None
            or not study_windows_match(exp_results, weekly_effects)):
        st.warning("Experiment results are unavailable. Check the outcome and weekly summary files.")
        return

    st.markdown(
        '<div class="z-note">'
        f"<strong>Intention-to-treat (ITT) · all {TOTAL_USERS:,} assigned users</strong> · "
        f"{ASSIGNED_USERS['control']:,} Control and {ASSIGNED_USERS['free_delivery']:,} Free delivery. "
        "Weeks 1–8 include users with zero orders. "
        "Overview filters do not apply. <strong>Each ITT delta (Δ) is Free minus Control.</strong> "
        "Lift is relative to a positive Control value and requires a nonnegative Free value."
        "</div>",
        unsafe_allow_html=True,
    )

    outcomes = exp_results.set_index("metric")
    m_ord = outcomes.loc["Night orders / user"]
    m_vcm = outcomes.loc["Night variable contribution / user"]
    m_fee = outcomes.loc["Night delivery fees / user"]
    m_comb = outcomes.loc["Combined variable contribution / user"]

    cards = '<div class="z-exp-grid">'
    cards += _render_kpi_card(
        "Night Orders / User Lift",
        format_pct_points(m_ord["lift_pct"], decimals=2, signed=True),
        f"{m_ord['treatment']:.4f} vs {m_ord['control']:.4f} · Holm p {_format_p(m_ord['holm_p'])}",
        f"95% CI for difference: {_format_ci_pair(m_ord['low'], m_ord['high'], m_ord['unit'])}",
        accent="accent-blue",
    )
    val_cls = "val-neg" if m_vcm["difference"] < 0 else "val-pos"
    acc = "accent-rose" if m_vcm["difference"] < 0 else "accent-teal"
    cards += _render_kpi_card(
        "Δ Night Variable CM / User",
        format_inr(m_vcm["difference"], decimals=2, signed=True),
        f"95% CI {_format_ci_pair(m_vcm['low'], m_vcm['high'], 'INR')} · Holm p {_format_p(m_vcm['holm_p'])}",
        f"Free: {format_inr(m_vcm['treatment'])} vs Control: {format_inr(m_vcm['control'])}",
        accent=acc,
        val_class=val_cls,
    )
    cards += _render_kpi_card(
        "Δ Night Fees / User",
        format_inr(m_fee["difference"], decimals=2, signed=True),
        f"Control {format_inr(m_fee['control'])} → Free {format_inr(m_fee['treatment'])}",
        "Difference in night delivery fee revenue per assigned user.",
        accent="accent-rose" if m_fee["difference"] < 0 else "accent-teal",
        val_class="val-neg" if m_fee["difference"] < 0 else "val-pos",
    )
    val_cls = "val-neg" if m_comb["difference"] < 0 else "val-pos"
    cards += _render_kpi_card(
        "Δ Combined Variable CM / User",
        format_inr(m_comb["difference"], decimals=2, signed=True),
        f"Holm p = {_format_p(m_comb['holm_p'])} · {_holm_label(m_comb)}",
        f"Day + Night variable CM per assigned user. 95% CI {_format_ci_pair(m_comb['low'], m_comb['high'], 'INR')}.",
        accent="accent-slate",
        val_class=val_cls,
    )
    cards += "</div>"
    st.markdown(cards, unsafe_allow_html=True)

    st.markdown(
        '<div class="z-takeaway"><strong>Free delivery vs Control</strong> · '
        f'Night orders per assigned user were {_direction(m_ord.difference)} ({m_ord.difference:+.3f}). '
        f'Night variable contribution per user was {_direction(m_vcm.difference)} '
        f'({format_inr(m_vcm.difference, signed=True)}).</div>',
        unsafe_allow_html=True,
    )

    st.caption(
        "Variable contribution is revenue after rider and packaging costs. "
        "Allocated contribution also includes a share of store costs. "
        "Changes in those shares do not measure fixed-cost savings."
    )

    orders = weekly_effects.loc[weekly_effects.metric == "night_orders"]
    periods = orders.loc[orders.window != "week"].set_index("window")["difference"]
    weeks = orders.loc[orders.window == "week"]
    ec1, ec2 = st.columns(2, gap="small")
    with ec1:
        with st.container(border=True, key="panel_lift"):
            st.markdown(
                '<div class="z-section-title">Weekly lift in night orders · 95% CI</div>'
                '<div class="z-section-sub">'
                "Weekly tests are exploratory. Purple indicates unadjusted p &lt; 0.05. "
                "The intervals show uncertainty around each week's lift."
                "</div>",
                unsafe_allow_html=True,
            )
            if weeks[["lift_pct", "lift_low_pct", "lift_high_pct", "p"]].isna().any().any():
                st.info("Weekly lift or its interval is undefined for at least one week.")
            else:
                st.plotly_chart(
                    make_weekly_experiment_chart(weekly_effects, palette=palette),
                    width="stretch",
                    theme=None,
                    config=PLOTLY_CONFIG,
                )
    with ec2:
        with st.container(border=True, key="panel_groups"):
            st.markdown(
                '<div class="z-section-title">Night orders per assigned user</div>'
                '<div class="z-section-sub">'
                f"Free minus Control was {periods['early']:+.4f} in weeks 1–4 and "
                f"{periods['late']:+.4f} in weeks 5–8, including inactive users."
                "</div>",
                unsafe_allow_html=True,
            )
            st.plotly_chart(
                make_arm_orders_by_week_chart(weekly_effects, palette=palette),
                width="stretch",
                theme=None,
                config=PLOTLY_CONFIG,
            )

    # Paired four-week comparison from reports/experiment_analysis.md.
    st.markdown(
        '<div class="z-takeaway"><strong>Fixed study finding · Early versus late interaction</strong> · '
        "For each assigned user, the study subtracted night orders in weeks 1–4 from those in weeks 5–8. "
        "The difference in these changes (Free minus Control) was <strong>−0.0477 orders per assigned user</strong> "
        "(95% CI [−0.0637, −0.0317], p = 5.43e-09). "
        "The interval lies below zero, supporting a weaker demand effect in the later weeks. "
        "Eight weeks of exposure cannot establish whether novelty wore off or a long-term habit formed.</div>",
        unsafe_allow_html=True,
    )

    with st.container(border=True, key="panel_results"):
        st.markdown(
            '<div class="z-section-title">Experiment Outcomes</div>'
            '<div class="z-section-sub">'
            "Use Holm-adjusted p-values for significance within each outcome family. The 95% intervals are unadjusted."
            "</div>",
            unsafe_allow_html=True,
        )

        primary_df = exp_results[exp_results["family"].str.lower() == "primary"]
        secondary_df = exp_results[exp_results["family"].str.lower() != "primary"]

        st.markdown(
            '<div class="z-subtable-label">Primary Outcomes</div>',
            unsafe_allow_html=True,
        )
        st.dataframe(
            _format_experiment_table(primary_df),
            hide_index=True,
            width="stretch",
            height=115,
        )

        st.markdown(
            '<div class="z-subtable-label">Secondary Outcomes</div>'
            '<div class="z-section-sub">The orders-per-buyer comparison includes only people who bought at night after assignment. '
            'The comparison is descriptive because the offer may change who buys.</div>',
            unsafe_allow_html=True,
        )
        st.dataframe(
            _format_experiment_table(secondary_df),
            hide_index=True,
            width="stretch",
            height=min(420, 38 + 35 * len(secondary_df)),
        )

    if daytime_comp is None:
        st.warning("The observational daytime comparison is missing or invalid.")
    else:
        with st.container(border=True, key="panel_day"):
            st.markdown(
                '<div class="z-section-title">Daytime Cannibalization Check (Night Buyers vs Non-Buyers)</div>'
                '<div class="z-section-sub">'
                "These observational differences are night buyers minus non-buyers. Customers chose whether to buy, "
                "so the comparison cannot establish a causal effect on daytime demand."
                "</div>",
                unsafe_allow_html=True,
            )
            metric_labels = {"orders": "Orders", "gmv": "GMV"}
            dt_tbl = pd.DataFrame(
                {
                    "Cohort": daytime_comp["cohort"],
                    "Metric": [metric_labels.get(m, str(m).title()) for m in daytime_comp["metric"]],
                    "Period": daytime_comp["period"],
                    "Non-Buyer Mean": [
                        format_inr(v) if m == "gmv" else f"{v:.3f}"
                        for v, m in zip(daytime_comp["nonbuyer_mean"], daytime_comp["metric"])
                    ],
                    "Buyer Mean": [
                        format_inr(v) if m == "gmv" else f"{v:.3f}"
                        for v, m in zip(daytime_comp["buyer_mean"], daytime_comp["metric"])
                    ],
                    "Difference": [
                        format_inr(v, signed=True) if m == "gmv" else f"{v:+.3f}"
                        for v, m in zip(daytime_comp["difference"], daytime_comp["metric"])
                    ],
                    "95% CI": [
                        "N/A" if pd.isna(lo) else f"[{format_inr(lo)}, {format_inr(hi)}]"
                        if m == "gmv"
                        else f"[{lo:+.3f}, {hi:+.3f}]"
                        for lo, hi, m in zip(
                            daytime_comp["low"], daytime_comp["high"], daytime_comp["metric"]
                        )
                    ],
                    "p-value": [_format_p(p) for p in daytime_comp["p"]],
                }
            )
            st.dataframe(dt_tbl, hide_index=True, width="stretch", height=320)

    recommendation = ""
    if (m_ord.holm_p < 0.05 and m_ord.difference > 0 and m_vcm.holm_p < 0.05
            and m_vcm.difference < 0 and m_comb.holm_p >= 0.05):
        recommendation = " Keep the ₹25 night fee as the default and test a targeted waiver before expanding."
    st.markdown(
        '<div class="z-takeaway"><strong>After Holm correction</strong> · '
        f'Night orders per user ({_holm_label(m_ord).lower()}) and night variable contribution per user '
        f'({_holm_label(m_vcm).lower()}) are the primary outcomes. The combined day and night variable '
        f'contribution result is {_holm_label(m_comb).lower()}.{recommendation}</div>',
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# Tab 3: Methodology & Definitions
# ---------------------------------------------------------------------------
def render_methodology_tab(data: dict) -> None:
    kpis_df: pd.DataFrame = data["kpis"]
    daily_df: pd.DataFrame = data["daily"]
    all_recon: dict = data["all_recon"]

    left, right = st.columns(2, gap="small")
    with left:
        st.markdown(
            '<div class="z-def-card">'
            "<h4>Gross GMV vs Net GMV</h4>"
            "<p>Dashboard KPI cards, charts, and breakdown tables display <strong>Gross GMV</strong> "
            "(order value before refunds), matching <code>dashboard_kpis.csv</code>, "
            "<code>dashboard_daily.csv</code>, and the official unit economics methodology.</p>"
            "<p><strong>Net GMV</strong> deducts refunded amounts and is tracked separately in the "
            "project reports (post-launch refund share: 1.81% by day, 2.72% at night). "
            "Refund-adjusted contribution is reported as a sensitivity analysis rather than official CM.</p>"
            "</div>"
            '<div class="z-def-card">'
            "<h4>Contribution Margin & Fixed Store Costs</h4>"
            "<ul>"
            "<li><strong>Net revenue:</strong> 22% × (Gross GMV − discount) + recorded delivery fee</li>"
            "<li><strong>Variable costs:</strong> Hourly rider cost + ₹7.00 packaging per delivery</li>"
            "<li><strong>Night store cost:</strong> ₹2,300.00 per enabled store-night (16 stores × 56 nights)</li>"
            "<li><strong>Allocation:</strong> Occupied store-nights allocate ₹2,300 equally across all genuine "
            "night deliveries in that store-night before applying experiment filters. Empty store-nights (0 orders) "
            "preserve unallocated cost under <code>All groups</code> via <code>idle_cost</code>.</li>"
            "</ul>"
            "</div>"
            '<div class="z-def-card">'
            "<h4>Repeat Rate & Non-Additivity</h4>"
            "<p>A repeat buyer has <strong>at least two delivered orders within the selected scope</strong>. "
            "A customer buying once in Week 1 and once in Week 2 is a repeat buyer across All weeks, "
            "but not in either single week.</p>"
            "<p>Consequently, rows in <code>dashboard_kpis.csv</code> overlap. The dashboard always selects "
            "<strong>exactly one</strong> KPI row matching all four filters and never sums KPI rows or "
            "averages repeat rates across cities or weeks.</p>"
            "</div>",
            unsafe_allow_html=True,
        )

    with right:
        st.markdown(
            '<div class="z-def-card">'
            "<h4>Time Windows, Bands & On-Time SLA</h4>"
            "<ul>"
            "<li><strong>Time zone:</strong> UTC (Z-marked) legacy POS timestamps converted to IST (+05:30); unmarked app timestamps interpreted as IST. Original order placement sets date and band.</li>"
            "<li><strong>Launch window:</strong> Weeks 1–8 (28 September – 22 November 2026).</li>"
            "<li><strong>Night band:</strong> 00:00 inclusive to 04:00 exclusive IST.</li>"
            "<li><strong>Day band:</strong> 04:00–00:00 IST, ending at the next midnight.</li>"
            "<li><strong>On-time SLA:</strong> Delivery within 15 minutes at night or 10 minutes by day.</li>"
            "<li><strong>Control vs Free delivery fees:</strong> Control pays ₹25 night / ₹15 day; Free delivery waives the night fee only.</li>"
            "</ul>"
            "</div>"
            '<div class="z-def-card">'
            "<h4>Aggregation & Zero-Denominator Rules</h4>"
            "<ul>"
            "<li><code>AOV = GMV ÷ orders</code></li>"
            "<li><code>CM / order = SUM(margin − idle_cost) ÷ SUM(orders)</code> for grouped daily views</li>"
            "<li><code>Repeat rate = repeat_buyers ÷ buyers</code> (KPI table only)</li>"
            "<li><code>On-time rate = on_time ÷ orders</code></li>"
            "<li>Individual row ratios are never averaged. Zero denominators display <code>N/A</code>.</li>"
            "<li>KPI and Daily CSVs are never joined.</li>"
            "</ul>"
            "</div>"
            '<div class="z-def-card">'
            "<h4>Data Sources & Public Safety</h4>"
            "<p>This application reads only reviewed public-safe aggregate CSV exports under <code>reports/aggregates/</code>. "
            "It requires no DuckDB database, no raw customer or order records, and no credentials.</p>"
            "<ul>"
            "<li><code>dashboard_kpis.csv</code> — 405 unique filter combinations</li>"
            "<li><code>dashboard_daily.csv</code> — daily totals by city, band, week, arm</li>"
            "<li><code>experiment_results.csv</code>, <code>weekly_effects.csv</code> — randomised study summaries, including descriptive buyer comparisons</li>"
            "<li><code>daytime_comparisons.csv</code> — observational daytime comparison (night buyers vs non-buyers)</li>"
            "</ul>"
            "</div>",
            unsafe_allow_html=True,
        )

    # Live data reconciliation summary (governance view — kept exclusively on Tab 3)
    with st.container(border=True, key="panel_integrity"):
        idle_nonzero = int((daily_df["idle_cost"] != 0).sum())
        st.markdown(
            f'<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:0.5rem;">'
            f'<div class="z-section-title" style="margin:0;">Live Aggregate Integrity Check</div>'
            '<span class="z-badge-ok">Keys and additive totals verified</span>'
            f"</div>"
            f'<div class="z-total-strip" style="margin-top:0.75rem;">'
            f'<span>KPI rows: <b>{len(kpis_df):,}</b></span>'
            f'<span>Daily rows: <b>{len(daily_df):,}</b></span>'
            f'<span>Combinations reconciled: <b>{all_recon["checked"]:,}</b></span>'
            f'<span>Mismatches: <b>{all_recon["mismatches"]}</b></span>'
            f'<span>Non-zero idle cost rows: <b>{idle_nonzero}</b></span>'
            f'<span>Date range: <b>{daily_df["order_date"].min().strftime("%d %b %Y")} – {daily_df["order_date"].max().strftime("%d %b %Y")}</b></span>'
            f"</div>",
            unsafe_allow_html=True,
        )

        st.caption(
            "Checks cover all selections, order and on-time counts, gross GMV and contribution after idle costs. "
            "Buyer counts are checked for consistency across assignments. Daily totals cannot independently "
            "reconstruct distinct or repeat buyers."
        )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def main() -> None:
    for key, value in CONTROL_DEFAULTS.items():
        st.session_state.setdefault(key, value)

    palette = masthead()

    # Cache the exact bytes parsed, so replacing a file at the same path refreshes the view.
    try:
        data = get_dashboard_data(KPI_CSV.read_bytes(), DAILY_CSV.read_bytes())
    except DATA_ERRORS:
        st.error("Dashboard unavailable. Check dashboard_kpis.csv and dashboard_daily.csv "
                 "for missing files, invalid values or inconsistent totals, then reload.")
        return

    for key, path in (("exp_results", EXPERIMENT_RESULTS_CSV), ("weekly_effects", WEEKLY_EFFECTS_CSV),
                      ("daytime_comp", DAYTIME_COMPARISONS_CSV)):
        try:
            data[key] = get_study_data(path.name, path.read_bytes())
        except DATA_ERRORS:
            data[key] = None

    tab_exec, tab_exp, tab_meth = st.tabs(
        ["Overview", "Experiment", "Methodology"]
    )
    with tab_exec:
        render_executive_overview(data, palette)
    with tab_exp:
        render_experiment_tab(data, palette)
    with tab_meth:
        render_methodology_tab(data)

    st.markdown(
        '<div class="z-footer">'
        "Zippto Night Owl · 28 Sep – 22 Nov 2026 · All times IST · Amounts in INR"
        "</div>",
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
