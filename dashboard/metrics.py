"""Data loading, filtering, aggregation, reconciliation, and formatting helpers.

All functions are pure and independent of Streamlit so they can be tested directly.
"""

from __future__ import annotations

import math
from io import BytesIO
from itertools import product
from pathlib import Path
from statistics import NormalDist
from typing import Any

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parents[1]
AGGREGATES_DIR = REPO_ROOT / "reports" / "aggregates"

KPI_CSV = AGGREGATES_DIR / "dashboard_kpis.csv"
DAILY_CSV = AGGREGATES_DIR / "dashboard_daily.csv"
EXPERIMENT_RESULTS_CSV = AGGREGATES_DIR / "experiment_results.csv"
WEEKLY_EFFECTS_CSV = AGGREGATES_DIR / "weekly_effects.csv"
DAYTIME_COMPARISONS_CSV = AGGREGATES_DIR / "daytime_comparisons.csv"

KPI_REQUIRED_COLUMNS = (
    "city",
    "band",
    "week",
    "arm",
    "orders",
    "gmv",
    "margin",
    "on_time",
    "buyers",
    "repeat_buyers",
)
DAILY_REQUIRED_COLUMNS = (
    "city",
    "band",
    "week",
    "arm",
    "week_start",
    "order_date",
    "orders",
    "gmv",
    "margin",
    "on_time",
    "idle_cost",
)

CITY_OPTIONS = ("All", "Bengaluru", "Mumbai", "Hyderabad", "Gurugram")
BAND_OPTIONS = ("All", "Night", "Day")
WEEK_OPTIONS = tuple(range(9))
ARM_OPTIONS = ("All", "control", "free_delivery")
ASSIGNED_USERS = {"control": 20_902, "free_delivery": 21_098}
TOTAL_USERS = sum(ASSIGNED_USERS.values())
EXPERIMENT_UNITS = {
    "Night orders / user": "orders",
    "Night variable contribution / user": "INR",
    "Night conversion": "%",
    "Night orders / night buyer": "orders",
    "Night AOV": "INR",
    "Night GMV / user": "INR",
    "Night delivery fees / user": "INR",
    "Night refund rate": "%",
    "Night variable contribution / order": "INR",
    "Night allocated contribution / order": "INR",
    "Night allocated contribution / user": "INR",
    "Combined variable contribution / user": "INR",
    "Combined allocated contribution / user": "INR",
    "Day conversion": "%",
    "Day orders / user": "orders",
    "Day GMV / user": "INR",
    "Day variable contribution / user": "INR",
}

DEFAULT_FILTERS = {
    "city": "All",
    "band": "Night",
    "week": 0,
    "arm": "All",
}

BAND_LABELS = {
    "All": "All bands",
    "Night": "Night (00:00–04:00 IST)",
    "Day": "Day (04:00–00:00 IST)",
}
KPI_KEYS = ["city", "band", "week", "arm"]
EXPECTED_KEYS = set(product(CITY_OPTIONS, BAND_OPTIONS, WEEK_OPTIONS, ARM_OPTIONS))
LAUNCH = pd.Timestamp("2026-09-28")
ARM_LABELS = {
    "All": "All groups",
    "control": "Control",
    "free_delivery": "Free delivery",
}
CITY_LABELS = {
    "All": "All cities",
    "Bengaluru": "Bengaluru",
    "Mumbai": "Mumbai",
    "Hyderabad": "Hyderabad",
    "Gurugram": "Gurugram",
}

MINUS_SIGN = "\u2212"


def safe_div(numerator: float | int | None, denominator: float | int | None) -> float | None:
    """Return numerator / denominator, or None when denominator is zero or invalid."""
    if numerator is None or denominator is None:
        return None
    if pd.isna(numerator) or pd.isna(denominator):
        return None
    den = float(denominator)
    if den == 0.0 or not math.isfinite(den):
        return None
    num = float(numerator)
    if not math.isfinite(num):
        return None
    return num / den


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _numbers(df: pd.DataFrame, columns, *, counts=False) -> None:
    for name in columns:
        col = df[name]
        _check(pd.api.types.is_numeric_dtype(col) and not pd.api.types.is_bool_dtype(col)
               and col.notna().all() and col.map(math.isfinite).all(), f"Invalid numeric column: {name}")
        if counts:
            _check((col.between(0, 2**53 - 1) & col.mod(1).eq(0)).all(), f"Invalid count: {name}")


def _read_csv(source: Path | BytesIO) -> pd.DataFrame:
    df = pd.read_csv(source, engine="python")
    # An extra field on the first record can make Pandas infer an index.
    _check(isinstance(df.index, pd.RangeIndex), "Unexpected CSV index")
    return df


def validate_dashboard_frame(df: pd.DataFrame, *, daily: bool) -> None:
    """Validate the export contract before casting counts or showing totals."""
    expected = DAILY_REQUIRED_COLUMNS if daily else KPI_REQUIRED_COLUMNS
    _check(not df.empty and set(df) == set(expected) and df.columns.is_unique
           and not df.isna().any().any(),
           "Incomplete or unexpected aggregate schema")
    counts = ["week", "orders", "on_time"] + ([] if daily else ["buyers", "repeat_buyers"])
    _numbers(df, counts, counts=True)
    _numbers(df, ["gmv", "margin"] + (["idle_cost"] if daily else []))
    _check((df.on_time <= df.orders).all() and (df.gmv >= 0).all(), "Invalid delivery totals")

    if not daily:
        keys = set(df[KPI_KEYS].itertuples(index=False, name=None))
        _check(len(df) == len(keys), "Duplicate KPI keys")
        _check(keys == EXPECTED_KEYS, "Missing or unexpected KPI combinations")
        # Each repeat buyer accounts for at least one order beyond their first.
        population = df.arm.map({"All": TOTAL_USERS, **ASSIGNED_USERS})
        _check((df.buyers.between(1, population) & (df.repeat_buyers <= df.buyers)
                & (df.buyers + df.repeat_buyers <= df.orders)
                & (df.repeat_buyers.eq(0) == df.orders.eq(df.buyers))).all(), "Invalid buyer counts")
        # Each buyer belongs to only one arm. Weeks and bands do overlap.
        indexed = df.set_index(KPI_KEYS)[["buyers", "repeat_buyers"]]
        control, free, total = (indexed.xs(arm, level="arm").sort_index()
                                for arm in ("control", "free_delivery", "All"))
        _check((control + free).eq(total).all().all(), "Inconsistent buyer counts across assignments")
        return

    _check(df.city.isin(CITY_OPTIONS[1:]).all() and df.band.isin(BAND_OPTIONS[1:]).all()
           and df.arm.isin([*ARM_OPTIONS[1:], "Unassigned"]).all() and df.week.isin(WEEK_OPTIONS[1:]).all(),
           "Unexpected daily key")
    _check(not df.duplicated(["city", "band", "arm", "order_date"]).any(), "Duplicate daily keys")
    _check(all(pd.api.types.is_datetime64_any_dtype(df[c]) for c in ("week_start", "order_date")),
           "Invalid daily dates")
    start = LAUNCH + pd.to_timedelta((df.week - 1) * 7, unit="D")
    _check(df.week_start.eq(start).all() and df.order_date.eq(df.order_date.dt.normalize()).all()
           and (df.order_date - start).dt.days.between(0, 6).all(), "Inconsistent daily dates")
    idle = df.arm.eq("Unassigned")
    # This release covers every city, band and assigned arm on each launch date.
    expected_sales = math.prod(len(opts) - 1 for opts in (CITY_OPTIONS, BAND_OPTIONS, ARM_OPTIONS, WEEK_OPTIONS)) * 7
    _check((~idle).sum() == expected_sales, "Incomplete daily coverage")
    _check((df.loc[idle, "band"].eq("Night") & df.loc[idle, "idle_cost"].gt(0)).all()
           and df.loc[idle, ["orders", "gmv", "margin", "on_time"]].eq(0).all().all()
           and df.loc[~idle, "idle_cost"].eq(0).all() and df.loc[~idle, "orders"].ge(2).all(),
           "Invalid sales or idle costs")


def load_kpis(path: Path | BytesIO = KPI_CSV) -> pd.DataFrame:
    df = _read_csv(path)
    validate_dashboard_frame(df, daily=False)
    return df.astype({c: int for c in ("week", "orders", "on_time", "buyers", "repeat_buyers")})


def load_daily(path: Path | BytesIO = DAILY_CSV) -> pd.DataFrame:
    df = _read_csv(path)
    for field in ("order_date", "week_start"):
        _check(field in df, "Missing daily dates")
        df[field] = pd.to_datetime(df[field], format="%Y-%m-%d", errors="raise")
    validate_dashboard_frame(df, daily=True)
    return df.astype({c: int for c in ("week", "orders", "on_time")})


_Z95 = NormalDist().inv_cdf(0.975)
_P_FLOOR = 1e-300  # The exporter rounds probabilities to 12 significant digits after adjustment.


def _close(x: float, y: float) -> bool:
    return math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-10)


def _check_probability(value: float, expected: float) -> None:
    # Relative tolerance keeps even tiny tail probabilities meaningful.
    _check(0 <= value <= 1 and math.isclose(value, max(expected, _P_FLOOR), rel_tol=1e-8),
           "Inconsistent probability")


def _validate_contrast(row, observational: bool) -> float | None:
    """Check the published normal interval and recover p before export rounding."""
    c, t = (row.nonbuyer_mean, row.buyer_mean) if observational else (row.control, row.treatment)
    diff = t - c
    _check(_close(row.difference, diff), "Inconsistent difference")
    missing = pd.isna(row.p)
    _check(pd.isna(row.low) == pd.isna(row.high) == missing, "Incomplete inference")
    raw_p = None
    if not missing:
        _check(row.low <= row.difference <= row.high and row.low < row.high
               and _close(row.high - diff, diff - row.low), "Invalid difference interval")
        se = (row.high - row.low) / (2 * _Z95)
        _check(math.isfinite(se) and se > 0, "Invalid interval width")
        raw_p = math.erfc(abs(diff) / (math.sqrt(2) * se))
        _check_probability(row.p, raw_p)
    if observational:
        return raw_p

    if row.unit == "%":
        _check(0 <= c <= 100 and 0 <= t <= 100, "Invalid percentage")
    elif "contribution" not in row.metric:
        _check(min(c, t) >= 0, "Invalid order or revenue estimate")

    # A zero treatment permits a -100% point estimate, but no log-ratio interval.
    defined = c > 0 and t >= 0
    _check(pd.notna(row.lift_pct) == defined, "Invalid lift availability")
    if defined:
        _check(_close(row.lift_pct, 100 * diff / c), "Inconsistent lift")
    lo, hi = row.lift_low_pct, row.lift_high_pct
    interval_defined = c > 0 and t > 0 and not missing
    _check(pd.notna(lo) == pd.notna(hi) == interval_defined, "Invalid lift interval availability")
    if interval_defined:
        _check(-100 < lo <= row.lift_pct <= hi and lo < hi, "Invalid lift interval")
        center = math.log(t) - math.log(c)
        left, right = math.log1p(lo / 100), math.log1p(hi / 100)
        _check(_close(center - left, right - center), "Inconsistent log-ratio interval")
        # The two intervals use the same arm variances, scaled by their respective means.
        width = (right - left) / 2
        half_gap = (row.high - row.low) / 2
        _check(half_gap / max(c, t) - 1e-9 <= width <= half_gap / min(c, t) + 1e-9,
               "Incompatible interval widths")
    return raw_p


def _validate_holm(df: pd.DataFrame, raw_p: list[float | None]) -> None:
    for _, family in df.assign(raw_p=raw_p).groupby("family"):
        running = 0.0
        for i, row in enumerate(family.sort_values("raw_p").itertuples()):
            if pd.isna(row.raw_p):
                _check(pd.isna(row.holm_p), "Unexpected adjusted probability")
                continue
            running = max(running, min(1.0, (len(family) - i) * row.raw_p))
            _check_probability(row.holm_p, running)


def _validate_windows(df: pd.DataFrame) -> None:
    weekly = df.window.eq("week")
    _check(df.launch_week.notna().eq(weekly).all(), "Invalid launch week")
    units = {"night_orders": "orders", "night_buyer": "%"}
    expected = set(product(WEEK_OPTIONS[1:], units)) | set(product(("early", "late"), units))
    keys = set(zip(df.launch_week.astype(object).where(weekly, df.window), df.metric))
    _check(keys == expected and len(df) == len(keys) and df.unit.eq(df.metric.map(units)).all(),
           "Incomplete or unexpected study windows")
    for window, weeks in (("early", range(1, 5)), ("late", range(5, 9))):
        for metric in units:
            values = df[df.metric == metric]
            for arm in ("control", "treatment"):
                weekly_values = values.loc[values.launch_week.isin(weeks), arm]
                period = values.loc[values.window == window, arm].item()
                if metric == "night_orders":
                    _check(_close(period, weekly_values.sum()), "Inconsistent four-week orders")
                else:
                    # Cumulative buyers can repeat across weeks.
                    _check(weekly_values.max() - 1e-9 <= period <= weekly_values.sum() + 1e-9,
                           "Inconsistent four-week conversion")


def study_windows_match(outcomes: pd.DataFrame, windows: pd.DataFrame) -> bool:
    """Orders add across periods. Buyer rates count the union of both periods."""
    totals = outcomes.set_index("metric")
    periods = windows[windows.window != "week"]
    for arm in ("control", "treatment"):
        orders = periods.loc[periods.metric == "night_orders", arm]
        buyers = periods.loc[periods.metric == "night_buyer", arm]
        conversion = totals.at["Night conversion", arm]
        if not (_close(orders.sum(), totals.at["Night orders / user", arm])
                and buyers.max() - 1e-9 <= conversion <= buyers.sum() + 1e-9):
            return False
    return True


def load_experiment_csv(name: str, content: bytes) -> pd.DataFrame:
    """Validate the three public study exports before allowing any narrative or plots."""
    observational = name == DAYTIME_COMPARISONS_CSV.name
    outcomes = name == EXPERIMENT_RESULTS_CSV.name
    if observational:
        keys = {"cohort", "metric", "period"}
        required = {"buyer_mean", "nonbuyer_mean", "buyers", "nonbuyers"}
    elif outcomes or name == WEEKLY_EFFECTS_CSV.name:
        keys = {"family", "metric", "unit"} if outcomes else {"window", "metric", "unit"}
        required = {"control", "treatment"}
    else:
        raise ValueError("Unknown study export")

    optional = {"low", "high", "p"}
    if not observational:
        optional.update(("lift_pct", "lift_low_pct", "lift_high_pct", "holm_p" if outcomes else "launch_week"))
    # Only empty fields denote undefined statistics. Reject literal NaN, infinity and partial rows.
    df = pd.read_csv(BytesIO(content), engine="python", dtype=str, keep_default_na=False)
    _check(isinstance(df.index, pd.RangeIndex) and set(df) == keys | required | optional | {"difference"}
           and not df.isna().any().any(), "Invalid study schema")
    for col in set(df) - keys:
        blank = df[col].eq("")
        values = pd.to_numeric(df[col].mask(blank), errors="raise").astype(float)
        _check((values.map(math.isfinite) | (blank & (col in optional))).all(), "Invalid study number")
        df[col] = values

    if observational:
        expected = set(product(("All eight weeks", "Early adoption"), ("orders", "gmv"),
                               ("Before", "After", "Change")))
        _check(len(df) == len(expected) and set(zip(df.cohort, df.metric, df.period)) == expected,
               "Invalid daytime keys")
        _numbers(df, ["buyers", "nonbuyers"], counts=True)
        _check((df.buyers + df.nonbuyers).eq(TOTAL_USERS).all() and df.buyers.between(1, TOTAL_USERS - 1).all()
               and df.groupby("cohort").buyers.nunique().eq(1).all(), "Invalid cohort sizes")
        for _, group in df.groupby(["cohort", "metric"]):
            for col in ("buyer_mean", "nonbuyer_mean"):
                means = group.set_index("period")[col]
                _check(min(means.Before, means.After) >= 0 and _close(means.After - means.Before, means.Change),
                       "Inconsistent before and after means")
    elif outcomes:
        primary = {"Night orders / user", "Night variable contribution / user"}
        _check(df.metric.is_unique and set(df.metric) == set(EXPERIMENT_UNITS)
               and df.family.isin(("primary", "secondary")).all()
               and df.family.eq("primary").eq(df.metric.isin(primary)).all()
               and df.unit.eq(df.metric.map(EXPERIMENT_UNITS)).all(), "Invalid experiment outcomes")
    else:
        _validate_windows(df)

    raw_p = [_validate_contrast(row, observational) for row in df.itertuples()]
    if outcomes:
        _validate_holm(df, raw_p)
    return df


def build_week_labels(daily_df: pd.DataFrame) -> dict[int, str]:
    """Build friendly labels for week 0 (All) and weeks 1-8 from actual week_start dates."""
    labels = {0: "All weeks (W1–W8)"}
    if daily_df.empty:
        for w in range(1, 9):
            labels[w] = f"Week {w}"
        return labels
    starts = daily_df.groupby("week")["week_start"].min().sort_index()
    for w in range(1, 9):
        if w in starts.index:
            start_dt = starts.loc[w]
            end_dt = start_dt + pd.Timedelta(days=6)
            labels[w] = f"Week {w} ({start_dt.strftime('%d %b')}–{end_dt.strftime('%d %b')})"
        else:
            labels[w] = f"Week {w}"
    return labels


def select_kpi_row(
    kpis_df: pd.DataFrame,
    city: str,
    band: str,
    week: int,
    arm: str,
) -> dict[str, Any]:
    """Select EXACTLY ONE row from dashboard_kpis matching all four filters."""
    mask = (
        (kpis_df["city"] == city)
        & (kpis_df["band"] == band)
        & (kpis_df["week"] == int(week))
        & (kpis_df["arm"] == arm)
    )
    matched = kpis_df.loc[mask]
    if len(matched) != 1:
        raise ValueError(
            f"Expected exactly 1 KPI row for ({city}, {band}, {week}, {arm}), "
            f"found {len(matched)}."
        )
    row = matched.iloc[0]
    orders = int(row["orders"])
    gmv = float(row["gmv"])
    margin = float(row["margin"])
    on_time = int(row["on_time"])
    buyers = int(row["buyers"])
    repeat_buyers = int(row["repeat_buyers"])
    return {
        "city": str(row["city"]),
        "band": str(row["band"]),
        "week": int(row["week"]),
        "arm": str(row["arm"]),
        "orders": orders,
        "gmv": gmv,
        "margin": margin,
        "on_time": on_time,
        "buyers": buyers,
        "repeat_buyers": repeat_buyers,
        "aov": safe_div(gmv, orders),
        "cm_per_order": safe_div(margin, orders),
        "repeat_rate": safe_div(repeat_buyers, buyers),
        "on_time_rate": safe_div(on_time, orders),
        "cm_pct_gmv": safe_div(margin, gmv),
    }


def filter_daily(
    daily_df: pd.DataFrame,
    city: str,
    band: str,
    week: int,
    arm: str,
) -> pd.DataFrame:
    """Filter dashboard_daily where 'All' and week 0 impose no restriction."""
    mask = pd.Series(True, index=daily_df.index)
    if city != "All":
        mask &= daily_df["city"] == city
    if band != "All":
        mask &= daily_df["band"] == band
    if int(week) != 0:
        mask &= daily_df["week"] == int(week)
    if arm != "All":
        mask &= daily_df["arm"] == arm
    return daily_df.loc[mask].copy()


def aggregate_daily(df: pd.DataFrame, group_cols: list[str] | tuple[str, ...]) -> pd.DataFrame:
    """Group daily rows with additive totals and weighted ratios only.

    Contribution is always SUM(margin) - SUM(idle_cost). Ratios are computed
    from summed numerators and denominators and return None/NaN for zero orders.
    """
    cols = list(group_cols)
    out_cols = cols + [
        "orders",
        "gmv",
        "margin",
        "idle_cost",
        "on_time",
        "contribution",
        "aov",
        "cm_per_order",
        "on_time_rate",
    ]
    if df.empty:
        return pd.DataFrame(columns=out_cols)

    agg = (
        df.groupby(cols, as_index=False, dropna=False)[
            ["orders", "gmv", "margin", "on_time", "idle_cost"]
        ]
        .sum()
    )
    agg["contribution"] = agg["margin"] - agg["idle_cost"]
    agg["aov"] = [safe_div(g, o) for g, o in zip(agg["gmv"], agg["orders"])]
    agg["cm_per_order"] = [safe_div(c, o) for c, o in zip(agg["contribution"], agg["orders"])]
    agg["on_time_rate"] = [safe_div(t, o) for t, o in zip(agg["on_time"], agg["orders"])]
    return agg[out_cols]


def summarize_daily(df: pd.DataFrame) -> dict[str, Any]:
    """Return weighted network totals for a filtered daily slice."""
    orders = int(df["orders"].sum()) if not df.empty else 0
    gmv = float(df["gmv"].sum()) if not df.empty else 0.0
    margin = float(df["margin"].sum()) if not df.empty else 0.0
    idle_cost = float(df["idle_cost"].sum()) if not df.empty else 0.0
    on_time = int(df["on_time"].sum()) if not df.empty else 0
    contribution = margin - idle_cost
    return {
        "rows": int(len(df)),
        "orders": orders,
        "gmv": gmv,
        "margin": margin,
        "idle_cost": idle_cost,
        "contribution": contribution,
        "on_time": on_time,
        "aov": safe_div(gmv, orders),
        "cm_per_order": safe_div(contribution, orders),
        "on_time_rate": safe_div(on_time, orders),
    }


def reconcile_kpi_and_daily(kpi_row: dict[str, Any], daily_slice: pd.DataFrame) -> dict[str, Any]:
    """Compare a selected KPI row against its matching filtered daily totals."""
    daily_totals = summarize_daily(daily_slice)
    orders_diff = daily_totals["orders"] - int(kpi_row["orders"])
    on_time_diff = daily_totals["on_time"] - int(kpi_row["on_time"])
    gmv_diff = daily_totals["gmv"] - float(kpi_row["gmv"])
    margin_diff = daily_totals["contribution"] - float(kpi_row["margin"])
    ok = (
        orders_diff == 0
        and on_time_diff == 0
        and abs(gmv_diff) < 1e-6
        and abs(margin_diff) < 1e-6
    )
    return {
        "ok": ok,
        "orders_diff": orders_diff,
        "on_time_diff": on_time_diff,
        "gmv_diff": gmv_diff,
        "margin_diff": margin_diff,
        "daily_rows": daily_totals["rows"],
        "daily_orders": daily_totals["orders"],
        "daily_gmv": daily_totals["gmv"],
        "daily_contribution": daily_totals["contribution"],
        "idle_cost": daily_totals["idle_cost"],
    }


def reconcile_all_selections(kpis_df: pd.DataFrame, daily_df: pd.DataFrame) -> dict[str, Any]:
    """Reject incomplete keys and compare additive totals for all selections."""
    validate_dashboard_frame(kpis_df, daily=False)
    validate_dashboard_frame(daily_df, daily=True)
    mismatches = 0
    for row in kpis_df.itertuples(index=False):
        selected = filter_daily(daily_df, row.city, row.band, row.week, row.arm)
        if not reconcile_kpi_and_daily(row._asdict(), selected)["ok"]:
            mismatches += 1
    return {"checked": len(kpis_df), "mismatches": mismatches, "ok": mismatches == 0}


def format_int(value: int | float | None) -> str:
    """Format an integer with thousand separators, or N/A if missing."""
    if value is None or pd.isna(value) or not math.isfinite(float(value)):
        return "N/A"
    return f"{int(round(float(value))):,}"


def format_inr(value: float | int | None, decimals: int = 2, signed: bool = False) -> str:
    """Format INR using standard comma separators and a true Unicode minus sign."""
    if value is None or pd.isna(value) or not math.isfinite(float(value)):
        return "N/A"
    rounded = round(float(value), decimals)
    if rounded == 0.0:
        rounded = 0.0
    abs_text = f"{abs(rounded):,.{decimals}f}"
    if rounded < 0:
        return f"{MINUS_SIGN}\u20b9{abs_text}"
    if signed and rounded > 0:
        return f"+\u20b9{abs_text}"
    return f"\u20b9{abs_text}"


def format_inr_compact(value: float | int | None) -> str:
    """Format INR concisely for chart labels and axis ticks."""
    if value is None or pd.isna(value) or not math.isfinite(float(value)):
        return "N/A"
    num = float(value)
    sign = MINUS_SIGN if num < 0 else ""
    mag = abs(num)
    if mag >= 1_000_000:
        return f"{sign}\u20b9{mag / 1_000_000:.2f}M"
    if mag >= 10_000:
        return f"{sign}\u20b9{mag / 1_000:.1f}K"
    return f"{sign}\u20b9{mag:,.0f}"


def format_pct(fraction: float | None, decimals: int = 2, signed: bool = False) -> str:
    """Format a 0..1 fraction as a percentage string, or N/A if missing."""
    if fraction is None or pd.isna(fraction) or not math.isfinite(float(fraction)):
        return "N/A"
    pct = round(float(fraction) * 100.0, decimals)
    if pct == 0.0:
        pct = 0.0
    if pct < 0:
        return f"{MINUS_SIGN}{abs(pct):.{decimals}f}%"
    if signed and pct > 0:
        return f"+{pct:.{decimals}f}%"
    return f"{pct:.{decimals}f}%"


def format_pct_points(pct_value: float | None, decimals: int = 2, signed: bool = False) -> str:
    """Format a value already expressed in percentage units (e.g. 14.85 -> 14.85%)."""
    if pct_value is None or pd.isna(pct_value) or not math.isfinite(float(pct_value)):
        return "N/A"
    pct = round(float(pct_value), decimals)
    if pct == 0.0:
        pct = 0.0
    if pct < 0:
        return f"{MINUS_SIGN}{abs(pct):.{decimals}f}%"
    if signed and pct > 0:
        return f"+{pct:.{decimals}f}%"
    return f"{pct:.{decimals}f}%"


def format_drilldown_display(df: pd.DataFrame, total_orders: int) -> pd.DataFrame:
    """Keep sortable values intact. Streamlit formats only the visible cells."""
    if df.empty:
        return pd.DataFrame()
    columns = {
        "city": "City", "week": "Week", "week_start": "Week Start", "order_date": "Order Date",
        "orders": "Orders", "gmv": "Gross GMV", "aov": "AOV", "contribution": "Contribution",
        "cm_per_order": "CM / Order", "on_time_rate": "On-Time",
    }
    out = df[[c for c in columns if c in df]].rename(columns=columns).reset_index(drop=True)
    out.insert(out.columns.get_loc("Orders") + 1, "Share", out["Orders"] / total_orders if total_orders else float("nan"))
    return out
