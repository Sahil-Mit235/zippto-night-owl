"""Plotly chart builders with per-session light and dark palettes."""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import plotly.graph_objects as go

from dashboard.metrics import (
    aggregate_daily,
    format_inr,
    format_inr_compact,
    format_int,
    format_pct,
)

@dataclass(frozen=True)
class Palette:
    text: str = "#19263e"
    muted: str = "#596985"
    grid: str = "#e7ebf2"
    border: str = "#d3daea"
    surface: str = "#ffffff"
    accent: str = "#5346cf"
    amber: str = "#b86108"
    positive: str = "#088674"
    negative: str = "#d44961"
    neutral: str = "#7c8ba5"
    note: str = "#f3f2ff"


LIGHT = Palette()
DARK = Palette(
    text="#e9edf9", muted="#b0bdd6", grid="#2b3951", border="#3b4961",
    surface="#172238", accent="#a79aff", amber="#ffb967", positive="#46d3b9",
    negative="#ff788b", neutral="#9cacc5", note="#292d52",
)
FONT_FAMILY = "system-ui, Segoe UI, sans-serif"


def _fmt_p_hover(p: float) -> str:
    if pd.isna(p):
        return "N/A"
    if float(p) < 0.0001:
        return "< 0.0001"
    return f"{float(p):.4f}"


def _base_layout(
    palette: Palette,
    height: int = 330,
    margin: dict | None = None,
    showlegend: bool = False,
) -> dict:
    return dict(
        height=height,
        paper_bgcolor=palette.surface,
        plot_bgcolor=palette.surface,
        font=dict(family=FONT_FAMILY, color=palette.text, size=12),
        margin=margin or dict(l=76, r=24, t=24, b=48),
        hoverlabel=dict(
            bgcolor=palette.text,
            bordercolor=palette.text,
            font=dict(family=FONT_FAMILY, size=13, color=palette.surface),
            align="left",
        ),
        showlegend=showlegend,
    )


def _empty_figure(palette: Palette, message: str, height: int = 320) -> go.Figure:
    fig = go.Figure()
    fig.update_layout(**_base_layout(palette, height=height))
    fig.add_annotation(
        text=message,
        xref="paper",
        yref="paper",
        x=0.5,
        y=0.5,
        showarrow=False,
        font=dict(size=13, color=palette.muted, family=FONT_FAMILY),
    )
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return fig


def make_city_profitability_chart(daily_slice: pd.DataFrame, *, palette: Palette = LIGHT) -> go.Figure:
    """Horizontal bar chart of weighted CM/order by city with a zero reference line."""
    city_df = aggregate_daily(daily_slice, ["city"])
    if city_df.empty:
        return _empty_figure(palette, "No city records match the current filters.")

    city_df = city_df.copy()
    city_df["cm_num"] = pd.to_numeric(city_df["cm_per_order"], errors="coerce")
    city_df = city_df.dropna(subset=["cm_num"])
    if city_df.empty:
        return _empty_figure(palette, "Contribution per order is undefined (zero orders) for this selection.")

    city_df = city_df.sort_values("cm_num", ascending=True).reset_index(drop=True)

    colors = [palette.positive if v >= 0 else palette.negative for v in city_df["cm_num"]]
    labels = [format_inr(v, decimals=2) for v in city_df["cm_num"]]
    hover_text = [
        (
            f"<b>{row.city}</b><br>"
            f"Contribution / order: <b>{format_inr(row.cm_num)}</b><br>"
            f"Total contribution: {format_inr(row.contribution)}<br>"
            f"Orders: {format_int(row.orders)}<br>"
            f"Gross GMV: {format_inr(row.gmv)}<br>"
            f"AOV: {format_inr(row.aov)}<br>"
            f"On-time: {format_pct(row.on_time_rate)}"
        )
        for row in city_df.itertuples(index=False)
    ]

    fig = go.Figure(
        go.Bar(
            x=city_df["cm_num"],
            y=city_df["city"],
            orientation="h",
            marker=dict(color=colors, line=dict(width=0)),
            text=labels,
            textposition="auto",
            insidetextfont=dict(size=12, color=palette.surface),
            outsidetextfont=dict(size=12, color=palette.text),
            textangle=0,
            cliponaxis=False,
            hovertext=hover_text,
            hovertemplate="%{hovertext}<extra></extra>",
            width=0.51 if len(city_df) > 1 else 0.22,
        )
    )

    min_v = float(city_df["cm_num"].min())
    max_v = float(city_df["cm_num"].max())
    span = max(abs(max_v - min_v), abs(min_v), abs(max_v), 10.0)
    x_min = min(0.0, min_v) - (0.28 * span if min_v < 0 else 0.05 * span)
    x_max = max(0.0, max_v) + (0.28 * span if max_v > 0 else 0.08 * span)

    fig.add_vline(x=0, line_width=1.3, line_color=palette.text, opacity=0.75)
    fig.update_layout(
        **_base_layout(palette, height=248, margin=dict(l=78, r=16, t=8, b=32)),
        xaxis=dict(
            title=dict(
                text="",
                font=dict(size=11, color=palette.muted),
                standoff=10,
            ),
            range=[x_min, x_max],
            gridcolor=palette.grid,
            zeroline=False,
            tickfont=dict(size=11, color=palette.muted),
            tickprefix="\u20b9",
            automargin=True,
        ),
        yaxis=dict(
            title=dict(text="", standoff=12),
            tickfont=dict(size=12, color=palette.text),
            categoryorder="array",
            categoryarray=city_df["city"].tolist(),
            automargin=True,
        ),
        bargap=0.35,
        barcornerradius=5,
    )
    return fig


def make_weekly_demand_chart(daily_slice: pd.DataFrame, band: str, *, palette: Palette = LIGHT) -> go.Figure:
    """Line chart with point markers showing weekly orders using exact Monday dates."""
    if daily_slice.empty:
        return _empty_figure(palette, "No weekly demand records match the current filters.")

    fig = go.Figure()

    if band == "All":
        by_band = aggregate_daily(daily_slice, ["week", "week_start", "band"]).sort_values(
            "week_start"
        )
        totals = aggregate_daily(daily_slice, ["week", "week_start"]).sort_values("week_start")

        series_specs = [
            ("Total", totals, palette.text, "solid", 2.5, 7),
            ("Day", by_band[by_band["band"] == "Day"], palette.amber, "dot", 2.0, 6),
            ("Night", by_band[by_band["band"] == "Night"], palette.accent, "dash", 2.0, 6),
        ]
        for label, sdf, color, dash, width, msize in series_specs:
            if sdf.empty:
                continue
            hover = [
                (
                    f"<b>{label} · Week {int(r.week)}</b> ({r.week_start.strftime('%d %b %Y')})<br>"
                    f"Orders: <b>{format_int(r.orders)}</b><br>"
                    f"Gross GMV: {format_inr(r.gmv)}<br>"
                    f"Contribution / order: {format_inr(r.cm_per_order)}<br>"
                    f"On-time: {format_pct(r.on_time_rate)}"
                )
                for r in sdf.itertuples(index=False)
            ]
            fig.add_trace(
                go.Scatter(
                    x=sdf["week_start"],
                    y=sdf["orders"],
                    mode="lines+markers",
                    name=label,
                    line=dict(color=color, width=width, dash=dash),
                    marker=dict(size=msize, color=color, line=dict(color=palette.surface, width=1.4)),
                    hovertext=hover,
                    hovertemplate="%{hovertext}<extra></extra>",
                )
            )
        all_weeks = totals[["week", "week_start"]].drop_duplicates().sort_values("week_start")
        y_max = float(totals["orders"].max()) if not totals.empty else 10.0
    else:
        weekly = aggregate_daily(daily_slice, ["week", "week_start"]).sort_values("week_start")
        color = palette.accent if band == "Night" else palette.amber
        fill_rgba = "rgba(110,92,240,0.12)" if band == "Night" else "rgba(217,119,6,0.1)"
        hover = [
            (
                f"<b>{band} · Week {int(r.week)}</b> ({r.week_start.strftime('%d %b %Y')})<br>"
                f"Orders: <b>{format_int(r.orders)}</b><br>"
                f"Gross GMV: {format_inr(r.gmv)}<br>"
                f"Total contribution: {format_inr(r.contribution)}<br>"
                f"Contribution / order: {format_inr(r.cm_per_order)}<br>"
                f"On-time: {format_pct(r.on_time_rate)}"
            )
            for r in weekly.itertuples(index=False)
        ]
        fig.add_trace(
            go.Scatter(
                x=weekly["week_start"],
                y=weekly["orders"],
                mode="lines+markers+text" if len(weekly) == 1 else "lines+markers",
                name=band,
                line=dict(color=color, width=2.4),
                fill="tozeroy",
                fillcolor=fill_rgba,
                marker=dict(size=8, color=color, line=dict(color=palette.surface, width=1.5)),
                text=[format_int(v) for v in weekly["orders"]],
                textposition="top center",
                textfont=dict(size=10.5, color=palette.muted, family=FONT_FAMILY),
                cliponaxis=False,
                hovertext=hover,
                hovertemplate="%{hovertext}<extra></extra>",
            )
        )
        all_weeks = weekly[["week", "week_start"]].drop_duplicates().sort_values("week_start")
        y_max = float(weekly["orders"].max()) if not weekly.empty else 10.0

    # A line without an area can use a tighter scale. Keep the full range for totals.
    y_min = 0
    y_top = max(y_max * 1.22, 10)
    if band != "All" and len(weekly) > 1:
        low = float(weekly["orders"].min())
        pad = max((y_max - low) * .28, y_max * .022, 1)
        y_min, y_top = max(0, low - pad), y_max + pad * 1.6
        first, last = int(weekly["orders"].iloc[0]), int(weekly["orders"].iloc[-1])
        fig.update_traces(
            mode="lines+markers+text", fill="none",
            text=[format_int(first)] + [""] * (len(weekly) - 2) + [format_int(last)],
            textfont=dict(size=12, color=palette.text),
        )
    tick_vals = all_weeks["week_start"].tolist()
    tick_text = [f"W{int(w)}" for w in all_weeks["week"]]
    x_min = all_weeks["week_start"].min() - pd.Timedelta(days=4)
    x_max = all_weeks["week_start"].max() + pd.Timedelta(days=4)

    fig.update_layout(
        **_base_layout(
            palette,
            height=248,
            margin=dict(l=52, r=15, t=34 if band == "All" else 12, b=32),
            showlegend=(band == "All"),
        ),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0,
            font=dict(size=11, color=palette.muted),
        ),
        xaxis=dict(
            range=[x_min, x_max],
            tickvals=tick_vals,
            ticktext=tick_text,
            tickfont=dict(size=11.5, color=palette.muted),
            gridcolor=palette.grid,
            showgrid=False,
            linecolor=palette.border,
            automargin=True,
        ),
        yaxis=dict(
            title=dict(text="", font=dict(size=11, color=palette.muted), standoff=12),
            range=[y_min, y_top],
            gridcolor=palette.grid,
            zeroline=True,
            zerolinecolor=palette.border,
            tickfont=dict(size=11, color=palette.muted),
            tickformat=",",
            automargin=True,
        ),
    )
    return fig


def make_daily_contribution_chart(
    daily_slice: pd.DataFrame,
    metric: str = "cm_per_order",
    weighted_cm_per_order: float | None = None,
    *, palette: Palette = LIGHT,
) -> go.Figure:
    """Daily contribution trend (CM/order or total contribution) across order dates."""
    daily_agg = aggregate_daily(daily_slice, ["order_date"]).sort_values("order_date")
    if daily_agg.empty:
        return _empty_figure(palette, "No daily records match the current filters.")

    is_unit = metric == "cm_per_order"
    y_col = "cm_per_order" if is_unit else "contribution"
    y_vals = pd.to_numeric(daily_agg[y_col], errors="coerce")

    if y_vals.dropna().empty:
        return _empty_figure(palette, "Contribution ratio is undefined for the selected rows.")

    marker_colors = [
        palette.muted if pd.isna(v) else (palette.positive if v >= 0 else palette.negative) for v in y_vals
    ]
    hover_text = [
        (
            f"<b>{r.order_date.strftime('%a, %d %b %Y')}</b><br>"
            f"Contribution / order: <b>{format_inr(r.cm_per_order)}</b><br>"
            f"Total contribution: {format_inr(r.contribution)}<br>"
            f"Orders: {format_int(r.orders)}<br>"
            f"Gross GMV: {format_inr(r.gmv)}<br>"
            f"On-time: {format_pct(r.on_time_rate)}"
            + (f"<br>Unallocated store cost: {format_inr(r.idle_cost)}" if r.idle_cost != 0 else "")
        )
        for r in daily_agg.itertuples(index=False)
    ]

    fig = go.Figure()

    if is_unit:
        fig.add_trace(
            go.Scatter(
                x=daily_agg["order_date"],
                y=y_vals,
                mode="lines+markers",
                line=dict(color=palette.neutral, width=1.6),
                marker=dict(
                    size=6.5 if len(daily_agg) > 14 else 9,
                    color=marker_colors,
                    line=dict(color=palette.surface, width=1.0),
                ),
                connectgaps=False,
                hovertext=hover_text,
                hovertemplate="%{hovertext}<extra></extra>",
                name="Daily CM / order",
            )
        )
        if weighted_cm_per_order is not None and len(daily_agg) > 1:
            fig.add_hline(
                y=weighted_cm_per_order,
                line_dash="dot",
                line_width=1.4,
                line_color=palette.accent,
            )
            fig.add_annotation(
                text=f"\u22ef Weighted avg: {format_inr(weighted_cm_per_order)}",
                xref="paper",
                yref="paper",
                x=1.0,
                y=1.02,
                xanchor="right",
                yanchor="bottom",
                showarrow=False,
                font=dict(size=10.5, color=palette.accent, family=FONT_FAMILY),
                bgcolor=palette.note,
                bordercolor=palette.border,
                borderwidth=1,
                borderpad=4,
            )
        y_title = "Contribution per order (INR)"
    else:
        bar_colors = [palette.positive if (not pd.isna(v) and v >= 0) else palette.negative for v in y_vals]
        fig.add_trace(
            go.Bar(
                x=daily_agg["order_date"],
                y=y_vals.fillna(0),
                marker=dict(color=bar_colors, line=dict(width=0)),
                hovertext=hover_text,
                hovertemplate="%{hovertext}<extra></extra>",
                name="Daily contribution",
            )
        )
        y_title = "Daily total contribution (INR)"

    fig.add_hline(y=0, line_width=1.2, line_color=palette.text, opacity=0.75)

    valid_vals = y_vals.dropna()
    v_min = float(valid_vals.min())
    v_max = float(valid_vals.max())
    span = max(v_max - v_min, abs(v_min), abs(v_max), 10.0)
    y_min = min(0.0, v_min) - 0.14 * span
    y_max = max(0.0, v_max) + 0.18 * span

    fig.update_layout(
        **_base_layout(palette, height=284, margin=dict(l=84, r=28, t=36, b=48)),
        xaxis=dict(
            tickformat="%d %b",
            nticks=7,
            tickfont=dict(size=11, color=palette.muted),
            gridcolor=palette.grid,
            showgrid=False,
            linecolor=palette.border,
            automargin=True,
        ),
        yaxis=dict(
            title=dict(text=y_title, font=dict(size=11, color=palette.muted), standoff=12),
            range=[y_min, y_max],
            gridcolor=palette.grid,
            zeroline=False,
            tickfont=dict(size=11, color=palette.muted),
            tickprefix="\u20b9" if is_unit else "",
            automargin=True,
        ),
    )
    if not is_unit:
        step_candidates = [500, 1_000, 2_500, 5_000, 10_000, 25_000, 50_000, 100_000, 250_000]
        raw_step = (y_max - y_min) / 5.0
        step = next((s for s in step_candidates if s >= raw_step), 500_000)
        start = int(y_min // step) * step
        vals = []
        curr = start
        while curr <= y_max + step * 0.01:
            if curr >= y_min - step * 0.01:
                vals.append(curr)
            curr += step
        fig.update_yaxes(tickvals=vals, ticktext=[format_inr_compact(v) for v in vals])

    return fig


def make_weekly_experiment_chart(weekly_effects: pd.DataFrame, *, palette: Palette = LIGHT) -> go.Figure:
    """Weekly ITT night orders/user lift (%) with 95% confidence intervals."""
    df = weekly_effects[
        (weekly_effects["window"] == "week") & (weekly_effects["metric"] == "night_orders")
    ].copy()
    if df.empty:
        return _empty_figure(palette, "Weekly experiment data is unavailable.")
    df["launch_week"] = df["launch_week"].astype(int)
    df = df.sort_values("launch_week")

    err_plus = df["lift_high_pct"] - df["lift_pct"]
    err_minus = df["lift_pct"] - df["lift_low_pct"]
    colors = [palette.accent if p < 0.05 else palette.neutral for p in df["p"]]

    hover = [
        (
            f"<b>Week {int(r.launch_week)}</b><br>"
            f"Lift: <b>{r.lift_pct:+.2f}%</b><br>"
            f"95% CI: {r.lift_low_pct:+.2f}% to {r.lift_high_pct:+.2f}%<br>"
            f"Control: {r.control:.4f} orders/user<br>"
            f"Free delivery: {r.treatment:.4f} orders/user<br>"
            f"\u0394: {r.difference:+.4f} orders/user<br>"
            f"Exploratory p: {_fmt_p_hover(r.p)}"
        )
        for r in df.itertuples(index=False)
    ]

    fig = go.Figure(
        go.Bar(
            x=[f"W{int(w)}" for w in df["launch_week"]],
            y=df["lift_pct"],
            marker=dict(color=colors, line=dict(width=0)),
            error_y=dict(
                type="data",
                symmetric=False,
                array=err_plus,
                arrayminus=err_minus,
                color=palette.text,
                thickness=1.25,
                width=4,
            ),
            hovertext=hover,
            hovertemplate="%{hovertext}<extra></extra>",
            width=0.56,
        )
    )

    y_high = float(df["lift_high_pct"].max())
    y_low = float(min(0.0, df["lift_low_pct"].min()))
    span = max(y_high - y_low, 10.0)

    fig.add_hline(y=0, line_width=1.2, line_color=palette.text, opacity=0.75)
    fig.update_layout(
        **_base_layout(palette, height=282, margin=dict(l=76, r=24, t=28, b=48)),
        xaxis=dict(
            tickfont=dict(size=12, color=palette.text),
            linecolor=palette.border,
            automargin=True,
        ),
        yaxis=dict(
            title=dict(
                text="Night orders / user lift (%)",
                font=dict(size=11, color=palette.muted),
                standoff=12,
            ),
            range=[y_low - 0.14 * span, y_high + 0.18 * span],
            ticksuffix="%",
            gridcolor=palette.grid,
            zeroline=False,
            tickfont=dict(size=11, color=palette.muted),
            automargin=True,
        ),
    )
    return fig


def make_arm_orders_by_week_chart(weekly_effects: pd.DataFrame, *, palette: Palette = LIGHT) -> go.Figure:
    """Weekly night orders/user in Control vs Free delivery."""
    df = weekly_effects[
        (weekly_effects["window"] == "week") & (weekly_effects["metric"] == "night_orders")
    ].copy()
    if df.empty:
        return _empty_figure(palette, "Weekly experiment data is unavailable.")
    df["launch_week"] = df["launch_week"].astype(int)
    df = df.sort_values("launch_week")
    x_labels = [f"W{int(w)}" for w in df["launch_week"]]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=x_labels,
            y=df["treatment"],
            mode="lines+markers",
            name="Free delivery",
            line=dict(color=palette.accent, width=2.4),
            marker=dict(size=7, color=palette.accent, line=dict(color=palette.surface, width=1.4)),
            hovertemplate="<b>Free delivery · %{x}</b><br>%{y:.4f} orders/user<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=x_labels,
            y=df["control"],
            mode="lines+markers",
            name="Control",
            line=dict(color=palette.neutral, width=2.2, dash="dash"),
            marker=dict(size=7, color=palette.neutral, line=dict(color=palette.surface, width=1.4)),
            hovertemplate="<b>Control · %{x}</b><br>%{y:.4f} orders/user<extra></extra>",
        )
    )
    y_max = float(max(df["treatment"].max(), df["control"].max()))
    y_top = max(0.12, y_max * 1.18)
    y_axis_cfg = dict(
        title=dict(
            text="Night orders / assigned user",
            font=dict(size=11, color=palette.muted),
            standoff=12,
        ),
        rangemode="tozero",
        range=[0, y_top],
        gridcolor=palette.grid,
        tickfont=dict(size=11, color=palette.muted),
        tickformat=".2f",
        automargin=True,
    )
    if y_top <= 0.16:
        y_axis_cfg["dtick"] = 0.02

    fig.update_layout(
        **_base_layout(palette, height=282, margin=dict(l=80, r=24, t=36, b=48), showlegend=True),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="left",
            x=0,
            font=dict(size=11, color=palette.muted),
        ),
        xaxis=dict(
            tickfont=dict(size=12, color=palette.text),
            linecolor=palette.border,
            automargin=True,
        ),
        yaxis=y_axis_cfg,
    )
    return fig
