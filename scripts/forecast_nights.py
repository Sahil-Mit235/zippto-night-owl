"""Backtest simple weekly demand forecasts using public aggregate exports."""
import csv
from decimal import Decimal
from io import StringIO
from math import ceil
from datetime import date, timedelta
from pathlib import Path
from statistics import mean

DATA = Path(__file__).resolve().parents[1] / "reports" / "aggregates"


# Study design in experiment_analysis.md and unit_economics.md.
# Check these assumptions against the independent experiment export below.
ASSIGNED = {"control": 20902, "free_delivery": 21098}
STORES = 16
NIGHTLY_COST = Decimal("2300")


def read_history(path):
    start = date(2026, 9, 28)
    by_arm = {arm: [0] * 8 for arm in ASSIGNED}
    margin = Decimal(0)
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as file:
        for row in csv.DictReader(file):
            if row["band"] not in ("Day", "Night"):
                raise ValueError("Unknown hour band")
            if row["arm"] == "Unassigned" and int(row["orders"]) != 0:
                raise ValueError("Idle records must have zero orders")
            if row["band"] == "Day":
                continue
            day = date.fromisoformat(row["order_date"])
            week = (day - start).days // 7
            if date.fromisoformat(row["week_start"]) != day - timedelta(days=day.weekday()):
                raise ValueError("Inconsistent week_start")
            arm = row["arm"]
            key = (day, row["city"], arm)
            n = int(row["orders"])
            if not 0 <= week < 8 or week + 1 != int(row["week"]) or key in seen or n < 0:
                raise ValueError("Invalid daily records or duplicate cell")
            if arm == "Unassigned":
                raise ValueError("Study assumes no idle store-nights. Review the cost allocation.")
            if arm not in ASSIGNED:
                raise ValueError("Unknown experiment arm")
            seen.add(key)
            by_arm[arm][week] += n
            margin += Decimal(row["margin"]) - Decimal(row["idle_cost"])
    expected = {(start + timedelta(days=i), city, arm) for i in range(56)
                for city in ("Bengaluru", "Mumbai", "Gurugram", "Hyderabad")
                for arm in ("control", "free_delivery")}
    if seen != expected:
        raise ValueError("Expected all 56 launch dates, four cities and both arms")
    if not margin.is_finite():
        raise ValueError("Invalid contribution")
    return by_arm, margin


def weekly_orders(path):
    by_arm, _ = read_history(path)
    return [sum(pair) for pair in zip(*by_arm.values())]


def check_economics(path, by_arm, margin):
    """Reconcile daily orders and costs against independent per-user outcomes."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        results = list(csv.DictReader(f))

    def outcome(metric):
        rows = [row for row in results if row["metric"] == metric]
        if len(rows) != 1:
            raise ValueError(f"Expected one row for {metric}")
        return rows[0]

    orders = outcome("Night orders / user")
    variable = outcome("Night variable contribution / user")
    observed = Decimal(0)
    for arm, column in (("control", "control"), ("free_delivery", "treatment")):
        count = Decimal(orders[column]) * ASSIGNED[arm]
        if not count.is_finite() or abs(count - sum(by_arm[arm])) > Decimal("0.0001"):
            raise ValueError("Assignment counts or night totals disagree with experiment results")
        observed += Decimal(variable[column]) * ASSIGNED[arm]
    expected = margin + STORES * 56 * NIGHTLY_COST
    if not observed.is_finite() or abs(expected - observed) > Decimal("0.01"):
        raise ValueError("Check fixed costs and experiment contribution before forecasting")
    if expected <= 0:
        raise ValueError("Positive variable contribution required for break-even")
    return expected / sum(map(sum, by_arm.values()))


def forecast(values):
    # A fixed origin gives a flat path for each trailing-average model.
    # Use the same four one-week targets and the same four-week holdout for all.
    if len(values) != 8 or any(n < 0 for n in values):
        raise ValueError("Expected eight complete nonnegative weekly totals")
    scores = []
    for window in (1, 2, 4):
        errors = [abs(values[i] - mean(values[i-window:i])) for i in range(4, 8)]
        holdout = mean(values[4-window:4])
        scores.append((mean(errors), window, mean(abs(y-holdout) for y in values[4:])))
    _, best, _ = min(scores)
    return scores, best, mean(values[-best:])


def build(data=DATA):
    by_arm, margin = read_history(data / "dashboard_daily.csv")
    history = [sum(pair) for pair in zip(*by_arm.values())]
    per_order = check_economics(data / "experiment_results.csv", by_arm, margin)
    nights = STORES * 28
    target = NIGHTLY_COST / per_order
    required = ceil(nights * NIGHTLY_COST / per_order)
    control = by_arm["control"]
    recent = sum(control[-4:])
    no_lift = recent * sum(ASSIGNED.values()) / ASSIGNED["control"]

    def lift(period):
        base = sum(control[period]) / ASSIGNED["control"]
        offer = sum(by_arm["free_delivery"][period]) / ASSIGNED["free_delivery"]
        return 100 * (offer / base - 1) if base else None

    early, late = lift(slice(0, 4)), lift(slice(4, 8))
    if early is None or late is None:
        raise ValueError("Cannot compare lift without control demand in both periods")
    scores, best, level = forecast(history)
    def last_three_mae(window):
        return mean(abs(history[i] - mean(history[i-window:i])) for i in range(5, 8))

    total = 4 * level
    gap = required - total
    comparison = (f"Reaching that volume requires **{gap:,.0f} more orders** "
                  f"({gap / total:.2%} above forecast)." if gap > 0 and total > 0
                  else f"The forecast differs from that threshold by {total-required:+,.0f} orders.")
    start = date(2026, 11, 23)
    rows = []
    for i in range(4):
        day = start + timedelta(weeks=i)
        rows.append((day, day + timedelta(days=6), level, best))

    csv_text = StringIO()
    writer = csv.writer(csv_text, lineterminator="\n")
    writer.writerow(["week_start", "week_end", "expected_orders", "trailing_weeks"])
    writer.writerows(rows)
    lines = [
        "# Night delivery forecast",
        "",
        f"Across the four cities, the forecast is **{level:,.0f} delivered orders per week** "
        f"or **{4*level:,.0f} deliveries over four weeks**. The data end on 22 November 2026.",
        "",
        f"This estimate assumes the same {STORES} eligible stores, nightly hours (00:00–04:00 IST) "
        "and experiment fee policy. It does not estimate demand if everyone pays a delivery fee.",
        "",
        "| Week beginning | Week ending | Night orders |",
        "| --- | --- | ---: |",
        *[f"| {a:%d %b %Y} | {b:%d %b %Y} | {n:,.0f} |" for a,b,n,_ in rows],
        "",
        "## How the baseline was selected",
        "",
        "Night deliveries in launch weeks 1–8 were " + ", ".join(f"{v:,}" for v in history) + ".",
        "",
        "Each candidate predicts the mean of the most recent available weeks. "
        "For weeks 5–8, the rolling check uses only observations before each target week. "
        "The fixed check uses only weeks 1–4 to forecast all four target weeks at once. "
        "The fixed check most closely matches this planning horizon. "
        "It has only one forecast origin and shares the same targets as the rolling check.",
        "",
        "| Trailing window | Rolling MAE (orders/week) | Fixed MAE (orders/week) |",
        "| --- | ---: | ---: |",
        *[f"| {w} | {mae:g} | {fixed:g} |" for mae,w,fixed in scores],
        "",
        f"The {best}-week window minimised rolling mean absolute error (MAE). "
        "The forecast holds that level constant until a new observation is available. "
        "With just four evaluation weeks used for model selection, future error remains uncertain.",
        "",
        f"Restricting the rolling check to weeks 6–8 gives a weekly MAE of "
        f"{last_three_mae(1):.2f} orders for the last week and {last_three_mae(4):.2f} "
        "for the four-week mean. This illustrates how much the choice of test weeks can matter.",
        "",
        "## Demand scenarios",
        "",
        f"Free delivery lifted orders per assigned user by {early:.2f}% in weeks 1–4 and "
        f"{late:.2f}% in weeks 5–8. The final observed week already reflects recent demand. "
        "The baseline assumes no further change. The experiment cannot tell us how long the effect will last.",
        "",
        "| Assumption | Four-week orders | Orders per store-night |",
        "| --- | ---: | ---: |",
        f"| Both groups at the recent control rate | {no_lift:,.0f} | {no_lift/nights:.2f} |",
        f"| Selected baseline | {total:,.0f} | {total/nights:.2f} |",
        f"| Repeat the last four weeks | {sum(history[-4:]):,} | {sum(history[-4:])/nights:.2f} |",
        "",
        f"The first scenario applies the weeks 5–8 control rate ({recent:,} orders among "
        f"{ASSIGNED['control']:,} assigned customers) to all {sum(ASSIGNED.values()):,} customers. "
        "These scenarios illustrate possible volumes. They do not provide a prediction interval "
        "or estimate the effect of withdrawing the offer.",
        "",
        "## Break-even volume",
        "",
        f"At ₹{NIGHTLY_COST:,.0f} per store-night and ₹{per_order:.2f} of variable contribution per order, "
        f"break-even requires {target:.2f} deliveries per store-night. Across {nights:,} store-nights "
        f"the minimum is **{required:,} orders**, calculated before rounding the unit figures. "
        f"{comparison} This comparison holds contribution per order constant. Changes in the mix "
        "of paid and waived orders can move the threshold. See [unit economics](unit_economics.md).",
        "",
        "Run `python scripts/forecast_nights.py` from the repository root. The script uses "
        "`dashboard_daily.csv` and `experiment_results.csv` in `reports/aggregates/`.",
        ""
    ]
    (data / "night_forecast.csv").write_bytes(csv_text.getvalue().encode())
    (data.parent / "night_forecast.md").write_bytes("\n".join(lines).encode())
    return best, level


if __name__ == "__main__":
    window, weekly = build()
    print(f"Trailing weeks: {window} | weekly night orders: {weekly:,.0f} | four weeks: {4*weekly:,.0f}")
