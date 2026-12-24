"""Build and validate raw, staging and analytics relations in one transaction."""

from collections import Counter, defaultdict
from contextlib import suppress
import csv
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import sys

import duckdb

if __package__:
    from . import build_data_quality as quality_report
else:
    import build_data_quality as quality_report


ROOT = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT / "data" / "raw"
DATABASE = ROOT / "data" / "interim" / "zippto.duckdb"
REPORT = ROOT / "reports" / "data_quality.md"
STAGES = tuple(ROOT / "sql" / name for name in (
    "01_load_raw.sql", "02_standardize_orders.sql", "03_deduplicate_orders.sql", "04_classify_events.sql",
    "05_reconcile_refunds.sql", "06_build_analytics.sql",
))
TABLE_COLUMNS = {
    "orders": ("order_id", "customer_id", "store_id", "rider_id", "city", "created_at",
               "source_system", "status", "gmv", "discount", "delivery_fee", "promo_code",
               "promised_minutes", "delivered_minutes", "is_test"),
    "customers": ("customer_id", "city", "signup_date"),
    "stores": ("store_id", "city", "night_enabled"),
    "riders": ("rider_id", "city"),
    "experiment_assignment": ("customer_id", "experiment_group", "assigned_at"),
    "cost_rider_by_hour": ("hour", "rider_cost_per_order"),
}
EVENT_COLUMNS = ("order_id", "customer_id", "store_id", "rider_id", "city_standard", "event_at_ist",
                 "status", "gmv", "discount", "delivery_fee", "promo_code",
                 "promised_minutes", "delivered_minutes", "is_test")
STATUSES = ("DELIVERED", "CANCELLED", "REFUNDED")
NUMERIC_FIELDS = ("gmv", "discount", "delivery_fee", "promised_minutes", "delivered_minutes")
NUMERIC_POSITIONS = tuple(EVENT_COLUMNS.index(name) for name in NUMERIC_FIELDS)


class ValidationError(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise ValidationError(message)


def file_fingerprint(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def row_fingerprint(row):
    # JSON preserves field boundaries, whitespace and embedded newlines without exposing records.
    return hashlib.sha256(json.dumps(row, ensure_ascii=False, default=str).encode("utf-8")).digest()


def scan_source(path, columns):
    count, empty, rows = 0, [0] * len(columns), Counter()
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        require(tuple(next(reader, ())) == columns, f"Unexpected headers or column order: {path.name}")
        for row in reader:
            require(len(row) == len(columns), f"Inconsistent field count: {path.name}")
            count += 1
            for index, value in enumerate(row):
                empty[index] += value == ""
            rows[row_fingerprint(row)] += 1
    return count, empty, rows


def validate_raw(connection, sources):
    tables = {row[0] for row in connection.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_catalog = current_database() AND table_schema = 'raw' AND table_type = 'BASE TABLE'
    """).fetchall()}
    require(set(TABLE_COLUMNS).issubset(tables), "Expected raw tables are missing")
    summary = []
    for table, columns in TABLE_COLUMNS.items():
        source_count, source_empty, source_rows = sources[table]
        schema = connection.execute("""
            SELECT column_name, data_type FROM information_schema.columns
            WHERE table_catalog = current_database() AND table_schema = 'raw' AND table_name = ?
            ORDER BY ordinal_position
        """, [table]).fetchall()
        require(tuple(row[0] for row in schema) == columns, f"Column names/order changed: raw.{table}")
        require(all(row[1] == "VARCHAR" for row in schema), f"Non-VARCHAR columns: raw.{table}")
        count = connection.execute(f'SELECT count(*) FROM raw."{table}"').fetchone()[0]
        require(count == source_count, f"Row count mismatch: raw.{table}")
        empty, rows = [0] * len(columns), Counter()
        cursor = connection.execute(f'SELECT * FROM raw."{table}"')
        while batch := cursor.fetchmany(10000):
            for row in batch:
                require(all(isinstance(value, str) for value in row), f"NULL or converted value: raw.{table}")
                for index, value in enumerate(row):
                    empty[index] += value == ""
                rows[row_fingerprint(row)] += 1
        require(empty == source_empty, f"Empty-string counts changed: raw.{table}")
        # An unordered multiset comparison preserves duplicates without assuming SQL row order.
        require(rows == source_rows, f"Raw field values or duplicate multiplicities changed: raw.{table}")
        summary.append((f"raw.{table}", count, len(columns)))
    return summary


def written_clock(created_at, source_system):
    formats = {"app": "%Y-%m-%d %H:%M:%S", "legacy_pos": "%Y-%m-%dT%H:%M:%SZ"}
    if source_system not in formats:
        return None
    try:
        parsed = datetime.strptime(created_at, formats[source_system])
    except ValueError:
        return None
    canonical = parsed.isoformat(sep="T" if source_system == "legacy_pos" else " ", timespec="seconds")
    if source_system == "legacy_pos":
        canonical += "Z"
    return parsed if canonical == created_at else None


def validate_standardized(connection, source_orders):
    columns = TABLE_COLUMNS["orders"]
    derived = [("event_at_ist", "TIMESTAMP"), ("city_standard", "VARCHAR"),
               ("was_utc", "BOOLEAN"), ("city_changed", "BOOLEAN")]
    schema = connection.execute("""
        SELECT column_name, data_type FROM information_schema.columns
        WHERE table_catalog = current_database() AND table_schema = 'staging'
          AND table_name = 'orders_standardized' ORDER BY ordinal_position
    """).fetchall()
    require(schema == [(column, "VARCHAR") for column in columns] + derived,
            "Unexpected staging columns, order or data types")
    stores = connection.execute("SELECT store_id, city FROM raw.stores").fetchall()
    require(all(key and key.strip() and city and city.strip() for key, city in stores),
            "Store keys and authoritative cities must be nonblank")
    store_cities = dict(stores)
    require(len(store_cities) == len(stores), "Ambiguous store mappings: duplicate store IDs")
    input_count, _, source_rows = source_orders
    output_count = connection.execute("SELECT count(*) FROM staging.orders_standardized").fetchone()[0]
    require(input_count == output_count, "Raw/staging row counts differ; possible row loss or multiplication")
    metrics = {"Input rows": input_count, "Output rows": output_count,
               "Original distinct cities": 0, "Standardised distinct cities": 0,
               "Corrected city values": 0, "Cities with surrounding whitespace": 0,
               "UTC conversions": 0, "Calendar dates changed": 0,
               "Day/night classifications changed": 0, "Launch-period classifications changed": 0,
               "Unresolved timestamps": 0, "Unmatched stores": 0, "Repeated-ID business-value conflicts": 0}
    rows, business_rows, original_cities, standard_cities = Counter(), Counter(), set(), set()
    staging_columns = [name for name, _ in schema]
    business_positions = [staging_columns.index(column) for column in EVENT_COLUMNS]
    errors = Counter()
    positions = {column: index for index, column in enumerate(columns)}
    launch = datetime(2026, 9, 28)
    cursor = connection.execute("SELECT * FROM staging.orders_standardized")
    while batch := cursor.fetchmany(10000):
        for row in batch:
            original = row[:len(columns)]
            rows[row_fingerprint(original)] += 1
            business_rows[row_fingerprint(tuple(row[index] for index in business_positions))] += 1
            event_at, city_standard, was_utc, city_changed = row[len(columns):]
            city, store_id = original[positions["city"]], original[positions["store_id"]]
            source = original[positions["source_system"]]
            original_cities.add(city)
            standard_cities.add(city_standard)
            metrics["Corrected city values"] += city_changed is True
            metrics["Cities with surrounding whitespace"] += city != city.strip()
            metrics["UTC conversions"] += was_utc is True
            metrics["Unmatched stores"] += store_id not in store_cities
            errors["City mapping mismatches"] += city_standard != store_cities.get(store_id)
            errors["City audit flag mismatches"] += city_changed != (city != city_standard)
            errors["UTC audit flag mismatches"] += was_utc != (source == "legacy_pos")
            clock = written_clock(original[positions["created_at"]], source)
            if clock is None or not isinstance(event_at, datetime):
                metrics["Unresolved timestamps"] += 1
                continue
            expected = clock + (timedelta(hours=5, minutes=30) if source == "legacy_pos" else timedelta())
            errors["Timestamp conversion mismatches"] += event_at != expected
            metrics["Calendar dates changed"] += event_at.date() != clock.date()
            metrics["Day/night classifications changed"] += (event_at.hour < 4) != (clock.hour < 4)
            metrics["Launch-period classifications changed"] += (event_at >= launch) != (clock >= launch)
    require(rows == source_rows, "Staging changed original values or duplicate multiplicities")
    metrics["Original distinct cities"] = len(original_cities)
    metrics["Standardised distinct cities"] = len(standard_cities)
    # Retain is_test because it affects eligibility; exclude source representations and derived audit flags.
    business_columns = [column for column in EVENT_COLUMNS if column != "order_id"]
    business_values = ", ".join(f'"{column}"' for column in business_columns)
    metrics["Repeated-ID business-value conflicts"] = connection.execute(f"""
        SELECT count(*) FROM (
            SELECT order_id FROM staging.orders_standardized
            WHERE order_id IS NOT NULL AND NOT regexp_full_match(order_id, '\\s*')
            GROUP BY order_id HAVING count(*) > 1 AND count(DISTINCT ({business_values})) > 1
        )
    """).fetchone()[0]
    errors.update({key: metrics[key] for key in
                   ("Unresolved timestamps", "Unmatched stores", "Repeated-ID business-value conflicts")})
    failures = "; ".join(f"{label}: {count}" for label, count in errors.items() if count)
    require(not failures, f"Staging integrity validation failed ({failures})")
    return metrics, business_rows


def check_casts(event, typed, invalid):
    """Check every numeric conversion exactly and return the source GMV for reconciliation."""
    gmv = None
    for name, index, value in zip(NUMERIC_FIELDS, NUMERIC_POSITIONS, typed):
        text = event[index]
        if name == "delivered_minutes" and (text is None or not text.strip()):
            invalid[name] += value is not None
            continue
        try:
            number = Decimal(text)
        except (InvalidOperation, TypeError):
            invalid[name] += 1
            continue
        if not number.is_finite() or "_" in text or number != value:
            invalid[name] += 1
        elif name == "gmv":
            gmv = number
    invalid["is_test"] += event[-1] not in ("True", "False") or typed[-1] is not (event[-1] == "True")
    return gmv


def validate_deduplicated(connection, source_orders, business_rows):
    schema = connection.execute("""
        SELECT column_name, data_type FROM information_schema.columns
        WHERE table_catalog = current_database() AND table_schema = 'staging'
          AND table_name = 'orders_deduplicated' ORDER BY ordinal_position
    """).fetchall()
    expected = [(column, "TIMESTAMP" if column == "event_at_ist" else "VARCHAR") for column in EVENT_COLUMNS]
    require(schema == expected + [("source_row_count", "BIGINT")], "Unexpected deduplicated columns or types")
    input_count, _, exact_rows = source_orders
    distinct_input_ids = connection.execute("SELECT count(DISTINCT order_id) FROM staging.orders_standardized").fetchone()[0]
    weighted_rows, event_hashes = Counter(), {}
    duplicate_ids, conflicting_ids = set(), set()
    breakdowns = {"status": {}, "is_test": {}}
    output_count = contributing_rows = removed_rows = 0
    # Reuse the event scan for independent input totals and row-level cast checks.
    expected_counts, expected_gmv, invalid = Counter(), Counter(), Counter()
    unknown_statuses = 0
    cursor = connection.execute("""
        SELECT d.*, t.gmv, t.discount, t.delivery_fee, t.promised_minutes, t.delivered_minutes, t.is_test
        FROM staging.orders_deduplicated d LEFT JOIN staging.events_typed t USING (order_id)
    """)
    while batch := cursor.fetchmany(10000):
        for row in batch:
            event, copies = row[:len(EVENT_COLUMNS)], row[len(EVENT_COLUMNS)]
            gmv = check_casts(event, row[len(EVENT_COLUMNS) + 1:], invalid)
            status = event[EVENT_COLUMNS.index("status")]
            unknown_statuses += status not in STATUSES
            group = ("TEST" if event[-1] == "True" else status, status)
            expected_counts[group] += 1
            if gmv is not None:
                expected_gmv[group] += gmv
            require(type(copies) is int and copies > 0, "source_row_count must be a positive integer")
            identifier = event[0]
            require(isinstance(identifier, str) and bool(identifier.strip()), "Missing or blank retained event identifier")
            fingerprint = row_fingerprint(event)
            if identifier in event_hashes:
                duplicate_ids.add(identifier)
                if event_hashes[identifier] != fingerprint:
                    conflicting_ids.add(identifier)
            event_hashes[identifier] = fingerprint
            weighted_rows[fingerprint] += copies
            output_count += 1
            contributing_rows += copies
            removed_rows += copies - 1
            for dimension, groups in breakdowns.items():
                value = event[EVENT_COLUMNS.index(dimension)]
                counts = groups.setdefault(value, [0, 0, 0])
                counts[0] += copies
                counts[1] += 1
                counts[2] += copies - 1
    require(not unknown_statuses, f"Unknown or missing event statuses: {unknown_statuses}")
    require(not invalid.total(), f"Missing, invalid or inexact conversions: {dict(+invalid)}")
    require(not duplicate_ids and not conflicting_ids, "Duplicate or conflicting retained event IDs")
    require(weighted_rows == business_rows, "Deduplication lost or changed business values or contributing row counts")
    require(contributing_rows == input_count, "SUM(source_row_count) does not equal input rows")
    require(removed_rows == input_count - output_count, "SUM(source_row_count - 1) does not equal removed rows")
    require(len(event_hashes) == distinct_input_ids == output_count, "Distinct event identifiers were lost or duplicated")
    exact_excess = input_count - len(exact_rows)
    representation_excess = removed_rows - exact_excess
    require(representation_excess >= 0, "Exact and representation-based duplicate excess do not reconcile")
    for groups in breakdowns.values():
        require(tuple(sum(counts[index] for counts in groups.values()) for index in range(3))
                == (input_count, output_count, removed_rows), "Duplicate category breakdown does not reconcile")

    delivered_excess, refunded_excess = connection.execute("""
        SELECT coalesce(sum(gmv * (source_row_count - 1)) FILTER
                (WHERE status = 'DELIVERED' AND NOT is_test), 0::DECIMAL(38,2)),
            coalesce(sum(abs(gmv) * (source_row_count - 1)) FILTER
                (WHERE status = 'REFUNDED'), 0::DECIMAL(38,2))
        FROM staging.events_typed
    """).fetchone()
    metrics = {"Input rows": input_count, "Output rows": output_count,
               "Distinct event identifiers": distinct_input_ids, "Duplicate excess rows removed": removed_rows,
               "Exact duplicate excess rows": exact_excess,
               "Additional representation-based duplicate excess": representation_excess,
               "Remaining duplicate IDs": len(duplicate_ids), "Remaining business-value conflicts": len(conflicting_ids),
               "SUM(source_row_count)": contributing_rows, "SUM(source_row_count - 1)": removed_rows}
    impacts = {"Excess non-test delivered GMV": delivered_excess,
               "Excess refunded amount (positive magnitude)": refunded_excess}
    quality = {"unknown statuses": unknown_statuses, "invalid typed values": invalid.total()}
    classified = validate_classification(connection, expected_counts, expected_gmv, quality)
    return (metrics, breakdowns, impacts), classified


def validate_classification(connection, expected_counts, expected_gmv, quality):
    counts, amounts, checks = Counter(), Counter(), defaultdict(Counter)
    result = connection.execute("SELECT * FROM event_checks")
    names = [field[0] for field in result.description]
    for row in result.fetchall():
        category, status, count, amount, *issues = row
        counts[category, status] = count
        amounts[category, status] = amount
        checks[category].update(dict(zip(names[4:], issues)))
    for name in ("overlapping", "unclassified", "unexpected", "misrouted"):
        quality[name] = sum(group[name] for group in checks.values())
        require(not quality[name], f"Event membership failed ({name}: {quality[name]})")
    require(counts == expected_counts and amounts == expected_gmv,
            "Event counts or GMV by classification disagree with the deduplicated source")
    genuine = sum((checks[status] for status in STATUSES), Counter())
    for name in ("missing_customers", "missing_assignments", "refund_sign_issues"):
        require(not genuine[name], f"Genuine events failed {name} ({genuine[name]})")
    for name in ("missing_stores", "missing_riders", "delivered_money_issues", "duration_issues"):
        require(not checks["DELIVERED"][name], f"Genuine deliveries failed {name} ({checks['DELIVERED'][name]})")
    return counts, amounts, checks["TEST"], genuine, quality


def aggregate_row(result):
    return dict(zip((column[0] for column in result.description), result.fetchone()))


def validate_refunds(connection):
    m = aggregate_row(connection.execute("SELECT * FROM refund_checks"))
    problems = ("invalid_ids", "unmatched", "ambiguous", "inconsistent", "cancelled_parents", "test_parents",
                "over_refunded", "negative_net", "inconsistent_orders", "changed_deliveries")
    failures = [f"{key}={m[key]}" for key in problems if m[key]]
    if not (m["refund_events"] == m["link_rows"] == m["distinct_refunds"] == m["linked"] == m["applied_events"]
            == sum((m["elapsed_distribution"] or {}).values())):
        failures.append("refund event coverage or join multiplicity")
    if not (m["delivered_before"] == m["unique_before"] == m["delivered_after"] == m["unique_after"]
            == m["full_refunds"] + m["partial_refunds"] + m["no_refund"]):
        failures.append("delivery coverage or refund classification")
    if (m["source_refund_amount"] != m["total_refunds"]
            or m["original_gmv"] - m["total_refunds"] != m["total_net_gmv"]):
        failures.append("financial totals")
    require(not failures, "Refund reconciliation failed (" + ", ".join(failures) + ")")
    return m


def validate_analytics(connection, refunds):
    users = {"customer_id": "VARCHAR", "customer_city": "VARCHAR", "signup_date": "DATE",
             "experiment_group": "VARCHAR", "assigned_at": "DATE"}
    orders = {"city": "VARCHAR", "order_at_ist": "TIMESTAMP", "experiment_group": "VARCHAR",
              "gmv": "DECIMAL(18,2)", "discount": "DECIMAL(18,2)", "delivery_fee": "DECIMAL(18,2)",
              "refund_amount": "DECIMAL(38,2)", "net_gmv": "DECIMAL(38,2)",
              "assigned_at": "DATE", "night_enabled": "BOOLEAN", "order_date": "DATE",
              "order_hour": "INTEGER", "hour_band": "VARCHAR", "is_night": "BOOLEAN",
              "is_post_launch": "BOOLEAN", "week_start": "DATE", "week_number": "INTEGER",
              "launch_week": "INTEGER", "day_of_week": "INTEGER", "is_weekend": "BOOLEAN",
              "is_on_time": "BOOLEAN", "delay_minutes": "INTEGER"}
    for table, expected in (("assigned_users", users), ("orders", orders)):
        schema = connection.execute(f"DESCRIBE analytics.{table}").fetchall()
        actual = {row[0]: row[1] for row in schema}
        require(expected.items() <= actual.items(), f"Missing or mistyped columns in analytics.{table}")

    m = aggregate_row(connection.execute("SELECT * FROM population_checks"))
    require(m["population_rows"] == m["unique_users"] and not m["invalid_users"] and not m["invalid_dates"],
            "Invalid experiment population, customer coverage, groups or dates")
    m.update(aggregate_row(connection.execute("SELECT * FROM analytics_checks")))
    require(m["joined_rows"] == m["unique_orders"] == refunds["delivered_after"],
            "Delivered order coverage or join multiplicity changed")
    issues = ("changed_orders", "invalid_mappings", "invalid_calendar", "invalid_timing",
              "ineligible_nights", "prelaunch_nights")
    failures = [f"{key}={m[key]}" for key in issues if m[key]]
    require(not failures, "Analytics validation failed (" + ", ".join(failures) + ")")
    require((m["gmv"], m["refunds"], m["net_gmv"]) ==
            (refunds["original_gmv"], refunds["total_refunds"], refunds["total_net_gmv"]),
            "Analytics financial totals disagree with refund reconciliation")
    activity = connection.execute("SELECT * FROM assignment_activity ORDER BY experiment_group").fetchall()
    promises = connection.execute("""
        SELECT is_post_launch, hour_band, promised_minutes, count(*) FROM analytics.orders GROUP BY ALL ORDER BY ALL
    """).fetchall()
    fees = connection.execute("""
        SELECT is_post_launch, hour_band, experiment_group, delivery_fee, count(*)
        FROM analytics.orders GROUP BY ALL ORDER BY ALL
    """).fetchall()
    return m, activity, promises, fees


def print_analytics(metrics, activity, promises, fees):
    print("analytics.assigned_users PASS | {unique_users:,} assigned | {late_assignments:,} assigned after launch".format(**metrics))
    for group, assigned, zero_orders, zero_nights in activity:
        print(f"  {group} {assigned:,} | zero post-launch deliveries {zero_orders:,} | zero night deliveries {zero_nights:,}")
    print("analytics.orders PASS | {unique_orders:,} deliveries | {weeks} weeks | {dates} dates "
          "({first_date} to {last_date})".format(**metrics))
    print("Pre-launch {pre_orders:,} ({pre_buyers:,} buyers) | post-launch {post_orders:,} ({post_buyers:,} buyers) "
          "| day {post_day:,} | night {post_night:,}".format(**metrics))
    print("Night deliveries | ineligible stores {ineligible_nights:,} | pre-launch {prelaunch_nights:,}".format(**metrics))
    periods = {False: "Pre-launch", True: "Post-launch"}
    for post, band, minutes, count in promises:
        print(f"  {periods[post]} {band} promise {minutes} min | {count:,} deliveries")
    for post, band, group, fee, count in fees:
        print(f"  {periods[post]} {band} {group} fee INR {fee:,.2f} | {count:,} deliveries")
    print("Night fee diagnostics | free_delivery charged {charged_free:,} | control waived {free_control:,}".format(**metrics))
    print("Reconciled INR | GMV {gmv:,.2f} | discounts {discounts:,.2f} | fees {fees:,.2f} | "
          "refunds {refunds:,.2f} | net GMV {net_gmv:,.2f}".format(**metrics))


def run_pipeline(raw_dir=RAW_DIR, database=DATABASE, stages=STAGES, *, report_path=None):
    raw_dir, database = Path(raw_dir).resolve(), Path(database).resolve()
    stages = tuple(Path(stage).resolve() for stage in stages)
    inputs = [raw_dir / f"{table}.csv" for table in TABLE_COLUMNS] + list(stages)
    for path in inputs:
        require(path.is_file(), f"Required input missing: {path.name}")
    before = {path: file_fingerprint(path) for path in inputs}
    sources = {table: scan_source(raw_dir / f"{table}.csv", columns) for table, columns in TABLE_COLUMNS.items()}
    sql_stages = [stage.read_text(encoding="utf-8-sig") for stage in stages]
    database.parent.mkdir(parents=True, exist_ok=True)
    connection = duckdb.connect(str(database))
    try:
        connection.execute("SET VARIABLE raw_dir = ?", [raw_dir.as_posix()])
        connection.execute("BEGIN TRANSACTION")
        try:
            for sql in sql_stages:
                connection.execute(sql)
            summary = validate_raw(connection, sources)
            standardized_summary, business_rows = validate_standardized(connection, sources["orders"])
            deduplicated_summary, classified_summary = validate_deduplicated(connection, sources["orders"], business_rows)
            refund_summary = validate_refunds(connection)
            analytics_summary = validate_analytics(connection, refund_summary)
            if report_path is not None:
                report = quality_report.build_report(connection, standardized_summary, deduplicated_summary,
                                                      classified_summary, refund_summary, analytics_summary[0])
            require(before == {path: file_fingerprint(path) for path in inputs}, "Required inputs changed during the load")
            connection.execute("COMMIT")
        except BaseException:
            with suppress(duckdb.Error):
                connection.execute("ROLLBACK")
            raise
    finally:
        connection.close()
    if report_path is not None:
        quality_report.publish(report_path, report)
    return summary, standardized_summary, deduplicated_summary, classified_summary, refund_summary, analytics_summary


def main():
    try:
        summary, standardized_summary, deduplicated_summary, classified_summary, refunds, analytics = run_pipeline(report_path=REPORT)
    except quality_report.PublicationError:
        print("Database committed. Could not publish reports/data_quality.md.", file=sys.stderr)
        return 1
    except ValidationError as error:
        print(f"Pipeline failed: {error}. Pipeline refresh was not committed.", file=sys.stderr)
        return 1
    except (duckdb.Error, OSError, csv.Error, UnicodeError) as error:
        # CSV parser errors can contain source records; keep those details out of terminal output.
        print(f"Pipeline failed ({type(error).__name__}). Check input files and SQL stages; "
              "pipeline refresh was not committed.", file=sys.stderr)
        return 1
    print("Committed data/interim/zippto.duckdb and generated reports/data_quality.md")
    print(f"{'Table':30} {'Rows':>10} {'Columns':>8}  Validation")
    for table, count, columns in summary:
        print(f"{table:30} {count:>10,} {columns:>8}  PASS")
    print("Headers, VARCHAR types, empty strings, complete raw values and input fingerprints verified.")
    print("staging.orders_standardized: PASS (original rows preserved; four derived fields validated)")
    for label, count in standardized_summary.items():
        print(f"  {label}: {count:,}")
    print("Clock comparisons: original written time versus IST; night [00:00, 04:00), launch 2026-09-28 00:00.")
    metrics, breakdowns, impacts = deduplicated_summary
    print("staging.orders_deduplicated: PASS (unique event IDs; all source_row_count values positive integers)")
    for label, count in metrics.items():
        print(f"  {label}: {count:,}")
    print(f"{'Duplicate breakdown':20} {'Value':12} {'Input':>10} {'Retained':>10} {'Removed':>10}")
    for dimension, groups in breakdowns.items():
        for value, (input_rows, retained_rows, removed_rows) in sorted(groups.items()):
            print(f"{dimension:20} {value:12} {input_rows:>10,} {retained_rows:>10,} {removed_rows:>10,}")
    print("Duplicate impact diagnostics, all available weeks (INR; DECIMAL arithmetic):")
    for label, amount in impacts.items():
        print(f"  {label}: {amount:,.2f}")
    counts, amounts, tests, genuine, quality = classified_summary
    total = counts.total()
    excluded = sum(counts["TEST", status] for status in STATUSES)
    print(f"Event classification PASS | {total:,} events | {excluded:,} tests excluded | {total - excluded:,} genuine")
    print(f"{'Status':12} {'Test':>8} {'Genuine':>10} {'Genuine GMV (INR)':>22}")
    for status in STATUSES:
        amount = amounts[status, status]
        if status == "REFUNDED":
            amount = abs(amount)
        print(f"{status:12} {counts['TEST', status]:>8,} {counts[status, status]:>10,} {amount:>22,.2f}")
    print("All weeks, refunds shown as positive magnitudes. Input counts and amounts reconciled.")
    print(" | ".join(f"{name} {count:,}" for name, count in quality.items()))
    for label, issues in (("Test", tests), ("Genuine", genuine)):
        print(f"{label} missing/ambiguous references | customers {issues['missing_customers']:,} | "
              f"assignments {issues['missing_assignments']:,} | stores {issues['missing_stores']:,} | riders {issues['missing_riders']:,}")
        print(f"{label} discount above GMV | delivered {issues['excess_discounts']:,} | cancelled {issues['cancelled_excess']:,}")
        print(f"{label} refund checks | wrong sign {issues['refund_sign_issues']:,} | "
              f"nonzero discounts {issues['refund_discounts']:,} | nonzero fees {issues['refund_fees']:,}")
    print(f"Test deliveries with financial anomalies (including excess discounts) {tests['delivered_money_issues']:,}")
    print("Refund reconciliation PASS | all genuine deliveries | amounts in INR")
    print("Deliveries {delivered_before:,} -> {delivered_after:,} | unique IDs {unique_before:,} -> {unique_after:,}".format(**refunds))
    print("Refund events {refund_events:,} | linked {linked:,} | after 16 weeks {after_window:,}".format(**refunds))
    print("Invalid IDs {invalid_ids:,} | unmatched {unmatched:,} | ambiguous {ambiguous:,} | inconsistent {inconsistent:,}".format(**refunds))
    print("Full {full_refunds:,} | partial {partial_refunds:,} | none {no_refund:,} | multiple {multiple_refunds:,}".format(**refunds))
    print("Refunds above GMV {over_refunded:,} | negative net GMV {negative_net:,}".format(**refunds))
    print("Original GMV {original_gmv:,.2f} | refunds {total_refunds:,.2f} | net GMV {total_net_gmv:,.2f}".format(**refunds))
    for seconds, count in sorted((refunds["elapsed_distribution"] or {}).items()):
        print(f"Elapsed {timedelta(seconds=seconds)} | {count:,} refund events")
    print_analytics(*analytics)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
