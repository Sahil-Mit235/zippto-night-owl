"""Render the M1 report from the validated transaction, using only aggregates."""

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


def diagnostics(connection):
    # Each typed event carries the frequency of its original rows, including exact copies.
    result = connection.execute(r"""
        SELECT count(*) FILTER (WHERE source_row_count > 1) AS repeated_ids,
               sum(source_row_count) FILTER (WHERE source_row_count > 1) AS repeated_rows,
               sum(source_row_count) FILTER (WHERE c.customer_id IS NULL) AS missing_customer,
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
        SELECT count(*) FILTER (WHERE refund_at_ist::DATE <> order_at_ist::DATE) AS refund_date_changes,
               count(*) FILTER (WHERE (hour(refund_at_ist) < 4) <> (hour(order_at_ist) < 4)) AS refund_band_changes,
               count(*) FILTER (WHERE (refund_at_ist >= TIMESTAMP '2026-09-28') <>
                                     (order_at_ist >= TIMESTAMP '2026-09-28')) AS refund_launch_changes,
               coalesce(sum(-refund_gmv) FILTER (
                   WHERE refund_at_ist >= DATE '2026-08-03' + INTERVAL '16 weeks'), 0) AS late_amount
        FROM staging.refund_links WHERE link_status = 'LINKED'
    """)
    metrics.update(zip((col[0] for col in result.description), result.fetchone()))
    return metrics


def build_report(connection, standard, deduplication, classification, refunds, orders):
    d, breakdowns, impacts = deduplication
    counts, amounts, tests, genuine, _ = classification
    q = diagnostics(connection)
    test_count = sum(n for (category, _), n in counts.items() if category == "TEST")
    cancelled = counts["CANCELLED", "CANCELLED"]
    delivered = counts["DELIVERED", "DELIVERED"]
    refund_rows, refund_events, refund_copies = breakdowns["status"].get("REFUNDED", (0, 0, 0))
    duplicate_ids = d["Remaining duplicate IDs"]
    unresolved_time = standard["Unresolved timestamps"]
    unlinked = refunds["refund_events"] - refunds["linked"]

    coverage = (f"Deliveries span {orders['first_date']} to {orders['last_date']} across "
                f"{orders['dates']:,} dates in {orders['weeks']:,} weeks." if delivered else "No genuine deliveries.")
    issues = [
        ("Exact duplicates", "All source fields identical", d["Exact duplicate excess rows"], "Keep one copy",
         duplicate_ids, "Prevents double counting"),
        ("Additional representations", "Different raw rows, same standardised event",
         d["Additional representation-based duplicate excess"], "Group on all business fields",
         duplicate_ids, "Removes residual duplication"),
        ("Repeated event IDs", f"{q['repeated_ids']:,} IDs with multiple copies", q["repeated_rows"],
         "Reject conflicts and retain source counts", duplicate_ids, "Prevents inflated event totals"),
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
        ("Duplicate refunds", f"{refund_rows:,} raw rows for {refund_events:,} refund IDs",
         refund_copies, "Deduplicate before linking", duplicate_ids, "Prevents double subtraction"),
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

Affected counts use raw rows unless labelled as events. Repeated-ID rows include every copy. Only the excess copies count as removals. Issues overlap, so use the reconciliation above to track exclusions. Unresolved counts refer to the analytical data.

| Issue | Detection method | Affected rows | Corrective action | Unresolved rows | Business impact |
| --- | --- | ---: | --- | ---: | --- |
{register}

Of the final deliveries, {q['blank_promos']:,} have blank promo codes. Only blanks paired with a positive discount count as unresolved for promotion attribution.

## Refund attribution

Of the delivered orders, {refunds['full_refunds']:,} had full refunds, {refunds['partial_refunds']:,} had partial refunds and {refunds['no_refund']:,} had none. The link checks found {refunds['unmatched']:,} unmatched, {refunds['ambiguous']:,} ambiguous and {refunds['inconsistent']:,} inconsistent events.

Using refund time in place of order time would change the date for {q['refund_date_changes']:,} linked events, the day/night band for {q['refund_band_changes']:,} and the launch period for {q['refund_launch_changes']:,}. These counts overlap.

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
