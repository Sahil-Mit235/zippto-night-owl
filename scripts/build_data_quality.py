"""Render the M1 report from the validated transaction, using only aggregates."""

from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile


class PublicationError(RuntimeError):
    pass


def publish(path, report):
    """Replace the previous report only after the database commit and a complete write."""
    path = Path(path)
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(report.encode("utf-8"))
        temporary.replace(path)
    except OSError as error:
        raise PublicationError from error
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def duplicate_counts(connection):
    """Count copies of each raw version before comparing versions within an event."""
    return connection.execute("""
        WITH versions AS (
            SELECT *, count(*) AS copies FROM raw.orders GROUP BY ALL
        ), events AS (
            SELECT order_id, status, count(*) AS variants, sum(copies) AS n,
                   sum(copies) FILTER (WHERE copies > 1) AS exact_rows
            FROM versions GROUP BY order_id, status
        )
        SELECT 'Exact copies', coalesce(sum(exact_rows), 0), count(*), coalesce(sum(n - variants), 0)
        FROM events WHERE exact_rows IS NOT NULL
        UNION ALL
        SELECT 'Multiple raw versions', coalesce(sum(n), 0), count(*), coalesce(sum(variants - 1), 0)
        FROM events WHERE variants > 1
        UNION ALL
        SELECT 'All repeated event IDs', coalesce(sum(n), 0), count(*), coalesce(sum(n - 1), 0)
        FROM events WHERE n > 1
        UNION ALL
        SELECT 'Refund subset', coalesce(sum(n), 0), count(*), coalesce(sum(n - 1), 0)
        FROM events WHERE n > 1 AND status = 'REFUNDED'
        ORDER BY 1
    """).fetchall()


def overlap_counts(connection, key):
    # Ordering by ID counts each unordered pair once, including simultaneous starts.
    if key not in ("rider_id", "customer_id"):
        raise ValueError("Unexpected overlap key")
    return connection.execute(f"""
        WITH windows AS (
            SELECT order_id, {key}, store_id, order_at_ist AS placed,
                   order_at_ist + delivered_minutes * INTERVAL '1 minute' AS finished
            FROM analytics.orders
        ), pairs AS (
            SELECT a.order_id AS first_id, b.order_id AS second_id,
                   a.store_id <> b.store_id AS cross_store, a.placed = b.placed AS simultaneous
            FROM windows a JOIN windows b ON a.{key} = b.{key} AND a.order_id < b.order_id
              AND a.placed < b.finished AND b.placed < a.finished
        )
        SELECT count(*), (SELECT count(*) FROM (
                   SELECT first_id FROM pairs UNION SELECT second_id FROM pairs
               )), count(*) FILTER (WHERE cross_store), count(*) FILTER (WHERE simultaneous),
               count(*) FILTER (WHERE simultaneous AND cross_store)
        FROM pairs
    """).fetchone()


def refund_excess(connection, *, post_launch):
    """Compare total linked refunds with two inferred amounts at placement."""
    return connection.execute("""
        WITH gaps AS (
            SELECT refund_amount - (gmv - discount) AS goods_gap,
                   goods_gap - delivery_fee AS checkout_gap
            FROM analytics.orders WHERE has_refund AND (NOT ? OR is_post_launch)
        )
        SELECT count(*) FILTER (WHERE goods_gap > 0), coalesce(sum(greatest(goods_gap, 0)), 0),
               count(*) FILTER (WHERE checkout_gap > 0), coalesce(sum(greatest(checkout_gap, 0)), 0)
        FROM gaps
    """, [post_launch]).fetchone()


def promotion_counts(connection):
    # Only the two public promotion labels are safe to display.
    return connection.execute(r"""
        WITH promos AS (
            SELECT CASE WHEN promo_code IN ('SAVE15', 'NIGHT15') THEN promo_code ELSE 'Other' END AS code,
                   least(gmv * 0.15, 75.00) AS benchmark, discount
            FROM analytics.orders WHERE NOT regexp_full_match(promo_code, '[\s\p{Z}]*')
        )
        SELECT coalesce(code, 'Total'), count(*),
               count(*) FILTER (WHERE abs(benchmark - discount) > 0.005),
               count(*) FILTER (WHERE round(benchmark, 2) <> discount),
               coalesce(sum(round(benchmark, 2) - discount), 0)
        FROM promos GROUP BY ROLLUP(code) ORDER BY code NULLS LAST
    """).fetchall()


def diagnostics(connection):
    # Each typed event carries the frequency of its original rows, including exact copies.
    result = connection.execute(r"""
        SELECT sum(source_row_count) FILTER (WHERE c.customer_id IS NULL) AS missing_customer,
               sum(source_row_count) FILTER (WHERE a.customer_id IS NULL) AS missing_assignment,
               sum(source_row_count) FILTER (WHERE gmv > 0 AND discount > gmv) AS excess_discount,
               count(*) FILTER (WHERE is_test AND gmv > 0 AND discount > gmv) AS test_discounts,
               count(*) FILTER (WHERE NOT is_test AND gmv > 0 AND discount > gmv) AS genuine_discounts,
               sum(source_row_count) FILTER (WHERE delivered_minutes IS NULL) AS missing_minutes,
               sum(source_row_count) FILTER (WHERE delivered_minutes IS NULL AND status = 'DELIVERED') AS missing_delivered,
               sum(source_row_count) FILTER (WHERE blank_promo) AS missing_promo,
               count(*) FILTER (WHERE retained AND blank_promo) AS blank_promos,
               count(*) FILTER (WHERE retained AND blank_promo AND discount > 0) AS unexplained_promos,
               count(*) FILTER (WHERE retained AND is_test) AS retained_tests,
               count(*) FILTER (WHERE retained AND status = 'CANCELLED') AS retained_cancellations,
               count(*) FILTER (WHERE retained AND status = 'REFUNDED') AS retained_refund_rows,
               count(*) FILTER (WHERE retained AND gmv > 0 AND discount > gmv) AS retained_excess,
               count(*) FILTER (WHERE NOT is_test AND status = 'REFUNDED' AND gmv < 0) AS negative_refunds
        FROM (
            SELECT e.*, regexp_full_match(e.promo_code, '[\s\p{Z}]*') AS blank_promo,
                   o.order_id IS NOT NULL AS retained
            FROM staging.events_typed e LEFT JOIN analytics.orders o USING (order_id)
        ) events
        LEFT JOIN raw.customers c USING (customer_id)
        LEFT JOIN raw.experiment_assignment a USING (customer_id)
    """)
    metrics = {col[0]: value or 0 for col, value in zip(result.description, result.fetchone())}
    result = connection.execute("""
        SELECT min(elapsed_seconds) AS shortest_delay, max(elapsed_seconds) AS longest_delay,
               count(*) FILTER (WHERE refund_at_ist::DATE <> order_at_ist::DATE) AS refund_date_changes,
               count(*) FILTER (WHERE (hour(refund_at_ist) < 4) <> (hour(order_at_ist) < 4)) AS refund_band_changes,
               count(*) FILTER (WHERE (refund_at_ist >= TIMESTAMP '2026-09-28') <>
                                     (order_at_ist >= TIMESTAMP '2026-09-28')) AS refund_launch_changes,
               coalesce(sum(-refund_gmv) FILTER (
                   WHERE refund_at_ist >= DATE '2026-08-03' + INTERVAL '16 weeks'), 0) AS late_amount
        FROM staging.refund_links WHERE link_status = 'LINKED'
    """)
    metrics.update(zip((col[0] for col in result.description), result.fetchone()))
    result = connection.execute("""
        SELECT count(*) FILTER (WHERE order_date < signup_date) AS before_signup,
               count(*) FILTER (WHERE order_date = signup_date) AS same_date,
               count(*) FILTER (WHERE order_hour = 4) AS hour_four,
               count(*) FILTER (WHERE order_hour = 5) AS hour_five
        FROM analytics.orders JOIN analytics.assigned_users USING (customer_id)
    """)
    metrics.update(zip((col[0] for col in result.description), result.fetchone()))
    metrics["long_days"] = connection.execute("""
        SELECT count(*) FROM (
            SELECT rider_id, order_date FROM analytics.orders GROUP BY rider_id, order_date
            HAVING max(order_at_ist) - min(order_at_ist) >= INTERVAL '20 hours'
        )
    """).fetchone()[0]
    return metrics


def build_report(connection, standard, deduplication, classification, refunds, orders):
    d, _, impacts = deduplication
    counts, amounts, tests, genuine, _ = classification
    q = diagnostics(connection)
    test_count = sum(n for (category, _), n in counts.items() if category == "TEST")
    cancelled = counts["CANCELLED", "CANCELLED"]
    delivered = counts["DELIVERED", "DELIVERED"]
    unresolved_time = standard["Unresolved timestamps"]
    unlinked = refunds["refund_events"] - refunds["linked"]

    duplicates = duplicate_counts(connection)
    removed = {name: n for name, _, _, n in duplicates}
    if (removed["Exact copies"] != d["Exact duplicate excess rows"]
            or removed["Multiple raw versions"] != d["Additional representation-based duplicate excess"]
            or removed["All repeated event IDs"] != d["Duplicate excess rows removed"]):
        raise ValueError("Duplicate register does not reconcile to the pipeline")
    duplicate_table = "\n".join(
        f"| {name} | {rows:,} | {events:,} | {excess:,} |" for name, rows, events, excess in duplicates
    )
    windows = "\n".join(
        f"| {label} | " + " | ".join(f"{n:,}" for n in overlap_counts(connection, key)) + " |"
        for label, key in (("Same rider", "rider_id"), ("Same customer", "customer_id"))
    )
    promotions = promotion_counts(connection)
    if not (sum(row[1] for row in promotions[:-1]) == promotions[-1][1] == delivered - q["blank_promos"]):
        raise ValueError("Promotional deliveries do not reconcile")
    promotion_table = "\n".join(
        f"| {code} | {n:,} | {outside:,} | {different:,} | {gap:,.2f} |"
        for code, n, outside, different, gap in promotions
    )
    excess_rows = []
    for label, post in (("All weeks", False), ("Since launch", True)):
        goods, goods_gap, checkout, checkout_gap = refund_excess(connection, post_launch=post)
        excess_rows.append(f"| {label} | {goods:,} | {goods_gap:,.2f} | {checkout:,} | {checkout_gap:,.2f} |")
    excess_table = "\n".join(excess_rows)
    delay = "No linked refund delays were observed."
    if q["shortest_delay"] is not None:
        first, last = (timedelta(seconds=q[key]) for key in ("shortest_delay", "longest_delay"))
        delay = (f"Every linked refund had the same delay from placement ({first}, h:mm:ss)."
                 if first == last else f"Refund delays ranged from {first} to {last} after placement.")

    coverage = (f"Deliveries span {orders['first_date']} to {orders['last_date']} across "
                f"{orders['dates']:,} dates in {orders['weeks']:,} weeks." if delivered else "No genuine deliveries.")
    issues = [
        ("City variants", f"Compare with store city. {standard['Cities with surrounding whitespace']:,} rows have extra spaces",
         standard["Corrected city values"], "Use the store city", standard["Unmatched stores"], "Consistent city totals"),
        ("Mixed clocks", "UTC marker on legacy POS", standard["UTC conversions"], "Convert UTC to IST",
         unresolved_time, "Aligns order placement times"),
        ("Calendar date", "Written date differs from IST", standard["Calendar dates changed"],
         "Use the IST date", unresolved_time, "Correct day and week"),
        ("Night classification", "Written clock differs from IST band", standard["Day/night classifications changed"],
         "Use the IST hour", unresolved_time, "Correct night volume"),
        ("Launch classification", "IST conversion crosses launch", standard["Launch-period classifications changed"],
         "Use IST placement", unresolved_time, "Correct baseline and launch periods"),
        ("Test events", "Test flag set", f"{test_count:,} events", "Separate before status filters",
         q["retained_tests"], "Removes simulated demand"),
        ("Missing customer", f"Customer join fails on {tests['missing_customers']:,} test events",
         q["missing_customer"], "Require a unique customer on genuine events", genuine["missing_customers"], "Protects buyer counts"),
        ("Missing assignment", f"Assignment join fails on {tests['missing_assignments']:,} test events",
         q["missing_assignment"], "Require a unique assignment on genuine events", genuine["missing_assignments"], "Protects group attribution"),
        ("Discount above positive GMV", f"{q['test_discounts']:,} test and {q['genuine_discounts']:,} genuine events",
         q["excess_discount"], "Isolate tests and validate deliveries", q["retained_excess"], "Prevents invalid discounts"),
        ("Cancellations", "Cancelled status after test removal", f"{cancelled:,} events", "Exclude from deliveries",
         q["retained_cancellations"], "Avoids overstated GMV"),
        ("Missing duration", f"Blank minutes, including {q['missing_delivered']:,} delivered rows",
         q["missing_minutes"], "Require valid minutes on genuine deliveries", genuine["duration_issues"],
         "Protects on-time measurement"),
        ("Missing promo code", "Empty or whitespace-only code", q["missing_promo"],
         "Flag blanks with a positive discount", q["unexplained_promos"], "Preserves observed discounts"),
        ("Negative refunds", "Genuine refunds with negative GMV", f"{q['negative_refunds']:,} events",
         "Subtract the amount from the original order", q["retained_refund_rows"], "Avoids counting refunds as orders"),
        ("Refund matching", "Check parent, attributes, time and amount", f"{refunds['refund_events']:,} events",
         "Strip only the final -R to match a delivery", unlinked, "Reconciles gross and net GMV"),
        ("Late refunds", "Refund after study end", f"{refunds['after_window']:,} events",
         "Retain against the original order", unlinked, "Avoids overstated net GMV"),
        ("Refund timing", "Day/night band differs at refund time", f"{q['refund_band_changes']:,} events",
         "Classify by placement", orders["invalid_calendar"], "Preserves day and night attribution"),
    ]
    register = "\n".join(
        f"| {issue} | {method} | {format(affected, ',') if isinstance(affected, int) else affected} | "
        f"{action} | {remaining:,} | {impact} |"
        for issue, method, affected, action, remaining, impact in issues
    )
    return f"""# Zippto Night Owl · Data quality (M1)

## Scope and definitions

The 16-week study began on 3 August 2026. Midnight delivery launched on 28 September at 00:00 IST. Night runs from 00:00 inclusive to 04:00 exclusive. Each distinct event ID represents an order or a refund. The analytical table contains one row per genuine delivered order, including fully refunded deliveries.

## Row reconciliation

| Stage | Rows | Change from previous stage |
| --- | ---: | --- |
| Raw order rows | {standard['Input rows']:,} | All source rows |
| Standardised events | {standard['Output rows']:,} | Added IST timestamps and canonical cities |
| Unique events | {d['Output rows']:,} | Removed {d['Duplicate excess rows removed']:,} excess copies |
| Genuine events | {counts.total() - test_count:,} | Set aside {test_count:,} test events |
| Genuine delivered orders | {delivered:,} | Excluded {cancelled:,} cancellations and separated {refunds['refund_events']:,} refunds |
| Refund-reconciled orders | {refunds['delivered_after']:,} | Applied {refunds['linked']:,} linked refunds to deliveries |
| Final analytical orders | {orders['unique_orders']:,} | Joined assignments and stores |

## Issue register

### Duplicate events

| Comparison | Raw rows involved | Distinct events | Excess copies removed |
| --- | ---: | ---: | ---: |
{duplicate_table}

Exact copies match every source field. For IDs with multiple versions, excess counts only the additional versions after collapsing exact copies. Events can appear in both groups. The total includes refunds. The pipeline rejects conflicting business values. After validation, {d['Remaining duplicate IDs']:,} event IDs remain duplicated.

### Other checks

Affected counts use raw rows unless labelled as events. Issues overlap. Unresolved counts refer to the analytical data.

| Issue | Detection method | Affected rows | Corrective action | Unresolved rows | Business impact |
| --- | --- | ---: | --- | ---: | --- |
{register}

## Delivery patterns across all weeks

| Shared assignment | Overlapping pairs | Distinct deliveries involved | Cross-store pairs | Same-second pairs | Same second across stores |
| --- | ---: | ---: | ---: | ---: | ---: |
{windows}

The inferred window includes placement and excludes the estimated end time (placement plus recorded delivery minutes). Each overlapping pair counts once, including across midnight. Windows touching only at an endpoint are excluded. Overlap alone does not invalidate an order.

| Timing check | Count |
| --- | ---: |
| Rider-days with at least 20 hours between first and last placement on the same IST date | {q['long_days']:,} |
| Orders before the registration date | {q['before_signup']:,} |
| Orders on the registration date | {q['same_date']:,} |
| Placements from 04:00 to 05:00 IST | {q['hour_four']:,} |
| Placements from 05:00 to 06:00 IST | {q['hour_five']:,} |

Dispatch timestamps, routes and shift records are unavailable. Spans and overlaps cannot establish hours worked or rider capacity. Date-only signups cannot establish the sequence within a day. Empty hours alone cannot distinguish closure from missing coverage.

## Promotions on genuine deliveries

| Code | Deliveries | Outside half a paisa | Different after rounding | Benchmark less recorded (₹) |
| --- | ---: | ---: | ---: | ---: |
{promotion_table}

The screening benchmark is 15% of GMV capped at ₹75. The tolerance applies before rounding. The last two columns use half-up rounding to paise. The promotion rules are undocumented, so recorded discounts are retained. Another {q['blank_promos']:,} deliveries have blank codes, including {q['unexplained_promos']:,} with a positive discount.

## Refund attribution

Of the delivered orders, {refunds['full_refunds']:,} had full refunds, {refunds['partial_refunds']:,} had partial refunds and {refunds['no_refund']:,} had none. The link checks found {refunds['unmatched']:,} unmatched, {refunds['ambiguous']:,} ambiguous and {refunds['inconsistent']:,} inconsistent events.

{delay}

Using refund time in place of order time would change the date for {q['refund_date_changes']:,} linked events, the day/night band for {q['refund_band_changes']:,} and the launch period for {q['refund_launch_changes']:,}. These counts overlap.

| Placement period | Above discounted goods | Excess (₹) | Above inferred checkout | Excess (₹) |
| --- | ---: | ---: | ---: | ---: |
{excess_table}

Discounted goods equal GMV less discount. Inferred checkout adds the delivery fee. Each comparison counts deliveries whose linked refunds exceed that amount and sums only the excess. The groups overlap. Promotion funding and payment settlement are unknown, so these gaps cannot establish cash overpayments.

## Financial impact

| Measure | INR |
| --- | ---: |
| Excess non-test delivered GMV removed with duplicates | {impacts['Excess non-test delivered GMV']:,.2f} |
| Excess refund magnitude removed with duplicates | {impacts['Excess refunded amount (positive magnitude)']:,.2f} |
| Genuine cancelled GMV excluded | {amounts['CANCELLED', 'CANCELLED']:,.2f} |
| Late refund magnitude retained within total refunds | {q['late_amount']:,.2f} |
| Delivered GMV | {orders['gmv']:,.2f} |
| Refund amount | {orders['refunds']:,.2f} |
| **Net GMV** | **{orders['net_gmv']:,.2f}** |

Net GMV equals delivered GMV less linked refunds. The earlier adjustments describe separate cleaning steps.

## Integrity checks and limitations

- {coverage} The order-level comparison found {orders['changed_orders']:,} missing or altered deliveries, {orders['invalid_mappings']:,} mapping errors and {orders['invalid_timing']:,} timing errors. Monetary values reconcile at decimal precision.
- The model retains {orders['unique_users']:,} assigned customers, including non-buyers. Historical group labels support baseline checks. Night deliveries from ineligible stores total {orders['ineligible_nights']:,}, with {orders['prelaunch_nights']:,} night deliveries before launch.
- Unmarked app times are assumed to be IST. Store records supply the authoritative city, reducing {standard['Original distinct cities']:,} raw spellings to {standard['Standardised distinct cities']:,} cities. Eligibility is assumed constant over the study.
- Refund coverage is limited to recorded events with a terminal -R and a validated parent. Later unobserved refunds could change net GMV.
"""
