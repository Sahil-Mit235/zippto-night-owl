"""Build the assigned-customer panel and publish M4 aggregate results."""

import csv
from io import StringIO
from pathlib import Path
import sys

import duckdb
import numpy as np
import pandas as pd

if __package__:
    from . import experiment_stats as stats, run_analysis as analysis
else:
    import experiment_stats as stats
    import run_analysis as analysis


SQL = analysis.ROOT / "sql" / "09_experiment_metrics.sql"
require, table = analysis.require, analysis.table


def validate(db):
    assignment = analysis.records(db, """
        WITH original AS (
            SELECT customer_id, count(*) AS copies,
                   count(DISTINCT (experiment_group, assigned_at)) AS versions
            FROM raw.experiment_assignment GROUP BY customer_id
        )
        SELECT count(*) FILTER (WHERE copies > 1) AS duplicates,
               count(*) FILTER (WHERE versions > 1) AS conflicts FROM original
    """)[0]
    require(not assignment["duplicates"] and not assignment["conflicts"], "Duplicate or conflicting raw assignments")
    coverage = analysis.records(db, """
        WITH weeks AS (
            SELECT customer_id, count(*) AS n, count(DISTINCT launch_week) AS weeks,
                   min(launch_week) AS first_week, max(launch_week) AS last_week,
                   count(DISTINCT experiment_group) AS groups_seen, min(experiment_group) AS arm
            FROM analytics.experiment_weeks GROUP BY customer_id
        ), periods AS (
            SELECT customer_id, count(*) AS n, count(DISTINCT period) AS periods
            FROM analytics.experiment_periods GROUP BY customer_id
        )
        SELECT count(*) AS users, count(DISTINCT u.customer_id) AS distinct_users, sum(w.n) AS panel_rows,
               min(u.assigned_at) AS first_assignment, max(u.assigned_at) AS last_assignment,
               count(*) FILTER (WHERE u.assigned_at <> DATE '2026-09-28') AS off_launch,
               count(*) FILTER (WHERE a.customer_id IS NULL OR u.customer_id IS NULL OR s.customer_id IS NULL
                 OR w.customer_id IS NULL OR p.customer_id IS NULL OR trim(u.customer_id) = ''
                 OR u.experiment_group NOT IN ('control', 'free_delivery')
                 OR u.assigned_at IS NULL OR u.signup_date IS NULL OR u.signup_date > u.assigned_at
                 OR (a.experiment_group, a.assigned_at) IS DISTINCT FROM (u.experiment_group, u.assigned_at::VARCHAR)
                 OR (s.experiment_group, s.customer_city, s.signup_date, s.assigned_at)
                    IS DISTINCT FROM (u.experiment_group, u.customer_city, u.signup_date, u.assigned_at)
                 OR w.n <> 8 OR w.weeks <> 8 OR w.first_week <> 1 OR w.last_week <> 8
                 OR w.groups_seen <> 1 OR w.arm IS DISTINCT FROM u.experiment_group
                 OR p.n <> 2 OR p.periods <> 2 OR u.early_orders + u.late_orders <> u.night_orders) AS errors
        FROM raw.experiment_assignment a FULL JOIN analytics.assigned_users s USING (customer_id)
        FULL JOIN analytics.experiment_users u USING (customer_id)
        FULL JOIN weeks w USING (customer_id) FULL JOIN periods p USING (customer_id)
    """)[0]
    require(coverage["users"] == coverage["distinct_users"] and not coverage["errors"],
            "Assignment or panel coverage failed")
    mismatches = db.execute("""
        SELECT count(*) FROM analytics.orders o FULL JOIN analytics.order_economics e USING (order_id)
        LEFT JOIN analytics.assigned_users a ON a.customer_id = o.customer_id
        WHERE o.order_id IS NULL OR e.order_id IS NULL OR a.customer_id IS NULL
           OR a.experiment_group IS DISTINCT FROM o.experiment_group
           OR (o.experiment_group, o.hour_band, o.launch_week, o.gmv, o.discount, o.delivery_fee, o.refund_amount)
           IS DISTINCT FROM (e.experiment_group, e.hour_band, e.launch_week, e.gmv, e.discount, e.delivery_fee, e.refund_amount)
    """).fetchone()[0]
    require(not mismatches, "Order economics and assignment sources disagree. Rebuild Phase 3")
    totals = db.execute("""
        SELECT sum(pre_orders), sum(pre_gmv), sum(night_orders), sum(night_gmv), sum(night_discount),
               sum(night_fees), sum(night_refunds), sum(night_variable), sum(night_allocated),
               sum(day_orders), sum(day_gmv), sum(day_variable), sum(total_variable)
        FROM analytics.experiment_users
    """).fetchone()
    source = db.execute("""
        WITH bands AS (
            SELECT * FROM analytics.profitability WHERE breakdown = 'band' AND is_post_launch
        ), idle AS (
            SELECT coalesce(sum(unallocated_cost), 0) AS cost FROM analytics.store_nights
        )
        SELECT b.orders, b.gmv, coalesce(n.orders, 0), coalesce(n.gmv, 0), coalesce(n.discount, 0),
               coalesce(n.delivery_fee, 0), coalesce(n.refund_amount, 0), coalesce(n.variable_contribution, 0),
               coalesce(n.contribution_margin, 0) + idle.cost, coalesce(d.orders, 0), coalesce(d.gmv, 0),
               coalesce(d.variable_contribution, 0), coalesce(p.variable_contribution, 0)
        FROM (SELECT count(*) AS orders, coalesce(sum(gmv), 0) AS gmv
              FROM analytics.orders WHERE NOT is_post_launch) b CROSS JOIN idle
        LEFT JOIN bands n ON n.hour_band = 'Night' LEFT JOIN bands d ON d.hour_band = 'Day'
        LEFT JOIN analytics.profitability p ON p.is_post_launch AND p.breakdown = 'network'
    """).fetchone()
    require(totals == source, "Experiment financial or delivery totals disagree with Phase 3")
    fees = analysis.records(db, """
        WITH checks AS (
            SELECT experiment_group, customer_id, delivery_fee,
                   CASE WHEN experiment_group = 'free_delivery' THEN delivery_fee <> 0
                        ELSE delivery_fee = 0 END AS exception
            FROM analytics.orders WHERE is_post_launch AND is_night
        )
        SELECT experiment_group, count(*) AS orders, min(delivery_fee) AS minimum, max(delivery_fee) AS maximum,
               count(*) FILTER (WHERE exception) AS exceptions,
               count(DISTINCT customer_id) FILTER (WHERE exception) AS affected
        FROM checks GROUP BY experiment_group ORDER BY experiment_group
    """)
    return assignment | coverage | {"fees": fees}


def balance(users, treated):
    measures = [("Tenure at launch (days)", users.tenure_days, 1), ("Pre-launch orders", users.pre_orders, 1),
                ("Pre-launch active (%)", users.pre_active, 100), ("Pre-launch GMV (INR)", users.pre_gmv, 1)]
    cities = sorted(users.customer_city.unique())
    require(set(cities) <= analysis.PUBLIC_CITIES, "Unreviewed customer city")
    measures += [(city + " (%)", users.customer_city == city, 100) for city in cities]
    results = []
    for name, values, scale in measures:
        row = stats.compare(values, treated, scale=scale)
        row.update(metric=name, smd=stats.standardized_difference(values, treated))
        results.append(row)
    stats.holm(results)
    covariates = np.column_stack([np.asarray(x, dtype=float) for _, x, _ in measures[:-1]])
    return results, covariates


# A denominator column requests a ratio of totals with a customer-level delta SE.
METRICS = [
    ("Night orders / user", "night_orders", None, "orders"),
    ("Night variable contribution / user", "night_variable", None, "INR"),
    ("Night conversion", "night_buyer", None, "%"),
    ("Night orders / night buyer", "night_orders", "night_buyer", "orders"),
    ("Night AOV", "night_gmv", "night_orders", "INR"),
    ("Night GMV / user", "night_gmv", None, "INR"),
    ("Night delivery fees / user", "night_fees", None, "INR"),
    ("Night refund rate", "night_refunds", "night_gmv", "%"),
    ("Night variable contribution / order", "night_variable", "night_orders", "INR"),
    ("Night allocated contribution / order", "night_allocated", "night_orders", "INR"),
    ("Night allocated contribution / user", "night_allocated", None, "INR"),
    ("Combined variable contribution / user", "total_variable", None, "INR"),
    ("Combined allocated contribution / user", "total_allocated", None, "INR"),
    ("Day conversion", "day_buyer", None, "%"),
    ("Day orders / user", "day_orders", None, "orders"),
    ("Day GMV / user", "day_gmv", None, "INR"),
    ("Day variable contribution / user", "day_variable", None, "INR"),
]


def effects(users, treated):
    rows = []
    for name, base, denominator, unit in METRICS:
        estimate = stats.compare(users[base], treated, users[denominator] if denominator else None,
                                 scale=100 if unit == "%" else 1)
        rows.append(dict(metric=name, unit=unit, family="primary" if len(rows) < 2 else "secondary", **estimate))
    stats.holm(rows[:2])
    stats.holm(rows[2:])
    return rows


def time_effects(db, users, treated):
    outcomes = []
    for source, key in (("experiment_weeks", "launch_week"), ("experiment_periods", "period")):
        data = db.execute(f"""
            SELECT {key}, experiment_group, night_orders, night_buyer
            FROM analytics.{source} ORDER BY {key}, customer_id
        """).df()
        for period, group in data.groupby(key, sort=True):
            arm = group.experiment_group.to_numpy() == "free_delivery"
            for field, scale in (("night_orders", 1), ("night_buyer", 100)):
                values = stats.compare(group[field], arm, scale=scale)
                outcomes.append(dict(period=period, metric=field, **values))
    paired = stats.compare(users.late_orders - users.early_orders, treated, relative=False)
    return outcomes, paired


def daytime(users):
    rows = []
    for label, group in (("All eight weeks", users.night_buyer.to_numpy()),
                         ("Early adoption", users.early_orders.to_numpy() > 0)):
        early = label == "Early adoption"
        for field in ("orders", "gmv"):
            pre = users[("recent_" if early else "pre_") + "day_" + field]
            post = users[("late_" if early else "") + "day_" + field]
            for period, values in (("Before", pre), ("After", post), ("Change", post - pre)):
                estimate = stats.compare(values, group, relative=False)
                rows.append(dict(cohort=label, metric=field, period=period, nonbuyers=int((~group).sum()),
                                 buyers=int(group.sum()), **estimate))
    return rows


def analyse(db):
    checks = validate(db)
    users = db.execute("""
        SELECT * EXCLUDE (customer_id, signup_date, assigned_at), day_variable + night_allocated AS total_allocated
        FROM analytics.experiment_users ORDER BY customer_id
    """).df()
    treated = users.experiment_group.to_numpy() == "free_delivery"
    control, free = int((~treated).sum()), int(treated.sum())
    require(min(control, free) > 1, "Both arms need at least two assigned customers")
    checks.update(control=control, free=free, srm=stats.sample_ratio_p(control, free))
    baseline, x = balance(users, treated)
    outcomes = effects(users, treated)
    primary = outcomes[0]
    q12 = analysis.answer_queries(db)["Q12"][2][0]
    require((primary["treatment"], primary["control"], primary["lift_pct"]) == q12,
            "Unrounded demand estimates disagree with Phase 3 Q12")
    adjusted = [(label, stats.adjusted_contrast(users[col], treated, x)) for label, col, _, _ in METRICS[:2]]
    weekly, paired = time_effects(db, users, treated)
    return dict(checks=checks, baseline=baseline, effects=outcomes, adjusted=adjusted, weekly=weekly,
                paired=paired, daytime=daytime(users))


def fmt(value, places=4):
    return "—" if value is None else f"{value:,.{places}f}"


def probability(p):
    if p is None:
        return "—"
    return "<1e-300" if p < 1e-300 else (f"{p:.2e}" if p < 0.0001 else f"{p:.4f}")


def interval(r, places=4):
    return "—" if r["low"] is None else f"[{fmt(r['low'], places)}, {fmt(r['high'], places)}]"


def effect_table(rows):
    body = []
    for r in rows:
        decimals = 2 if r["unit"] == "INR" else 4
        body.append((r["metric"], r["unit"], *(fmt(r[k], decimals) for k in ("control", "treatment", "difference")),
                     fmt(r["lift_pct"], 2), interval(r, decimals), probability(r["p"]), probability(r["holm_p"])))
    return table(["Outcome", "Unit", "Control", "Free", "Difference", "Lift %", "95% CI for difference", "p", "Holm p"], body)


def experiment_report(result):
    c, baseline, effects = result["checks"], result["baseline"], result["effects"]
    demand, margin = effects[:2]
    weekly, paired = result["weekly"], result["paired"]
    split = "evidence of a sample ratio mismatch" if c["srm"] < 0.05 else "no clear sample ratio mismatch"
    flagged = [r["metric"] for r in baseline if r["holm_p"] is not None and r["holm_p"] < 0.05]
    largest = max((r["smd"] for r in baseline if r["smd"] is not None), default=None)
    adjusted = [(name, fmt(r["difference"]), interval(r), probability(r["p"]))
                for name, r in result["adjusted"] if r is not None]
    fee = next(r for r in effects if r["metric"] == "Night delivery fees / user")
    combined = next(r for r in effects if r["metric"] == "Combined variable contribution / user")
    primary_signal = all(r["holm_p"] is not None and r["holm_p"] < 0.05 for r in effects[:2])
    decision = ("The additional orders did not cover the lost fees. Keep paid delivery as the default while testing a targeted offer."
                if primary_signal and demand["difference"] > 0 and margin["difference"] < 0 and fee["difference"] < 0
                else "Evaluate both demand and contribution before extending the offer.")
    conversion = next(r for r in effects if r["metric"] == "Night conversion")
    timing = (f"All assignments occurred on {c['first_assignment']}." if c["first_assignment"] == c["last_assignment"]
              else f"Assignment dates span {c['first_assignment']} to {c['last_assignment']}.")
    persistence = "The change is inconclusive."
    if paired["p"] is not None and paired["p"] < 0.05:
        persistence = "The demand effect weakened." if paired["difference"] < 0 else "The demand effect strengthened."
    weeks = []
    for orders, buyers in zip(weekly[::2], weekly[1::2], strict=True):
        period = {"early": "1–4", "late": "5–8"}.get(orders["period"], orders["period"])
        weeks.append((period, fmt(buyers["control"], 2), fmt(buyers["treatment"], 2), fmt(buyers["difference"], 2),
                      fmt(orders["control"], 5), fmt(orders["treatment"], 5), fmt(orders["difference"], 5),
                      fmt(orders["lift_pct"], 2), interval(orders, 5), probability(orders["p"])))
    lines = [
        "# Zippto Night Owl · Free-delivery experiment (M4)",
        "## Decision and design",
        f"Compared with control, free delivery changed night orders by **{demand['difference']:+.4f}** and "
        f"night variable contribution by **INR {margin['difference']:+.2f}** per assigned customer. {decision}",
        "The intention-to-treat comparison uses original assignment over 28 September through 22 November 2026. "
        "Night covers 00:00 inclusive to 04:00 exclusive IST at placement. Genuine deliveries include fully refunded orders. "
        "The comparison period before launch begins 3 August. The customer is the unit of assignment and inference.",
        f"All {c['users']:,} assigned customers enter each of eight weeks ({c['panel_rows']:,} customer-weeks). "
        "Inactive weeks have zero outcomes. Order counts and financial totals reconcile to Phase 3. "
        "The unrounded night rates and lift match Q12 exactly.",
        "## Randomisation checks",
        table(["Assignment", "Customers", "Share"], [
            (label, f"{c[k]:,}", f"{100 * c[k] / c['users']:.2f}%") for label, k in
            (("Control", "control"), ("Free delivery", "free"))]),
        f"Against an expected equal split, the two-sided score test gives p = {probability(c['srm'])}, "
        f"with {split}. {timing} "
        f"Off-launch assignments {c['off_launch']:,}, duplicate IDs {c['duplicates']:,}, conflicting assignments {c['conflicts']:,}.",
        table(["Baseline measure", "Control", "Free", "Absolute SMD", "p", "Holm p"],
              [(r["metric"], fmt(r["control"], 3), fmt(r["treatment"], 3), fmt(r["smd"]),
                probability(r["p"]), probability(r["holm_p"])) for r in baseline]),
        f"Absolute standardised differences divide the mean gap by the root mean of the two arm variances. "
        f"The largest is {fmt(largest)}. " + (f"After Holm correction, {', '.join(flagged)} differs at the 5% level. "
        if flagged else "No baseline measure passes the 5% Holm threshold. ") + "Observed balance cannot prove the allocation mechanism.",
        "### Recorded night fees",
        table(["Assignment", "Deliveries", "Fee range (INR)", "Exceptions", "Affected customers"],
              [("Free delivery" if r["experiment_group"] == "free_delivery" else "Control", f"{r['orders']:,}",
                f"{r['minimum']:.2f}" if r["minimum"] == r["maximum"] else f"{r['minimum']:.2f}–{r['maximum']:.2f}",
                f"{r['exceptions']:,}", f"{r['affected']:,}") for r in c["fees"]]),
        "Exceptions are charged free-delivery orders or waived control orders. Every customer stays in their assigned arm. "
        "Fees only reveal compliance on completed deliveries. Offer visibility to non-buyers is unknown.",
        "## Primary outcomes",
        effect_table(effects[:2]),
        (f"The log-ratio 95% interval for night order lift is **[{fmt(demand['lift_low_pct'], 2)}%, "
         f"{fmt(demand['lift_high_pct'], 2)}%]**." if demand["lift_low_pct"] is not None else
         "The log-ratio interval is undefined because a rate or its sampling variance is zero."),
        "## Secondary outcomes",
        effect_table(effects[2:]),
        "Differences are free delivery minus control. Conversion means at least one delivery in the band. "
        "Rate differences and intervals use percentage points. Lift is omitted for nonpositive control values or negative treatment estimates. "
        "A dash also marks undefined inference.",
        f"The night conversion gap was {fmt(conversion['difference'], 3)} percentage points "
        f"(95% CI {interval(conversion, 3)}). Orders per night buyer condition on purchase after assignment. "
        "This contrast is descriptive. "
        "AOV, refund amount divided by original GMV and per-order margins reflect the mix of realised orders. "
        "They do not identify a change for a fixed set of purchasers.",
        "### Inference and sensitivity",
        "Large arms support two-sided normal tests with separate customer-level sample variances, including binary conversion. "
        "For ratios of totals, the delta method uses each customer's numerator minus the arm ratio times their denominator, "
        "divided by the mean denominator. Intervals are pointwise 95%. Holm adjustment controls family-wise error separately "
        "for the two primary outcomes, the secondary outcomes and baseline checks at 5%. "
        "In the aggregate CSV files, p-values below 1e-300 are stored at that lower bound.",
        "An exploratory adjustment fits separate linear models by arm, centred at the pooled baseline mean, with HC2 robust errors. "
        "Covariates are customer city, tenure, prior activity, deliveries and GMV. The unadjusted comparison remains primary.",
        table(["Adjusted primary outcome", "Difference", "95% CI", "p"], adjusted) if adjusted else
        "Insufficient independent baseline variation for the adjusted models.",
        "## Persistence",
        table(["Week", "Control conv. %", "Free conv. %", "Δ pp", "Control orders/user", "Free orders/user",
               "Δ orders/user", "Lift %", "95% CI for Δ orders", "p"], weeks),
        "Four-week rows use cumulative orders and any purchase during the window. Weekly contrasts are exploratory. "
        "The formal comparison subtracts weeks 1–4 from weeks 5–8 within each customer, then compares the two arm means.",
        f"Control changed by {fmt(paired['control'])} orders per user and free delivery by {fmt(paired['treatment'])}. "
        f"The interaction is **{fmt(paired['difference'])}** (95% CI {interval(paired)}, two-sided p = {probability(paired['p'])}). "
        f"{persistence} Eight weeks cannot establish novelty as the cause, habit formation or retention after withdrawal.",
        "## Commercial implications",
        f"Night fees changed by INR {fmt(fee['difference'], 2)} per assigned customer. The remaining variable components "
        f"changed by INR {fmt(margin['difference'] - fee['difference'], 2)}. Combined day and night variable contribution "
        f"changed by INR {fmt(combined['difference'], 2)} (Holm p = {probability(combined['holm_p'])}). "
        + ("This combined result is inconclusive after adjustment for secondary comparisons."
           if combined["holm_p"] is not None and combined["holm_p"] >= 0.05 else ""),
        "Variable contribution follows the official goods margin, discount, fee, rider and packaging formula. "
        "Fixed operating costs are shared. Allocated margins use the pooled store-night shares and are descriptive, "
        "with uncertainty conditional on the observed allocation. Idle costs stay at network level. "
        "Reallocating fixed costs between groups creates no direct savings.",
        "Customer-level uncertainty assumes independent customers. Shared capacity, congestion or household spillovers could violate this. "
        "Test a capped or minimum-basket waiver against paid delivery, with a longer follow-up after withdrawal. "
        "Predefine combined contribution per assigned customer as the decision metric and monitor capacity by store.",
    ]
    return "\n\n".join(lines) + "\n"


def daytime_report(result):
    day_effects = [r for r in result["effects"] if r["metric"].startswith("Day ")]
    cohort = result["daytime"]
    day = next(r for r in day_effects if r["metric"] == "Day orders / user")
    raw = next(r for r in cohort if r["period"] == "After" and r["metric"] == "orders")
    interpretation = ("The interval includes zero, so both substitution and increased daytime ordering remain plausible."
                      if day["low"] is not None and day["low"] <= 0 <= day["high"] else
                      "Interpret this secondary contrast alongside its multiplicity adjustment.")
    lines = [
        "# Zippto Night Owl · Daytime purchasing",
        f"Night buyers averaged {fmt(raw['treatment'])} daytime deliveries versus {fmt(raw['control'])} for other "
        f"assigned customers over the eight weeks after launch. The difference was {fmt(raw['difference'])} "
        f"(95% CI {interval(raw)}). Daytime covers placements from 04:00 until midnight IST.",
    ]
    for label, heading, explanation in [
        ("All eight weeks", "Observed night buyers and non-buyers",
         "Buyer status uses any night delivery during the eight launch weeks. Before and after cover the eight weeks "
         "on either side of 28 September 2026. Both cohorts include people with zero daytime deliveries."),
        ("Early adoption", "Time-ordered sensitivity",
         "Classify customers by night purchases in launch weeks 1–4, then compare daytime activity in weeks 5–8 "
         "with the final four pre-launch weeks. Customers who first buy at night later remain in the original comparison cohort."),
    ]:
        rows = [r for r in cohort if r["cohort"] == label]
        lines.extend([
            "## " + heading, explanation,
            table(["Measure per user", "Window", f"No night purchase ({rows[0]['nonbuyers']:,})",
                   f"Night purchase ({rows[0]['buyers']:,})", "Gap", "95% CI for gap", "p"],
                  [("Orders" if r["metric"] == "orders" else "GMV (INR)", r["period"],
                    *(fmt(r[k], decimals) for k in ("control", "treatment", "difference")),
                    interval(r, decimals), probability(r["p"])) for r in rows
                   for decimals in [4 if r["metric"] == "orders" else 2]]),
        ])
    lines.extend([
        "Gaps subtract non-buyers from night buyers. Change rows compare each customer's after-minus-before difference. "
        "Intervals and two-sided p-values use customer-level unequal-variance normal approximations. These are exploratory comparisons.",
        "Customers select into night purchasing. Prior engagement can drive both kinds of orders, and frequent daytime use "
        "may lead to trying night delivery. Comparing changes and separating the windows helps describe timing but cannot "
        "eliminate reverse causality, time-varying confounding or regression to the mean.",
        "## Randomised daytime comparison",
        "This intention-to-treat analysis compares the original free-delivery and control groups, including non-buyers. "
        "Differences are free minus control. Conversion differences are percentage points. Holm adjustment uses the full M4 secondary family.",
        effect_table(day_effects),
        f"The day order difference per assigned customer is {fmt(day['difference'])} (95% CI {interval(day)}). "
        f"{interpretation} The experiment tests the night fee offer. It cannot isolate the effect of choosing to shop at night. "
        "Aggregate changes can also mask customers moving individual baskets between time bands.",
    ])
    return "\n\n".join(lines) + "\n"


def aggregate_csv(rows):
    output = StringIO()
    writer = csv.DictWriter(output, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    for row in rows:
        # Platform math libraries can differ in the last digits of a tail probability.
        # Round only the exported probabilities, after all inference and adjustments.
        record = row.copy()
        for key in ("p", "holm_p"):
            if record.get(key) is not None:
                record[key] = format(max(record[key], 1e-300), ".12g")
        writer.writerow(record)
    return output.getvalue()


def outputs(result):
    cohort = [dict(cohort=r["cohort"], metric=r["metric"], period=r["period"], nonbuyers=r["nonbuyers"],
                   buyers=r["buyers"], nonbuyer_mean=r["control"], buyer_mean=r["treatment"],
                   difference=r["difference"], low=r["low"], high=r["high"], p=r["p"])
              for r in result["daytime"]]
    weekly = []
    for entry in result["weekly"]:
        row = entry.copy()
        period = row.pop("period")
        week = period if period not in ("early", "late") else None
        weekly.append(dict(window="week" if week else period, launch_week=week,
                           unit="%" if row["metric"] == "night_buyer" else "orders", **row))
    return {
        "experiment_analysis.md": experiment_report(result),
        "daytime_behavior.md": daytime_report(result),
        "aggregates/experiment_results.csv": aggregate_csv(result["effects"]),
        "aggregates/weekly_effects.csv": aggregate_csv(weekly),
        "aggregates/daytime_comparisons.csv": aggregate_csv(cohort),
    }


def run_experiment(database=analysis.DATABASE, report_dir=analysis.REPORTS):
    require(Path(database).is_file(), "Build Phases 2 and 3 first")
    inputs = (SQL, analysis.QUESTIONS)
    before = [analysis.file_fingerprint(p) for p in inputs]
    with duckdb.connect(str(database)) as db:
        db.execute("BEGIN TRANSACTION")
        try:
            db.execute(SQL.read_text(encoding="utf-8-sig"))
            result = analyse(db)
            files = outputs(result)
            require(before == [analysis.file_fingerprint(p) for p in inputs], "SQL changed during analysis")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    for name, content in files.items():
        analysis.publish(Path(report_dir) / name, content)
    return result


if __name__ == "__main__":
    try:
        results = run_experiment()
    except analysis.PublicationError:
        sys.exit("Experiment committed. Check report directory permissions and rerun publication.")
    except analysis.ValidationError as error:
        sys.exit(f"Experiment validation failed. {error}")
    except (duckdb.Error, OSError, ValueError, ArithmeticError) as error:
        sys.exit(f"Experiment failed ({type(error).__name__}). Check the Phase 3 database and SQL.")
    print("Verified {users:,} assignments, {panel_rows:,} customer-weeks, financial totals and Q12.".format(**results["checks"]))
    print("Published two reports and three aggregate CSV files.")
