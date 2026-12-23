"""Profile untouched CSV strings and write an aggregate-only Markdown report."""

from collections import Counter
import csv
import hashlib
import json
from pathlib import Path

import duckdb


ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw"
REPORT = ROOT / "reports" / "data_profile.md"
NUMERIC = {
    "cost_rider_by_hour": ("hour", "rider_cost_per_order"),
    "orders": ("gmv", "discount", "delivery_fee", "promised_minutes", "delivered_minutes"),
}
DATES = {"customers": "signup_date", "experiment_assignment": "assigned_at"}
EXCESS_DISCOUNT = ("coalesce(isfinite(gmv_value) AND isfinite(discount_value) "
                   "AND gmv_value > 0 AND discount_value > gmv_value, false)")


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def missing(expression):
    return f"({expression} IS NULL OR regexp_full_match({expression}, '\\s*'))"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def cell(value):
    if value is None:
        return "—"
    return str(value).replace("|", "\\|").replace("\n", "\\n").replace("\r", "\\r")


def prepare_order_values(con):
    con.execute("""CREATE TEMP VIEW order_values AS SELECT *,
        try_cast(gmv AS DOUBLE) AS gmv_value, try_cast(discount AS DOUBLE) AS discount_value,
        try_cast(delivery_fee AS DOUBLE) AS fee_value,
        try_cast(promised_minutes AS DOUBLE) AS promised_value,
        try_cast(delivered_minutes AS DOUBLE) AS delivered_value FROM orders""")


def candidate_parent_sql(identifier):
    parent = f"regexp_replace({identifier}, '-R$', '')"
    return f"CASE WHEN ends_with({identifier}, '-R') AND NOT {missing(parent)} THEN {parent} END"


def ist_timestamp_sql():
    return """CASE
        WHEN source_system = 'app' AND regexp_full_match(created_at, '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}')
            THEN try_strptime(created_at, '%Y-%m-%d %H:%M:%S')
        WHEN source_system = 'legacy_pos' AND regexp_full_match(created_at, '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
            THEN try_strptime(created_at, '%Y-%m-%dT%H:%M:%SZ') + INTERVAL '5 hours 30 minutes'
        END"""


def night_sql(timestamp):
    return f"cast({timestamp} AS TIME) < TIME '04:00:00'"


def since_launch_sql(timestamp):
    return f"{timestamp} >= TIMESTAMP '2026-09-28 00:00:00'"


def prepare_time_diagnostics(con):
    con.execute(f"CREATE TEMP VIEW order_times AS SELECT *, {ist_timestamp_sql()} AS ist_at FROM orders")
    con.execute(f"""CREATE TEMP TABLE repeated_times AS
        SELECT order_id, count(DISTINCT created_at) AS raw_versions, count(DISTINCT ist_at) AS instants,
            count(*) FILTER (WHERE ist_at IS NULL) AS invalid
        FROM order_times WHERE NOT {missing('order_id')} GROUP BY order_id HAVING count(*) > 1""")
    con.execute(f"""CREATE TEMP TABLE delivered_times AS
        SELECT order_id, min(ist_at) AS parent_at, count(DISTINCT ist_at) AS instants,
            count(*) FILTER (WHERE ist_at IS NULL) AS invalid
        FROM order_times WHERE status = 'DELIVERED' AND NOT {missing('order_id')} GROUP BY order_id""")
    con.execute(f"""CREATE TEMP TABLE refund_units AS
        SELECT 'Raw refund rows' AS basis, order_id, ist_at AS refund_at,
            CASE WHEN ist_at IS NULL THEN 'Unparseable refund time' END AS issue
        FROM order_times WHERE status = 'REFUNDED'
        UNION ALL
        SELECT 'Unique refund IDs', order_id, min(ist_at),
            CASE WHEN count(*) FILTER (WHERE ist_at IS NULL) > 0 THEN 'Unparseable refund time'
                 WHEN count(DISTINCT ist_at) > 1 THEN 'Conflicting refund times' END
        FROM order_times WHERE status = 'REFUNDED' AND NOT {missing('order_id')} GROUP BY order_id""")
    con.execute(f"""CREATE TEMP TABLE refund_time_links AS
        SELECT r.*, p.parent_at,
            CASE WHEN {missing('r.order_id')} THEN 'Missing refund ID'
                 WHEN {candidate_parent_sql('r.order_id')} IS NULL THEN 'Unsupported refund suffix'
                 WHEN p.order_id IS NULL THEN 'No delivered parent'
                 WHEN p.invalid > 0 THEN 'Unparseable parent time'
                 WHEN p.instants <> 1 THEN 'Conflicting parent times'
                 WHEN r.issue IS NOT NULL THEN r.issue ELSE 'Comparable' END AS outcome
        FROM refund_units r LEFT JOIN delivered_times p ON {candidate_parent_sql('r.order_id')} = p.order_id""")
    require(con.execute("SELECT count(*) FROM refund_time_links").fetchone()[0]
            == con.execute("SELECT count(*) FROM refund_units").fetchone()[0], "Temporal join inflated counts")


def prepare_duplicates(con, compared_columns):
    con.execute("""CREATE TEMP TABLE exact_groups AS
        SELECT *, count(*) AS copies FROM orders GROUP BY ALL""")
    distinct_fields = ", ".join(f"count(DISTINCT {quoted(column)}) AS {quoted(column + '_versions')}"
                                for column in compared_columns)
    con.execute(f"""CREATE TEMP TABLE id_groups AS SELECT order_id, count(*) AS rows,
        count(*) FILTER (WHERE status = 'DELIVERED') AS delivered,
        count(*) FILTER (WHERE status = 'REFUNDED') AS refunded,
        count(*) FILTER (WHERE status = 'CANCELLED') AS cancelled,
        {distinct_fields}
        FROM orders WHERE NOT {missing('order_id')} GROUP BY order_id""")
    return con.execute("""
        SELECT 'Exact duplicate groups (all columns equal)', count(*) FROM exact_groups WHERE copies > 1
        UNION ALL SELECT 'Rows in exact duplicate groups', coalesce(sum(copies), 0) FROM exact_groups WHERE copies > 1
        UNION ALL SELECT 'Exact duplicate excess rows', coalesce(sum(copies - 1), 0) FROM exact_groups
        UNION ALL SELECT 'Distinct nonblank order IDs', count(*) FROM id_groups
        UNION ALL SELECT 'Repeated nonblank order IDs', count(*) FROM id_groups WHERE rows > 1
        UNION ALL SELECT 'Rows with repeated nonblank order IDs', coalesce(sum(rows), 0) FROM id_groups WHERE rows > 1
        UNION ALL SELECT 'Excess rows over nonblank order IDs', coalesce(sum(rows - 1), 0) FROM id_groups
        UNION ALL SELECT 'Repeated IDs with conflicting statuses', count(*) FROM id_groups WHERE status_versions > 1
        UNION ALL SELECT 'Repeated IDs with differing financial values (raw GMV, discount, fee)', count(*)
            FROM id_groups WHERE gmv_versions > 1 OR discount_versions > 1 OR delivery_fee_versions > 1
        ORDER BY 1
    """).fetchall()


def build_report(raw_dir=RAW):
    files = sorted(raw_dir.iterdir())
    inputs = {path.name: fingerprint(path) for path in files if path.is_file()}
    csv_paths = sorted(raw_dir.glob("*.csv"))
    expected_tables = {"orders", "customers", "stores", "riders", "experiment_assignment", "cost_rider_by_hour"}
    require({path.stem for path in csv_paths} == expected_tables, "Unexpected CSV inventory")
    costs = json.loads((raw_dir / "cost_sheet.json").read_text(encoding="utf-8-sig"))
    documentation = (raw_dir / "questions.md").read_text(encoding="utf-8-sig")
    con = duckdb.connect(":memory:")
    con.execute("SET TimeZone = 'UTC'")
    lines = ["# Raw data profile", "",
             "Generated by `scripts/profile_data.py` from `data/raw/`. The profile describes raw data; "
             "no cleaned data or business outcomes are produced. Time-zone conversion is confined to explicitly labelled diagnostics.", "",
             "All source fields are loaded as VARCHAR, including identifiers, empty strings, city spellings "
             "and timestamps. Inferred types below are advisory, from a separate full-file DuckDB scan. "
             "Empty means zero-length; whitespace-only means nonempty text containing only whitespace. "
             "Distinct counts include empty and whitespace values but exclude SQL NULL. Numeric and date "
             "parsing is used only in diagnostic expressions. No individual records or identifier values are shown.", ""]
    findings_position = len(lines)

    def table(title, headers, rows):
        lines.extend([f"### {title}", "", "| " + " | ".join(headers) + " |",
                      "| " + " | ".join("---" for _ in headers) + " |"])
        lines.extend("| " + " | ".join(cell(v) for v in row) + " |" for row in rows)
        lines.append("")

    def query(title, headers, sql):
        rows = con.execute(sql).fetchall()
        table(title, headers, rows)
        return rows

    def scalar(sql):
        return con.execute(sql).fetchone()[0]

    inventory, profiles, numeric_ranges, date_ranges = [], {}, [], []
    order_ids, exact_orders, statuses = Counter(), Counter(), Counter()
    standard_counts = {}
    for path in csv_paths:
        name = path.stem
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            headers = next(reader)
            require(len(headers) == len(set(headers)), f"Repeated headers in {path.name}")
            positions = {column: index for index, column in enumerate(headers)}
            empty, whitespace = [0] * len(headers), [0] * len(headers)
            count = 0
            for row in reader:
                require(len(row) == len(headers), f"Inconsistent row width in {path.name}")
                count += 1
                for index, value in enumerate(row):
                    empty[index] += value == ""
                    whitespace[index] += bool(value) and value.isspace()
                if name == "orders":
                    order_ids[row[positions["order_id"]]] += 1
                    statuses[row[positions["status"]]] += 1
                    payload = json.dumps(row, ensure_ascii=False).encode("utf-8")
                    exact_orders[hashlib.sha256(payload).digest()] += 1
        standard_counts[name] = count
        # force_not_null preserves empty fields; automatic CSV typing is never applied to raw tables.
        con.execute(f"CREATE TABLE {quoted(name)} AS SELECT * FROM read_csv(?, "
                    "header=true, all_varchar=true, force_not_null=?)", [str(path), headers])
        require(scalar(f"SELECT count(*) FROM {quoted(name)}") == count, f"Row count mismatch: {name}")
        inferred = con.execute("DESCRIBE SELECT * FROM read_csv(?, header=true, sample_size=-1)",
                               [str(path)]).fetchall()
        require([r[0] for r in inferred] == headers, f"Header mismatch: {name}")
        inventory.append((path.name, count, len(headers)))
        profiles[name] = []
        for index, (column, inferred_type, *_) in enumerate(inferred):
            col = quoted(column)
            nulls, empties, blanks, distinct = con.execute(f"""
                SELECT count(*) FILTER (WHERE {col} IS NULL), count(*) FILTER (WHERE {col} = ''),
                       count(*) FILTER (WHERE {col} <> '' AND {missing(col)}), count(DISTINCT {col})
                FROM {quoted(name)}
            """).fetchone()
            require((nulls, empties, blanks) == (0, empty[index], whitespace[index]),
                    f"Raw string preservation failed: {name}.{column}")
            profiles[name].append((column, inferred_type, nulls, empties, blanks, distinct))
        for column in NUMERIC.get(name, ()):
            col = quoted(column)
            row = con.execute(f"""
                WITH values_to_check AS (SELECT {col} AS raw, try_cast({col} AS DOUBLE) AS value FROM {quoted(name)})
                SELECT count(*) FILTER (WHERE {missing('raw')}),
                       count(*) FILTER (WHERE NOT {missing('raw')} AND value IS NULL),
                       count(*) FILTER (WHERE value IS NOT NULL AND NOT isfinite(value)),
                       min(value) FILTER (WHERE isfinite(value)), max(value) FILTER (WHERE isfinite(value))
                FROM values_to_check
            """).fetchone()
            numeric_ranges.append((f"{name}.{column}", *row))
        if name in DATES:
            column = DATES[name]
            row = con.execute(f"""
                SELECT count(*) FILTER (WHERE {missing(quoted(column))}),
                       count(*) FILTER (WHERE NOT {missing(quoted(column))} AND parsed IS NULL),
                       min(cast(parsed AS DATE)), max(cast(parsed AS DATE))
                FROM (SELECT *, try_strptime({quoted(column)}, '%Y-%m-%d') AS parsed FROM {quoted(name)})
            """).fetchone()
            date_ranges.append((f"{name}.{column}", *row))

    lines.extend(["## Source definitions", ""])
    lines.extend(line for line in documentation.splitlines()
                 if line.startswith(("- **Night**", "- **Since launch**", "- Answer on", "- Costs")))
    lines.append("")
    table("Cost definitions (source values)", ["Parameter", "Value"], sorted(costs.items()))
    lines.extend(["These are source definitions, not calculated results. The dataset README describes "
                  "mixed UTC/IST timestamps and separate negative refund rows. Naive timestamp strings "
                  "do not independently prove their time zone.", "", "## File and column profiles", ""])
    table("CSV inventory", ["File", "Rows", "Columns"], inventory)
    for name, rows in profiles.items():
        table(name, ["Column", "Inferred type", "SQL NULL", "Empty", "Whitespace only", "Distinct raw values"], rows)
    table("Numeric ranges", ["Column", "Missing/blank", "Non-numeric", "Non-finite", "Finite minimum", "Finite maximum"], numeric_ranges)
    table("Date ranges", ["Column", "Missing/blank", "Unparseable nonblank", "Earliest date", "Latest date"], date_ranges)

    prepare_order_values(con)
    compared_columns = [row[0] for row in profiles["orders"] if row[0] != "order_id"]
    duplicate_rows = prepare_duplicates(con, compared_columns)
    excess_discount = EXCESS_DISCOUNT

    lines.extend(["## Order observations", ""])
    status_rows = query("Order status", ["Status", "Rows"], "SELECT status, count(*) FROM orders GROUP BY status ORDER BY status")
    require(dict(status_rows) == dict(statuses), "Status totals mismatch")
    query("Source systems", ["Source", "Rows"], "SELECT source_system, count(*) FROM orders GROUP BY source_system ORDER BY source_system")
    query("Test flags by status", ["Status", "Raw test flag", "Rows"],
          "SELECT status, is_test, count(*) FROM orders GROUP BY ALL ORDER BY ALL")
    table("Duplicate definitions", ["Measure", "Count"], duplicate_rows)
    duplicate_metrics = dict(duplicate_rows)
    require(duplicate_metrics["Exact duplicate excess rows"] == sum(n - 1 for n in exact_orders.values()),
            "Exact duplicate excess mismatch")
    require(scalar("SELECT coalesce(sum(copies), 0) FROM exact_groups") == standard_counts["orders"],
            "Exact duplicate groups do not reconcile")
    nonblank_ids = {key: count for key, count in order_ids.items() if key.strip()}
    require(duplicate_metrics["Repeated nonblank order IDs"] == sum(n > 1 for n in nonblank_ids.values()),
            "Repeated order ID mismatch")
    require(duplicate_metrics["Excess rows over nonblank order IDs"] == sum(n - 1 for n in nonblank_ids.values()),
            "Order ID excess mismatch")
    query("Duplicates by status", ["Status", "Exact groups", "Rows in exact groups", "Exact excess", "Repeated (ID, status) groups", "(ID, status) excess"], f"""
        WITH exact AS (SELECT status, count(*) FILTER (WHERE copies > 1) AS groups,
            coalesce(sum(copies) FILTER (WHERE copies > 1), 0) AS rows, sum(copies - 1) AS excess
            FROM exact_groups GROUP BY status),
        repeated AS (SELECT status, count(*) FILTER (WHERE n > 1) AS groups, sum(n - 1) AS excess
            FROM (SELECT order_id, status, count(*) AS n FROM orders WHERE NOT {missing('order_id')}
                  GROUP BY order_id, status) GROUP BY status)
        SELECT exact.status, exact.groups, exact.rows, exact.excess, repeated.groups, repeated.excess
        FROM exact LEFT JOIN repeated USING (status) ORDER BY status
    """)
    exact_nonblank_excess, variant_excess = con.execute(f"""
        SELECT coalesce(sum(copies - 1), 0), count(*) - count(DISTINCT order_id)
        FROM exact_groups WHERE NOT {missing('order_id')}
    """).fetchone()
    repeated_excess = duplicate_metrics["Excess rows over nonblank order IDs"]
    exact_excess = duplicate_metrics["Exact duplicate excess rows"]
    status_conflicts = duplicate_metrics["Repeated IDs with conflicting statuses"]
    financial_conflicts = duplicate_metrics["Repeated IDs with differing financial values (raw GMV, discount, fee)"]
    require(repeated_excess == exact_nonblank_excess + variant_excess, "Duplicate excess decomposition mismatch")
    refund_ids, shared_refund_ids, refund_excess = con.execute("""
        SELECT count(*), count(*) FILTER (WHERE refunded < rows), coalesce(sum(refunded - 1), 0)
        FROM id_groups WHERE refunded > 0
    """).fetchone()
    lines.extend([f"Exact duplicate excess is {exact_excess:,} rows beyond one copy of each complete raw row. "
                  f"Repeated nonblank order-ID excess is {repeated_excess:,} rows beyond one row per raw ID: "
                  f"{exact_nonblank_excess:,} exact repetitions and {variant_excess:,} additional distinct raw versions. "
                  "These measures overlap and must not be added together or treated as approved deletion counts.", "",
                  f"There are {refund_ids:,} distinct nonblank refund identifiers; {shared_refund_ids:,} are also used "
                  f"by non-refund statuses. Repetitions within refund identifiers contribute {refund_excess:,} rows "
                  "to repeated-ID excess. Candidate parent/refund links are separate from raw-ID repetition.", ""])
    difference_counts = con.execute("SELECT " + ", ".join(
        f"count(*) FILTER (WHERE {quoted(column + '_versions')} > 1)" for column in compared_columns
    ) + " FROM id_groups").fetchone()
    differences = list(zip(compared_columns, difference_counts))
    table("Field differences within repeated order IDs", ["Column", "Repeated IDs with differing raw values"], differences)
    differing_fields = ", ".join(f"{column} ({count:,} IDs)" for column, count in differences if count) or "none"
    lines.extend([f"Repeated raw IDs with conflicting statuses: {status_conflicts:,}; with differing financial "
                  f"values (GMV, discount or delivery fee): {financial_conflicts:,}. These checks compare unchanged "
                  f"strings, so formatting differences would also be flagged. Observed differing fields: {differing_fields}.", ""])
    cities = con.execute("SELECT city, length(city), count(*) FROM orders GROUP BY ALL ORDER BY ALL").fetchall()
    table("Raw order city spellings", ["Raw spelling (JSON quoted)", "Characters", "Rows"],
          [(f"`{json.dumps(city, ensure_ascii=False)}`", length, count) for city, length, count in cities])

    timestamp_rows = query("Timestamp formats and source systems", ["Source", "Raw format (digits replaced by 9)", "UTC indicator", "Rows", "Unparseable", "Earliest written date", "Latest written date"], """
        WITH parsed AS (SELECT source_system, created_at,
            regexp_replace(created_at, '[0-9]', '9', 'g') AS shape,
            CASE WHEN regexp_matches(created_at, '[zZ]$|[+-]00:?00$') THEN 'Explicit UTC'
                 WHEN regexp_matches(created_at, '[+-][0-9]{2}:?[0-9]{2}$') THEN 'Other offset'
                 ELSE 'No explicit offset' END AS zone,
            try_strptime(created_at, ['%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%SZ']) AS parsed_date
            FROM orders)
        SELECT source_system, shape, zone, count(*), count(*) FILTER (WHERE parsed_date IS NULL),
               min(cast(parsed_date AS DATE)), max(cast(parsed_date AS DATE))
        FROM parsed GROUP BY source_system, shape, zone ORDER BY source_system, shape, zone
    """)
    lines.extend(["Date bounds above use the calendar date as written, without conversion to IST. "
                  "Parsing checks the supported timestamp formats; other formats would be flagged for review. "
                  "An inferred TIMESTAMP WITH TIME ZONE does not make mixed raw timestamps safe to normalize automatically.", ""])
    query("Delivery and promotion missingness", ["Status", "Rows", "Missing delivered minutes", "Missing promo code", "Positive discount without promo", "Promo with zero discount"], f"""
        SELECT status, count(*), count(*) FILTER (WHERE {missing('delivered_minutes')}),
            count(*) FILTER (WHERE {missing('promo_code')}),
            count(*) FILTER (WHERE {missing('promo_code')} AND isfinite(discount_value) AND discount_value > 0),
            count(*) FILTER (WHERE NOT {missing('promo_code')} AND discount_value = 0)
        FROM order_values GROUP BY status ORDER BY status
    """)
    sign_rows = query("GMV signs by status", ["Status", "Negative", "Zero", "Positive", "Missing/invalid/non-finite"], """
        SELECT status, count(*) FILTER (WHERE isfinite(gmv_value) AND gmv_value < 0),
            count(*) FILTER (WHERE gmv_value = 0), count(*) FILTER (WHERE isfinite(gmv_value) AND gmv_value > 0),
            count(*) FILTER (WHERE gmv_value IS NULL OR NOT isfinite(gmv_value))
        FROM order_values GROUP BY status ORDER BY status
    """)
    require(sum(sum(row[1:]) for row in sign_rows) == standard_counts["orders"], "GMV categories do not reconcile")
    query("Discount patterns", ["Status", "Promo present", "Discount sign", "Rows", "Minimum discount", "Maximum discount"], f"""
        SELECT status, NOT {missing('promo_code')} AS promo_present,
            CASE WHEN discount_value IS NULL OR NOT isfinite(discount_value) THEN 'Missing/invalid'
                 WHEN discount_value < 0 THEN 'Negative' WHEN discount_value = 0 THEN 'Zero' ELSE 'Positive' END AS sign,
            count(*), min(discount_value) FILTER (WHERE isfinite(discount_value)),
            max(discount_value) FILTER (WHERE isfinite(discount_value))
        FROM order_values GROUP BY ALL ORDER BY status, promo_present, sign
    """)
    discount_rows = query("Discount above positive GMV by status and test flag",
                          ["Status", "Raw is_test", "Affected raw rows", "Distinct nonblank order IDs"], f"""
        SELECT status, is_test, count(*) FILTER (WHERE {excess_discount}),
            count(DISTINCT order_id) FILTER (WHERE {excess_discount} AND NOT {missing('order_id')})
        FROM order_values GROUP BY status, is_test ORDER BY status, is_test
    """)
    discount_count, discount_ids = con.execute(f"""
        SELECT count(*), count(DISTINCT order_id) FILTER (WHERE NOT {missing('order_id')})
        FROM order_values WHERE {excess_discount}
    """).fetchone()
    require(sum(row[2] for row in discount_rows) == discount_count, "Discount breakdown does not reconcile")
    discount_by_flag = {flag: sum(row[2] for row in discount_rows if row[1] == flag) for flag in ("True", "False")}
    unknown_test_flag = discount_count - sum(discount_by_flag.values())
    discount_finding = (f"Discount exceeds positive GMV in {discount_count:,} raw rows across {discount_ids:,} "
                        f"distinct nonblank order IDs: {discount_by_flag['True']:,} test rows, "
                        f"{discount_by_flag['False']:,} non-test rows and {unknown_test_flag:,} rows with other or missing test flags.")
    lines.extend([discount_finding, "",
                  "Both GMV and discount must parse to finite numbers to enter the anomaly comparison. "
                  "Missing, non-numeric and non-finite values are reported separately below and in the numeric ranges.", "",
                  "Test/non-test means the exact raw flag True/False. Zero-count rows retain observed status/flag "
                  "combinations. Distinct IDs are counted separately within each group; the overall count is "
                  "computed directly, since group counts need not be additive.", ""])
    query("Invalid discount comparison inputs", ["Status", "Raw is_test", "Invalid or missing GMV", "Invalid or missing discount", "Rows excluded"], """
        SELECT status, is_test,
            count(*) FILTER (WHERE NOT coalesce(isfinite(gmv_value), false)),
            count(*) FILTER (WHERE NOT coalesce(isfinite(discount_value), false)),
            count(*) FILTER (WHERE NOT coalesce(isfinite(gmv_value) AND isfinite(discount_value), false))
        FROM order_values GROUP BY status, is_test ORDER BY status, is_test
    """)

    lines.extend(["## Refund linkage", "",
                  "Refunds are identified by raw status REFUNDED; negative GMV is checked separately. "
                  "Exact linkage uses unchanged, nonblank order IDs. A separate suffix-removal hypothesis is "
                  "tested below using a derived key, without replacing the original identifier. Delivered "
                  "rows are grouped only for diagnostic joins; no source rows are changed.", ""])
    query("Refund identification", ["Measure", "Rows"], f"""
        SELECT 'REFUNDED rows', count(*) FROM orders WHERE status = 'REFUNDED'
        UNION ALL SELECT 'REFUNDED with nonnegative, missing or non-finite GMV', count(*) FROM order_values
            WHERE status = 'REFUNDED' AND (gmv_value IS NULL OR NOT isfinite(gmv_value) OR gmv_value >= 0)
        UNION ALL SELECT 'Negative GMV outside REFUNDED', count(*) FROM order_values WHERE status <> 'REFUNDED' AND gmv_value < 0
        UNION ALL SELECT 'REFUNDED with blank order ID', count(*) FROM orders WHERE status = 'REFUNDED' AND {missing('order_id')}
        ORDER BY 1
    """)
    refund_links = query("Refund links to delivered rows", ["Delivered raw rows sharing ID", "Refund IDs", "Refund rows"], """
        SELECT CASE WHEN delivered = 0 THEN 'None' WHEN delivered = 1 THEN 'One' ELSE 'Multiple' END AS links,
            count(*), sum(refunded) FROM id_groups WHERE refunded > 0 GROUP BY links ORDER BY links
    """)
    query("Refund ID patterns", ["Measure", "IDs"], """
        SELECT 'IDs with multiple refund rows', count(*) FROM id_groups WHERE refunded > 1
        UNION ALL SELECT 'Refund IDs also linked to CANCELLED', count(*) FROM id_groups WHERE refunded > 0 AND cancelled > 0
        UNION ALL SELECT 'IDs with multiple statuses', count(*) FROM id_groups WHERE status_versions > 1
        ORDER BY 1
    """)
    query("Refund identifier suffixes", ["Trailing letter suffix", "Refund rows"], """
        SELECT regexp_extract(order_id, '(-[A-Za-z]+)$', 1), count(*)
        FROM orders WHERE status = 'REFUNDED' GROUP BY 1 ORDER BY 1
    """)
    con.execute(f"""CREATE TEMP VIEW refund_candidates AS SELECT *,
        {candidate_parent_sql('order_id')} AS candidate_order_id
        FROM order_values WHERE status = 'REFUNDED'""")
    con.execute("""CREATE TEMP VIEW delivered_links AS
        SELECT order_id, count(*) AS versions, min(customer_id) AS customer_id, min(store_id) AS store_id,
            min(rider_id) AS rider_id, min(city) AS city, min(created_at) AS created_at,
            count(DISTINCT customer_id) AS customer_id_versions, count(DISTINCT store_id) AS store_id_versions,
            count(DISTINCT rider_id) AS rider_id_versions, count(DISTINCT city) AS city_versions,
            count(DISTINCT created_at) AS created_at_versions, count(DISTINCT gmv) AS amount_versions,
            min(try_cast(gmv AS DOUBLE)) AS gmv
        FROM exact_groups WHERE status = 'DELIVERED' GROUP BY order_id""")
    lines.extend(["Candidate linkage removes only the observed terminal `-R` suffix; other suffixes are not linked. "
                  "This is a profiling hypothesis suggested by the observed suffix, not an approved cleaning "
                  "rule. Exact matches and candidate matches must not be conflated.", ""])
    candidate_links = query("Candidate refund links", ["Distinct delivered versions sharing candidate ID", "Refund rows"], """
        SELECT CASE WHEN d.order_id IS NULL THEN 'None' WHEN d.versions = 1 THEN 'One' ELSE 'Multiple' END AS matches,
            count(*) FROM refund_candidates r LEFT JOIN delivered_links d ON r.candidate_order_id = d.order_id
        GROUP BY matches ORDER BY matches
    """)
    require(sum(row[1] for row in candidate_links) == statuses.get("REFUNDED", 0), "Candidate refund links do not reconcile")
    query("Candidate refund amount checks", ["Outcome", "Refund rows"], f"""
        SELECT CASE WHEN {missing('r.order_id')} THEN 'Blank order ID'
            WHEN d.order_id IS NULL THEN 'No delivered match'
            WHEN d.amount_versions > 1 THEN 'Conflicting delivered GMV values; unresolved'
            WHEN r.gmv_value IS NULL OR NOT isfinite(r.gmv_value) OR d.gmv IS NULL OR NOT isfinite(d.gmv)
                THEN 'Invalid amount; unresolved'
            WHEN r.gmv_value >= 0 THEN 'Nonnegative refund GMV'
            WHEN abs(r.gmv_value) > d.gmv THEN 'Refund magnitude exceeds delivered GMV'
            WHEN abs(r.gmv_value) = d.gmv THEN 'Full amount reversal'
            ELSE 'Partial amount reversal' END AS outcome, count(*)
        FROM refund_candidates r LEFT JOIN delivered_links d ON r.candidate_order_id = d.order_id
        GROUP BY outcome ORDER BY outcome
    """)
    attribute_rows = []
    for column in ("customer_id", "store_id", "rider_id", "city", "created_at"):
        row = con.execute(f"""SELECT count(*) FILTER (WHERE d.{column}_versions = 1),
            count(*) FILTER (WHERE d.{column}_versions = 1 AND r.{column} IS DISTINCT FROM d.{column}),
            count(*) FILTER (WHERE d.{column}_versions > 1)
            FROM refund_candidates r JOIN delivered_links d ON r.candidate_order_id = d.order_id""").fetchone()
        attribute_rows.append((column, *row))
    table("Candidate refund attribute comparison", ["Attribute", "Refund rows with unambiguous parent attribute", "Exact-string mismatches", "Ambiguous parent attribute"], attribute_rows)
    lines.extend(["Amount checks require a single raw parent GMV value across candidate delivered versions. "
                  "Attribute checks compare only attributes constant across those versions; ambiguity is "
                  "reported separately. Counts include duplicate refund rows. Refund timestamps may represent "
                  "refund events rather than order placement; their differences need semantic review.", ""])

    lines.extend(["## Timestamp diagnostics (conditional on source semantics)", "",
                  "Assumption: unmarked app timestamps represent IST; Z-marked legacy_pos timestamps represent UTC. "
                  "Diagnostic expressions convert supported timestamps to IST without changing their raw strings. "
                  "Other sources, formats and invalid dates remain unresolved. Night means 00:00 <= time < 04:00 IST; "
                  "launch starts at 2026-09-28 00:00 IST, inclusive.", "",
                  "A unique refund event is represented here by a distinct nonblank raw refund ID, not a distinct "
                  "full row. Conflicting or unparseable event timestamps are excluded from unique-event comparisons "
                  "and counted in coverage. Raw-row comparisons retain duplicate refund rows. Parent times must agree "
                  "across all delivered versions; one grouped parent per ID prevents join multiplication. "
                  "These are timestamp attribution diagnostics, not cleaned order totals or business outcomes.", ""])
    prepare_time_diagnostics(con)
    time_counts = con.execute("""SELECT count(*),
        count(*) FILTER (WHERE raw_versions > 1),
        count(*) FILTER (WHERE raw_versions > 1 AND invalid = 0 AND instants = 1),
        count(*) FILTER (WHERE raw_versions > 1 AND invalid = 0 AND instants > 1),
        count(*) FILTER (WHERE raw_versions > 1 AND invalid > 0),
        count(*) FILTER (WHERE invalid = 0 AND instants > 1)
        FROM repeated_times""").fetchone()
    require(time_counts[1] == sum(time_counts[2:5]), "Timestamp representation categories do not reconcile")
    table("Repeated-ID timestamp interpretation", ["Measure", "IDs"], zip([
        "Repeated nonblank raw IDs", "IDs with different raw timestamps",
        "Different raw timestamps resolving to one IST instant", "Different raw timestamps with remaining instant conflicts",
        "Different raw timestamps unresolved due to parsing/source", "All repeated IDs with fully parsed instant conflicts",
    ], time_counts))
    query("Temporal parsing coverage", ["Status", "Raw rows", "Unresolved timestamps"], """
        SELECT status, count(*), count(*) FILTER (WHERE ist_at IS NULL)
        FROM order_times GROUP BY status ORDER BY status
    """)
    temporal_coverage = query("Refund temporal linkage coverage", ["Counting unit", "Outcome", "Count"], """
        SELECT basis, outcome, count(*) FROM refund_time_links GROUP BY basis, outcome ORDER BY basis, outcome
    """)
    for basis, expected in (("Raw refund rows", statuses.get("REFUNDED", 0)), ("Unique refund IDs", refund_ids)):
        require(sum(row[2] for row in temporal_coverage if row[0] == basis) == expected,
                "Refund temporal coverage does not reconcile")
    query("Refund minus original-order time distribution", ["Counting unit", "Elapsed seconds", "Count"], """
        SELECT basis, date_diff('second', parent_at, refund_at) AS elapsed_seconds, count(*)
        FROM refund_time_links WHERE outcome = 'Comparable' GROUP BY ALL ORDER BY basis, elapsed_seconds
    """)
    classification = query("Classification changes when using refund-event time", [
        "Counting unit", "Comparable count", "Day/night changed", "Launch period changed", "Both changed",
    ], f"""SELECT basis, count(*),
        count(*) FILTER (WHERE ({night_sql('parent_at')}) <> ({night_sql('refund_at')})),
        count(*) FILTER (WHERE ({since_launch_sql('parent_at')}) <> ({since_launch_sql('refund_at')})),
        count(*) FILTER (WHERE ({night_sql('parent_at')}) <> ({night_sql('refund_at')})
            AND ({since_launch_sql('parent_at')}) <> ({since_launch_sql('refund_at')}))
        FROM refund_time_links WHERE outcome = 'Comparable' GROUP BY basis ORDER BY basis
    """)
    for title, expression, yes, no in (("Day/night transitions", night_sql, "Night", "Day"),
                                       ("Launch-period transitions", since_launch_sql, "Since launch", "Before launch")):
        transitions = query(title, ["Counting unit", "Original-order classification", "Refund-event classification", "Count"], f"""
            SELECT basis, CASE WHEN {expression('parent_at')} THEN '{yes}' ELSE '{no}' END AS original,
                CASE WHEN {expression('refund_at')} THEN '{yes}' ELSE '{no}' END AS refund, count(*)
            FROM refund_time_links WHERE outcome = 'Comparable' GROUP BY ALL ORDER BY basis, original, refund
        """)
        require(sum(row[3] for row in transitions) == sum(row[1] for row in classification),
                "Temporal classification totals do not reconcile")

    lines.extend(["## Table relationships", ""])
    key_rows = []
    for name, key in (("customers", "customer_id"), ("stores", "store_id"), ("riders", "rider_id"),
                      ("experiment_assignment", "customer_id")):
        row = con.execute(f"""SELECT count(*), count(*) FILTER (WHERE {missing(key)}),
            count(DISTINCT {key}) FILTER (WHERE NOT {missing(key)}),
            (SELECT count(*) FROM (SELECT {key} FROM {name} WHERE NOT {missing(key)} GROUP BY {key} HAVING count(*) > 1)),
            count(*) FILTER (WHERE NOT {missing(key)}) - count(DISTINCT {key}) FILTER (WHERE NOT {missing(key)})
            FROM {name}""").fetchone()
        key_rows.append((name, key, *row))
    table("Dimension and assignment keys", ["Table", "Key", "Rows", "Missing key", "Distinct nonblank keys", "Repeated keys", "Excess rows"], key_rows)
    references = []
    for child, parent, key in (("orders", "customers", "customer_id"), ("orders", "stores", "store_id"),
                               ("orders", "riders", "rider_id"), ("orders", "experiment_assignment", "customer_id"),
                               ("customers", "experiment_assignment", "customer_id"),
                               ("experiment_assignment", "customers", "customer_id")):
        row = con.execute(f"""SELECT count(*) FILTER (WHERE {missing('c.' + key)}),
            count(*) FILTER (WHERE NOT {missing('c.' + key)} AND NOT EXISTS
                (SELECT 1 FROM {parent} p WHERE p.{key} = c.{key})),
            count(DISTINCT c.{key}) FILTER (WHERE NOT {missing('c.' + key)} AND NOT EXISTS
                (SELECT 1 FROM {parent} p WHERE p.{key} = c.{key})) FROM {child} c""").fetchone()
        references.append((f"{child} -> {parent}", key, *row))
    table("Exact reference coverage", ["Relationship", "Key", "Blank reference rows", "Unmatched nonblank rows", "Unmatched distinct keys"], references)
    missing_customers = query("Missing customer references by test flag", ["Status", "Raw test flag", "Order rows"], f"""
        SELECT status, is_test, count(*) FROM orders o WHERE NOT {missing('o.customer_id')}
        AND NOT EXISTS (SELECT 1 FROM customers c WHERE c.customer_id = o.customer_id)
        GROUP BY status, is_test ORDER BY status, is_test
    """)
    query("Experiment group sizes and raw-order coverage", ["Group", "Assignment rows", "Distinct nonblank customers", "Customers with raw orders", "Customers without raw orders"], f"""
        SELECT experiment_group, count(*), count(DISTINCT customer_id) FILTER (WHERE NOT {missing('customer_id')}),
            count(DISTINCT customer_id) FILTER (WHERE NOT {missing('customer_id')} AND EXISTS
                (SELECT 1 FROM orders o WHERE o.customer_id = a.customer_id)),
            count(DISTINCT customer_id) FILTER (WHERE NOT {missing('customer_id')} AND NOT EXISTS
                (SELECT 1 FROM orders o WHERE o.customer_id = a.customer_id))
        FROM experiment_assignment a GROUP BY experiment_group ORDER BY experiment_group
    """)
    query("Assignment conflicts", ["Measure", "Count"], f"""
        SELECT 'Customers assigned to multiple groups', count(*) FROM
            (SELECT customer_id FROM experiment_assignment WHERE NOT {missing('customer_id')}
             GROUP BY customer_id HAVING count(DISTINCT experiment_group) > 1)
        UNION ALL SELECT 'Rows with missing experiment group', count(*) FROM experiment_assignment WHERE {missing('experiment_group')}
        ORDER BY 1
    """)
    con.execute("""CREATE TEMP VIEW store_links AS SELECT store_id, count(*) AS versions, min(city) AS city
        FROM (SELECT DISTINCT store_id, city FROM stores) GROUP BY store_id""")
    query("Order city versus store city", ["Outcome", "Order rows"], f"""
        SELECT CASE WHEN {missing('o.store_id')} THEN 'Blank store reference'
            WHEN s.store_id IS NULL THEN 'Unmatched store reference'
            WHEN s.versions > 1 THEN 'Ambiguous store city'
            WHEN o.city = s.city THEN 'Exact city match'
            WHEN lower(trim(o.city)) = lower(trim(s.city)) THEN 'Matches only after case/space comparison'
            ELSE 'Other spelling or city mismatch' END AS outcome, count(*)
        FROM orders o LEFT JOIN store_links s ON o.store_id = s.store_id
        GROUP BY outcome ORDER BY outcome
    """)
    city_pairs = con.execute("""SELECT o.city, s.city, count(*) FROM orders o JOIN store_links s USING (store_id)
        WHERE s.versions = 1 AND o.city <> s.city GROUP BY o.city, s.city ORDER BY o.city, s.city""").fetchall()
    table("Nonmatching city spellings by linked store", ["Raw order city (JSON quoted)", "Store city (JSON quoted)", "Rows"],
          [(f"`{json.dumps(a)}`", f"`{json.dumps(b)}`", count) for a, b, count in city_pairs])
    lines.extend(["Case/space comparison and city pairs are diagnostics only; no spelling map is applied.", ""])
    query("Store night flags by city", ["City", "Raw night-enabled flag", "Store rows", "Distinct stores"], """
        SELECT city, night_enabled, count(*), count(DISTINCT store_id)
        FROM stores GROUP BY city, night_enabled ORDER BY city, night_enabled
    """)
    con.execute("""CREATE TEMP VIEW rider_cost_values AS SELECT *, try_cast(hour AS DOUBLE) AS hour_value,
        try_cast(rider_cost_per_order AS DOUBLE) AS cost_value FROM cost_rider_by_hour""")
    coverage = query("Rider cost coverage", ["Hour", "Cost rows", "Finite minimum cost", "Finite maximum cost"], """
        SELECT h.hour, count(c.hour), min(cost_value) FILTER (WHERE isfinite(cost_value)),
            max(cost_value) FILTER (WHERE isfinite(cost_value))
        FROM range(24) h(hour) LEFT JOIN rider_cost_values c ON c.hour_value = h.hour
        GROUP BY h.hour ORDER BY h.hour
    """)
    query("Rider cost issues", ["Measure", "Count"], """
        SELECT 'Invalid hours (missing, nonnumeric, noninteger or outside 0-23)', count(*) FROM rider_cost_values
            WHERE hour_value IS NULL OR NOT isfinite(hour_value) OR hour_value <> floor(hour_value) OR hour_value NOT BETWEEN 0 AND 23
        UNION ALL SELECT 'Missing, nonnumeric, non-finite or negative rider costs', count(*) FROM rider_cost_values
            WHERE cost_value IS NULL OR NOT isfinite(cost_value) OR cost_value < 0
        ORDER BY 1
    """)
    require(sum(row[1] for row in coverage) == scalar("SELECT count(*) FROM rider_cost_values WHERE hour_value BETWEEN 0 AND 23 AND hour_value = floor(hour_value)"),
            "Hourly cost coverage does not reconcile")

    lines.extend(["## Potential issues requiring review", "",
                  "The checks below are screening rules, not automatic exclusions. Negative refund GMV is "
                  "expected under the source definitions. Missing delivery durations on non-delivered rows "
                  "and absent promo codes can be legitimate. No arbitrary maximum price or delivery-time "
                  "threshold is imposed; numeric ranges above support later review.", ""])
    checks = {
        "Non-refund GMV at or below zero": "status <> 'REFUNDED' AND gmv_value <= 0",
        "Negative discount": "discount_value < 0",
        "Discount exceeds positive GMV": excess_discount,
        "Negative delivery fee": "fee_value < 0",
        "Refund with nonzero discount or fee": "status = 'REFUNDED' AND (discount_value <> 0 OR fee_value <> 0)",
        "Nonpositive promised minutes": "promised_value <= 0",
        "Nonpositive delivered minutes": "delivered_value <= 0",
        "Delivered order missing delivery duration": f"status = 'DELIVERED' AND {missing('delivered_minutes')}",
        "Unknown or missing test flag": "is_test NOT IN ('True', 'False') OR is_test IS NULL",
        "Unknown or missing order status": "status NOT IN ('DELIVERED', 'CANCELLED', 'REFUNDED') OR status IS NULL",
    }
    issues = []
    status_names = sorted(statuses)
    for label, condition in checks.items():
        counts = dict(con.execute(f"SELECT status, count(*) FILTER (WHERE {condition}) FROM order_values GROUP BY status ORDER BY status").fetchall())
        if label == "Discount exceeds positive GMV":
            require(counts == {status: sum(row[2] for row in discount_rows if row[0] == status)
                               for status in status_names}, "Discount screening and breakdown disagree")
        issues.append((label, sum(counts.values()), *(counts[status] for status in status_names)))
    table("Screening counts (may overlap)", ["Check", "Total rows", *status_names], issues)
    lines.extend(["Repeated order IDs must be interpreted alongside refund links and exact duplicates. "
                  "The candidate refund suffix rule and city variants need approved mappings, and naive timestamp semantics need confirmation "
                  "before IST conversion. Delivery-fee effects, contribution margins and experiment outcomes "
                  "are outside this raw profile.", "", "## Reproducibility and validation", "",
                  "Run from the project root: `.venv\\Scripts\\python.exe scripts\\profile_data.py`.", "",
                  f"- DuckDB version: {duckdb.__version__}.",
                  "- Standard-library CSV scans independently validate every file's row count, field widths, "
                  "empty strings and whitespace-only counts against DuckDB.",
                  "- Independent order-ID counters and SHA-256 full-row fingerprints validate repeated IDs "
                  "and exact duplicate excess; status totals, GMV sign partitions and hourly coverage reconcile.",
                  "- Source file SHA-256 fingerprints are compared before and after profiling.",
                  "- Queries use explicit output ordering. The report contains no runtime timestamp, "
                  "absolute path, or individual identifier values.",
                  "- Synthetic tests: `.venv\\Scripts\\python.exe -B -m unittest discover -s tests -v`. "
                  "Set `ZIPPTO_PROFILE_INTEGRATION=1` to also run private-dataset reconciliation, "
                  "report reproducibility and identifier checks.", ""])
    lines[findings_position:findings_position] = ["## Key findings", "",
        f"- {standard_counts['orders']:,} raw order rows contain {exact_excess:,} exact duplicate excess rows "
        f"and {repeated_excess:,} repeated-ID excess rows (overlapping measures). Repeated IDs have "
        f"{status_conflicts:,} status conflicts and {financial_conflicts:,} financial-value conflicts.",
        "- " + discount_finding,
        f"- {sum(row[2] for row in missing_customers):,} rows reference missing customers; "
        f"{sum(row[2] for row in missing_customers if row[1] == 'True'):,} are marked as test orders.",
        f"- Orders contain {len(cities):,} raw city spellings and "
        f"{sum(row[3] for row in timestamp_rows if row[2] == 'Explicit UTC'):,} explicitly UTC-marked timestamps. "
        "City mapping and timestamp semantics require review.",
        f"- {statuses.get('REFUNDED', 0):,} refund rows use {refund_ids:,} distinct nonblank identifiers: "
        f"{sum(row[2] for row in refund_links if row[0] != 'None'):,} rows link directly to delivered raw IDs, "
        f"while {sum(row[1] for row in candidate_links if row[0] != 'None'):,} link under the suffix-removal hypothesis. "
        "The candidate linkage rule remains unapproved.",
        f"- Under the stated timezone assumption, {time_counts[2]:,} repeated-ID timestamp differences resolve "
        f"to one instant; {time_counts[3]:,} remain conflicting and {time_counts[4]:,} remain unresolved.", ""]
    require(inputs == {path.name: fingerprint(path) for path in raw_dir.iterdir() if path.is_file()},
            "Raw inputs changed during profiling")
    con.close()
    return "\n".join(lines)


def main():
    report = build_report()
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(report, encoding="utf-8", newline="\n")
    print("Validation passed. Wrote reports/data_profile.md.")


if __name__ == "__main__":
    main()
