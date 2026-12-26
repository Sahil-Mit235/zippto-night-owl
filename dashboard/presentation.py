"""Session-local display settings and inline, data-backed KPI graphics."""
from pathlib import Path

import streamlit as st

from dashboard.charts import DARK, LIGHT, Palette
from dashboard.metrics import select_kpi_row

DARK_CSS = """
:root {
  --page:#0e1627; --surface:#172238; --ink:#e9edf9; --muted:#b0bdd6; --edge:#2b3a55;
  --accent:#b3a9ff; --tint:#26294c; --good:#56d9bb; --bad:#ff8c9c;
  --wash:#1b2942; --shadow:none;
}
.z-kpi-card:nth-child(3),.z-kpi-card:nth-child(6) { --spark:#48cfb8; }
.z-kpi-card:nth-child(4) { --spark:#73b6ff; }
.z-kpi-card:nth-child(5) { --spark:#c8a0ff; }
[data-testid=stRadio] label,[data-testid=stToggle] label { color:var(--ink); }
"""

BRAND = """
<div class="z-brand">
<svg viewBox="0 0 48 48" aria-hidden="true">
<rect width="48" height="48" rx="14" fill="#5546d4"/>
<path d="M8 11 19 16Q24 14 29 16L40 11 38 26Q37 35 24 40 11 35 10 26Z" fill="#eeedff"/>
<g fill="#242059"><circle cx="17.5" cy="24" r="6"/><circle cx="30.5" cy="24" r="6"/></g>
<g fill="#fff"><circle cx="19" cy="22.5" r="2.4"/><circle cx="29" cy="22.5" r="2.4"/></g>
<path d="M21 30H27L24 34Z" fill="#dc8126"/></svg>
<div><h1 class="z-title">Zippto Night Owl</h1><div class="z-subtitle">Delivery economics &amp; demand</div></div></div>
"""
PERIOD = """
<div class="z-date"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor"
stroke-width="1.7"><rect x="3" y="5" width="18" height="16" rx="3"/>
<path d="M3 10H21 M8 2V8 M16 2V8"/></svg>28 Sep – 22 Nov 2026 · IST</div>
"""


def masthead() -> Palette:
    """The toggle belongs to the viewer, never a module-wide mutable theme."""
    dark = st.session_state.get("dark_mode", False)
    css = Path(__file__).with_name("style.css").read_text(encoding="utf-8")
    if dark:
        css += DARK_CSS
    # Native data grids use a canvas, so CSS text and background rules do not reach it.
    if (st.context.theme.type == "dark") != dark:
        css += "[data-testid=stDataFrame] { filter:invert(.91) hue-rotate(180deg); }"
    st.html(f"<style>{css}</style>")
    with st.container(horizontal=True, vertical_alignment="center", key="masthead"):
        st.markdown(BRAND.replace("\n", ""), unsafe_allow_html=True, width="stretch")
        st.markdown(PERIOD.replace("\n", ""), unsafe_allow_html=True, width="content")
        st.toggle("Dark mode", key="dark_mode", width="content")
    return DARK if dark else LIGHT


def weekly_series(kpis, city, band, week, arm):
    """Use separate weekly denominators, especially for repeat purchase rates."""
    if week:
        return {}
    rows = [select_kpi_row(kpis, city, band, w, arm) for w in range(1, 9)]
    return {metric: [r[metric] for r in rows] for metric in
            ("orders", "gmv", "aov", "cm_per_order", "repeat_rate", "on_time_rate")}


def sparkline(values) -> str:
    """Each mini-chart uses its own local range. Leave undefined ratios blank."""
    if not values or any(v is None for v in values):
        return ""
    low, high = min(values), max(values)
    ys = [15 if high == low else 26 - 22 * (v - low) / (high - low) for v in values]
    points = " ".join(f"{i * 20 + 3},{y:.2f}" for i, y in enumerate(ys))
    return (
        '<svg class="z-spark" viewBox="0 0 146 30" preserveAspectRatio="none" aria-hidden="true">'
        f'<polygon points="3,30 {points} 143,30" fill="currentColor" opacity=".09"/>'
        f'<polyline points="{points}" stroke="currentColor" fill="none" stroke-width="2" '
        'vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="143" cy="{ys[-1]:.2f}" r="2.8" fill="currentColor"/></svg>'
    )
