"""Refresh unit economics and publish the validated M2 and M3 aggregates."""

from collections import Counter
import csv
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import re
import sys

import duckdb

if __package__:
    from .build_data_quality import PublicationError, publish, refund_excess
    from .run_pipeline import DATABASE, RAW_DIR, ROOT, ValidationError, file_fingerprint, require
else:
    from build_data_quality import PublicationError, publish, refund_excess
    from run_pipeline import DATABASE, RAW_DIR, ROOT, ValidationError, file_fingerprint, require


ECONOMICS = ROOT / "sql" / "07_unit_economics.sql"
QUESTIONS = ROOT / "sql" / "08_business_questions.sql"
REPORTS = ROOT / "reports"
PUBLIC_CITIES = {"Bengaluru", "Gurugram", "Hyderabad", "Mumbai"}


def records(db, sql):
    result = db.execute(sql)
    fields = [column[0] for column in result.description]
    return [dict(zip(fields, row)) for row in result.fetchall()]


def load_costs(db, sheet, riders):
    data = json.loads(sheet.read_text(encoding="utf-8-sig"), parse_float=Decimal, parse_int=Decimal)
    fields = {"goods_margin": ("gross_margin_on_goods", 8),
              "packaging": ("packaging_cost_per_order", 6),
              "nightly_cost": ("night_store_cost_per_store_per_night_inr", 6)}
    for name, (key, scale) in fields.items():
        value = data.get(key)
        require(isinstance(value, Decimal) and value.is_finite() and value >= 0
                and value == round(value, scale), f"Invalid cost parameter {key}")
        require(name != "goods_margin" or value <= 1, "Goods margin must be a fraction")
        db.execute(f"SET VARIABLE {name} = ?", [value])
    with riders.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        require(next(reader, None) == ["hour", "rider_cost_per_order"], "Unexpected rider cost header")
        require(Counter(map(tuple, reader)) == Counter(db.execute("SELECT * FROM raw.cost_rider_by_hour").fetchall()),
                "Rider rates have changed. Rebuild Phase 2 first")


def validate(db):
    costs = records(db, "SELECT * FROM analytics.cost_parameters")[0]
    audit = records(db, """
        SELECT count(*) AS rows_joined, count(DISTINCT e.order_id) AS unique_orders,
               count(*) FILTER (WHERE o.order_id IS NULL OR e.order_id IS NULL
                  OR (o.gmv, o.discount, o.delivery_fee, o.net_gmv, o.refund_amount, o.order_hour)
                     IS DISTINCT FROM (e.gmv, e.discount, e.delivery_fee, e.net_gmv, e.refund_amount, e.order_hour)
                  OR e.rider_cost IS DISTINCT FROM r.rider_cost
                  OR e.packaging_cost IS DISTINCT FROM p.packaging
                  OR (NOT o.is_night AND e.allocated_night_cost <> 0)) AS errors,
               count(*) FILTER (WHERE o.is_post_launch) AS post_orders,
               sum(e.contribution_margin) FILTER (WHERE o.is_post_launch) AS post_margin
        FROM analytics.orders o FULL JOIN analytics.order_economics e USING (order_id)
        LEFT JOIN analytics.rider_rates r ON r.order_hour = o.order_hour
        CROSS JOIN analytics.cost_parameters p
    """)[0]
    require(not audit["errors"] and audit["rows_joined"] == audit["unique_orders"],
            "Order coverage, amounts or applied costs changed")
    fixed = records(db, """
        WITH allocated AS (
            SELECT store_id, order_date AS operating_date, count(*) AS deliveries,
                   sum(allocated_night_cost) AS amount
            FROM analytics.order_economics WHERE hour_band = 'Night'
            GROUP BY store_id, order_date
        )
        SELECT count(*) AS nights, count(DISTINCT (store_id, operating_date)) AS distinct_nights,
               count(DISTINCT operating_date) AS days, min(operating_date) AS first_day, max(operating_date) AS last_day,
               count(*) FILTER (WHERE orders = 0) AS empty_nights,
               count(*) FILTER (WHERE orders IS DISTINCT FROM coalesce(deliveries, 0)
                   OR coalesce(amount, 0) + unallocated_cost IS DISTINCT FROM nightly_cost) AS errors,
               coalesce(sum(amount), 0) AS allocated, coalesce(sum(unallocated_cost), 0) AS idle,
               coalesce(sum(nightly_cost), 0) AS total
        FROM analytics.store_nights FULL JOIN allocated USING (store_id, operating_date)
    """)[0]
    fixed["stores"] = db.execute("SELECT count(*) FROM raw.stores WHERE night_enabled = 'True'").fetchone()[0]
    launch = date(2026, 9, 28)
    end = date(2026, 8, 3) + timedelta(weeks=16)
    if fixed["stores"]:
        require((fixed["first_day"], fixed["last_day"], fixed["days"]) ==
                (launch, end - timedelta(days=1), (end - launch).days), "Incomplete operating dates")
    require(not fixed["errors"] and fixed["nights"] == fixed["distinct_nights"] == fixed["stores"] * fixed["days"]
            and fixed["total"] == costs["nightly_cost"] * fixed["nights"] == fixed["allocated"] + fixed["idle"],
            "Operating calendar or fixed costs do not reconcile")
    totals = records(db, """
        SELECT breakdown, sum(orders) AS orders, sum(night_cost) AS fixed, sum(contribution_margin) AS margin
        FROM analytics.profitability WHERE is_post_launch AND breakdown <> 'store_night' GROUP BY breakdown
    """)
    for row in totals:
        require(row["orders"] == audit["post_orders"] and row["fixed"] == fixed["total"]
                and row["margin"] == (audit["post_margin"] or 0) - fixed["idle"],
                f"Profitability does not reconcile for {row['breakdown']}")
    cities = db.execute("SELECT DISTINCT city FROM analytics.profitability WHERE city IS NOT NULL").fetchall()
    require(all(city in PUBLIC_CITIES for city, in cities), "Unreviewed city label in public output")
    return costs, fixed


def answer_queries(db):
    sections = re.split(r"^-- (?=Q\d{2} \| )", QUESTIONS.read_text(encoding="utf-8-sig"), flags=re.M)
    answers = {}
    for section in sections[1:]:
        header, sql = section.strip().split("\n", 1)
        number, label = header.split(" | ", 1)
        answers[number] = (label, sql, db.execute(sql).fetchall())
    require(list(answers) == [f"Q{i:02d}" for i in range(1, 13)] and len(sections) == 13,
            "Expected exactly one query per question in order")
    return answers


def number(value, places=2, suffix=""):
    return "Undefined" if value is None else f"{value:,.{places}f}{suffix}"


def money(value):
    return "Undefined" if value is None else ("-₹" if value < 0 else "₹") + number(abs(value))


def format_answer(key, rows):
    if not rows:
        return "Undefined"
    if key in {"Q01", "Q10", "Q11"}:
        return f"{rows[0][0]:,}"
    if key == "Q02":
        return "<br>".join(f"{rank}. {city} {money(amount)}" for rank, city, amount in rows)
    if key == "Q03":
        return number(rows[0][0], 2, "%")
    if key == "Q08":
        repeat, buyers, rate = rows[0]
        return f"{number(rate, 2, '%')} ({repeat:,} of {buyers:,} night buyers)"
    if key == "Q12":
        free, control, lift = rows[0]
        return f"Free delivery {number(free, 6)}, control {number(control, 6)}. Lift {number(lift, 2, '%')}"
    return "<br>".join(f"{label} {number(value, 2, '%') if key in {'Q05', 'Q09'} else money(value)}"
                       for label, value in rows)


def table(headers, rows):
    def line(cells):
        return "| " + " | ".join(map(str, cells)) + " |"
    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def business_report(answers):
    summary = table(["No.", "Business question", "Answer", "Query"], [
        (key, label, format_answer(key, rows), f"[SQL](#{key.lower()})")
        for key, (label, _, rows) in answers.items()
    ])
    queries = "\n\n".join(f"### {key}\n\n```sql\n{sql}\n```" for key, (_, sql, _) in answers.items())
    return f"""# Zippto Night Owl · Business answers (M3)

Launch began on 28 September 2026. Night covers 00:00 inclusive to 04:00 exclusive IST by order placement.
Deliveries include fully refunded orders. Q12 retains every assigned customer and reports observed rates.

{summary}

## Executable DuckDB queries

Run these queries against the local database after the economics refresh.

{queries}
"""


def economics_report(db, costs, fixed):
    rows = records(db, """
        SELECT *, adjusted_margin / nullif(orders, 0) AS adjusted_per_order
        FROM analytics.profitability
        WHERE breakdown = 'study_week' OR (is_post_launch AND breakdown IN ('network', 'band', 'city_band', 'city_launch_week'))
        ORDER BY week_number, launch_week, city, hour_band
    """)
    network = next(r for r in rows if r["breakdown"] == "network")
    bands = [r for r in rows if r["breakdown"] == "band"]
    cities = [r for r in rows if r["breakdown"] == "city_band"]
    above_goods, goods_gap, _, _ = refund_excess(db, post_launch=True)
    # The band total already includes idle costs. Only zero-fee deliveries change.
    night_cm = next((r["contribution_margin"] for r in bands if r["hour_band"] == "Night"), Decimal(0))
    waived = db.execute("""
        SELECT count(*) FROM analytics.orders
        WHERE is_post_launch AND is_night AND delivery_fee = 0
    """).fetchone()[0]
    scenario_fee = Decimal("25")
    additional_fees = waived * scenario_fee
    hours = records(db, """
        SELECT coalesce(h.hour, p.order_hour) AS hour, coalesce(orders, 0) AS orders,
               coalesce(gmv, 0) AS gmv, coalesce(net_revenue, 0) AS net_revenue,
               coalesce(rider_cost, 0) AS rider_cost, coalesce(packaging_cost, 0) AS packaging_cost,
               coalesce(night_cost, 0) AS night_cost, coalesce(variable_contribution, 0) AS variable_contribution,
               coalesce(contribution_margin, 0) AS contribution_margin, margin_per_order, margin_pct_gmv
        FROM range(24) h(hour) FULL JOIN (
            SELECT * FROM analytics.profitability WHERE is_post_launch AND breakdown = 'hour'
        ) p ON h.hour = p.order_hour
        ORDER BY 1
    """)
    targets = records(db, "SELECT * FROM analytics.night_break_even ORDER BY city NULLS LAST")
    speed = db.execute("""
        SELECT hour_band, count(*) AS deliveries, count(*) FILTER (WHERE delivered_minutes <= 10) AS within_ten,
               100.0 * within_ten / nullif(deliveries, 0) AS pct
        FROM analytics.orders WHERE is_post_launch GROUP BY hour_band ORDER BY hour_band
    """).fetchall()
    lines = [
        "# Zippto Night Owl · Unit economics (M2)",
        "Results cover deliveries since 28 September 2026 through 22 November 2026 unless stated otherwise. "
        "All amounts are INR. Placement time determines the hour and day in IST. Night runs from 00:00 inclusive to 04:00 exclusive.",
        "## Official methodology",
        f"**Net revenue = {costs['goods_margin']:.2%} × (GMV − discount) + delivery fee.** "
        "The official formula uses the recorded fee. Refunds reduce net GMV and enter a separate sensitivity calculation below.",
        f"Variable contribution deducts the hourly rider charge and {money(costs['packaging'])} packaging per delivery. "
        f"Contribution margin also deducts {money(costs['nightly_cost'])} per enabled store-night. "
        "The allocation pools all experiment groups before any segmentation.",
        "## Contribution waterfall",
        table(["Measure", "INR"], [(label, number(network[key])) for label, key in [
            ("GMV", "gmv"), ("Discounts", "discount"), ("Delivery fees", "delivery_fee"),
            ("Net revenue", "net_revenue"), ("Less rider cost", "rider_cost"), ("Less packaging", "packaging_cost"),
            ("Variable contribution", "variable_contribution"), ("Less night store cost", "night_cost"),
            ("Contribution margin", "contribution_margin"), ("Contribution per order", "margin_per_order")]]),
        f"Across {network['orders']:,} deliveries, contribution was {number(network['margin_pct_gmv'], 2, '%')} of GMV. "
        "All totals use unrounded inputs. Displayed components may differ by a paisa.",
        "## Day and night by city",
        table(["Market", "Band", "Orders", "GMV", "Discounts", "Fees", "Refunds", "Net GMV", "Net revenue"],
              [(r["city"] or "Network", r["hour_band"], number(r["orders"], 0),
                *(number(r[k]) for k in ("gmv", "discount", "delivery_fee", "refund_amount", "net_gmv", "net_revenue")))
               for r in bands + cities]),
    ]

    def margins(headers, groups):
        return table(headers + ["Orders", "Rider", "Packaging", "Variable", "Store cost", "Contribution", "Per order", "% GMV"],
                     [(*labels, number(r["orders"], 0),
                       *(number(r[k]) for k in ("rider_cost", "packaging_cost", "variable_contribution",
                                                "night_cost", "contribution_margin", "margin_per_order")),
                       number(r["margin_pct_gmv"], 2, "%")) for labels, r in groups])

    lines.extend([
        margins(["Market", "Band"], [((r["city"] or "Network", r["hour_band"]), r) for r in bands + cities]),
        "## Night fixed costs",
        f"{fixed['stores']:,} enabled stores × {fixed['days']:,} operating dates × {money(costs['nightly_cost'])} "
        f"= **{money(fixed['total'])}** across {fixed['nights']:,} store-nights.",
        f"Allocated to orders **{money(fixed['allocated'])}**. Unallocated cost across {fixed['empty_nights']:,} "
        f"empty store-nights **{money(fixed['idle'])}**. Both amounts reduce aggregate contribution.",
        "Each occupied store-night divides its cost equally in units of 0.00000001 INR. "
        "Any remaining units go to successive orders sorted by identifier. Empty nights have no placement hour "
        "and enter the hourly view separately when present.",
        "## Night break-even demand",
        table(["Market", "Store-nights", "Variable/order", "Actual/night", "Target/night", "Actual orders", "Minimum orders", "Gap"],
              [(r["city"] or "Network", number(r["store_nights"], 0), number(r["variable_per_order"]),
                number(r["actual_per_night"]), number(r["required_per_night"]), number(r["orders"], 0),
                number(r["required_orders"], 0), number(r["demand_gap"], 0)) for r in targets]),
        "Divide fixed cost by observed variable contribution per order and round up to a whole order for the period. "
        "Nightly figures are averages per enabled store-night. Gap equals minimum orders less actual orders. "
        "A nonpositive or unobserved variable contribution makes the target undefined.",
        "The network target holds the observed city mix constant. City targets hold each city's own economics constant. "
        "The targets assume unchanged fees, baskets, costs and capacity.",
        "## Mechanical pricing sensitivity",
        f"Collecting {money(scenario_fee)} on night deliveries with a waived fee ({waived:,} in total) "
        f"would add **{money(additional_fees)}** to contribution. Night contribution would move from "
        f"{money(night_cm)} to **{money(night_cm + additional_fees)}**.",
        "This hypothetical accounting scenario holds order quantities, baskets, discounts and costs constant. "
        "It does not estimate customer demand after a pricing change.",
        "## Refund-adjusted sensitivity",
        "This scenario deducts the full original discount from net GMV, even on refunded orders, before applying "
        "the goods margin. Delivery fees and costs stay unchanged. Official contribution uses original GMV.",
        f"Recorded refunds exceeded GMV less discount on {above_goods:,} post-launch deliveries "
        f"by {money(goods_gap)} in total. Promotion funding and actual refund settlement are unknown. "
        "These differences cannot establish how much cash customers received.",
        table(["Band", "Official contribution", "Adjusted revenue", "Adjusted contribution", "Adjusted per order"],
              [(r["hour_band"] or "Network", *(number(r[k]) for k in
                 ("contribution_margin", "adjusted_revenue", "adjusted_margin", "adjusted_per_order")))
               for r in bands + [network]]),
        "## Supplementary delivery speed",
        "Q05 uses each delivery's own promise. This comparison uses a common ten-minute threshold.",
        table(["Band", "Deliveries", "Within 10 minutes", "Share"],
              [(band, number(n, 0), number(fast, 0), number(pct, 2, "%")) for band, n, fast, pct in speed]),
        "## Placement hour",
        margins(["Hour (IST)"], [(("Idle" if r["hour"] is None else f"{r['hour']:02d}:00",), r) for r in hours]),
        "## Weekly economics",
        margins(["Study week", "Launch week"],
                [((r["week_number"], r["launch_week"] or "Pre-launch"), r) for r in rows if r["breakdown"] == "study_week"]),
        "<details>\n<summary>City by launch week</summary>",
        margins(["City", "Launch week"], [((r["city"], r["launch_week"]), r)
                                           for r in rows if r["breakdown"] == "city_launch_week"]),
        "</details>",
        "## Interpretation limits",
        "The calendar assumes every enabled store operated every night. The costing model has no store-specific closures "
        "or capacity changes. The analysis attributes recorded refunds to placement and cannot capture unobserved future refunds. "
        "Differences by city, hour and assignment are descriptive. Rider records lack dispatch timestamps, "
        "routes and shifts. Overlapping delivery windows cannot establish spare capacity or whether "
        "riders could handle the break-even volume.",
    ])
    return "\n\n".join(lines) + "\n"


def run_analysis(database=DATABASE, raw_dir=RAW_DIR, report_dir=REPORTS):
    database, raw_dir, report_dir = map(Path, (database, raw_dir, report_dir))
    require(database.is_file(), "Run the Phase 2 pipeline first")
    sheet, riders = raw_dir / "cost_sheet.json", raw_dir / "cost_rider_by_hour.csv"
    inputs = (sheet, riders, ECONOMICS, QUESTIONS)
    before = [file_fingerprint(path) for path in inputs]
    with duckdb.connect(str(database)) as db:
        db.execute("BEGIN TRANSACTION")
        try:
            load_costs(db, sheet, riders)
            db.execute(ECONOMICS.read_text(encoding="utf-8-sig"))
            costs, fixed = validate(db)
            answers = answer_queries(db)
            economics = economics_report(db, costs, fixed)
            business = business_report(answers)
            require(before == [file_fingerprint(path) for path in inputs], "Analysis inputs changed during refresh")
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    publish(report_dir / "unit_economics.md", economics)
    publish(report_dir / "business_answers.md", business)
    return answers


if __name__ == "__main__":
    try:
        results = run_analysis()
    except PublicationError:
        sys.exit("Economics committed. Report publication failed. Check the reports directory and rerun.")
    except ValidationError as error:
        sys.exit(f"Analysis validation failed. {error}")
    except (duckdb.Error, OSError, ValueError, ArithmeticError) as error:
        sys.exit(f"Analysis failed ({type(error).__name__}). Check the Phase 2 database, cost sources and SQL.")
    print(f"Validated unit economics and {len(results)} answers. Generated both Phase 3 reports.")
