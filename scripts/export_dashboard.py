"""Export two aggregate CSVs for the Streamlit dashboard's eight launch weeks."""

import csv
from io import StringIO
from itertools import product
from pathlib import Path

import duckdb

if __package__:
    from . import run_analysis as analysis
else:
    import run_analysis as analysis

SQL = analysis.ROOT / "sql" / "10_dashboard.sql"
OUT = analysis.REPORTS / "aggregates"
KEYS = ("city", "band", "week", "arm")
TOTALS = ("orders", "gmv", "margin", "on_time")
KPI = KEYS + TOTALS + ("buyers", "repeat_buyers")
DAILY = KEYS + ("week_start", "order_date") + TOTALS + ("idle_cost",)


def render(db, table, fields):
    rows = db.execute(f"SELECT * FROM {table} ORDER BY ALL")
    analysis.require(tuple(d[0] for d in rows.description) == fields, "Unexpected public fields")
    output = StringIO()
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(fields)
    writer.writerows(rows.fetchall())
    return output.getvalue()


def validate(db):
    keys = db.execute("SELECT city, band, week, arm FROM dashboard_kpis").fetchall()
    expected = set(product(analysis.PUBLIC_CITIES | {"All"}, ("All", "Day", "Night"),
                           range(9), ("All", "control", "free_delivery")))
    analysis.require(set(keys) == expected and len(keys) == len(expected), "Expected 405 unique KPI selections")
    invalid = db.execute("""
        SELECT count(*) FROM dashboard_daily
        WHERE city IS NULL OR city NOT IN ('Bengaluru','Mumbai','Gurugram','Hyderabad')
           OR band IS NULL OR band NOT IN ('Day','Night') OR arm IS NULL
           OR arm NOT IN ('control','free_delivery','Unassigned')
           OR week IS NULL OR week NOT BETWEEN 1 AND 8 OR order_date IS NULL
           OR week_start IS DISTINCT FROM date_trunc('week', order_date)::DATE
           OR week_start <> DATE '2026-09-28' + 7 * (week::INTEGER - 1)
           OR (arm = 'Unassigned' AND (orders <> 0 OR band <> 'Night'))
           OR (arm <> 'Unassigned' AND (orders < 2 OR idle_cost <> 0))
    """).fetchone()[0]
    analysis.require(not invalid, "Invalid or single-order public detail")
    bad = db.execute("""
        SELECT count(*) FROM (
          SELECT k.city, k.band, k.week, k.arm
          FROM dashboard_kpis k LEFT JOIN dashboard_daily d
            ON (k.city = 'All' OR k.city = d.city) AND (k.band = 'All' OR k.band = d.band)
           AND (k.week = 0 OR k.week = d.week) AND (k.arm = 'All' OR k.arm = d.arm)
          GROUP BY k.city, k.band, k.week, k.arm
          HAVING sum(d.orders) IS DISTINCT FROM min(k.orders)
              OR sum(d.gmv) IS DISTINCT FROM min(k.gmv)
              OR sum(d.margin - d.idle_cost) IS DISTINCT FROM min(k.margin)
              OR sum(d.on_time) IS DISTINCT FROM min(k.on_time)
              OR min(k.buyers) < 1 OR min(k.repeat_buyers) > min(k.buyers)
        )
    """).fetchone()[0]
    analysis.require(not bad, "Daily records disagree with KPI totals")
    summary = db.execute("""
        SELECT orders, gmv, margin, on_time, buyers FROM dashboard_kpis
        WHERE city='All' AND band='All' AND week=0 AND arm='All'
    """).fetchone()
    reference = db.execute("""
        SELECT p.orders, p.gmv, p.contribution_margin, o.on_time, o.buyers
        FROM analytics.profitability p CROSS JOIN (
          SELECT count(*) FILTER (WHERE is_on_time) AS on_time, count(DISTINCT customer_id) AS buyers
          FROM analytics.orders WHERE is_post_launch
        ) o WHERE p.breakdown='network' AND p.is_post_launch
    """).fetchone()
    analysis.require(summary == reference, "Dashboard disagrees with launch totals")


def export(database=analysis.DATABASE, output=OUT):
    with duckdb.connect(str(database), read_only=True) as db:
        db.execute(SQL.read_text(encoding="utf-8-sig"))
        validate(db)
        files = {name: render(db, name, fields) for name, fields in
                 [("dashboard_kpis", KPI), ("dashboard_daily", DAILY)]}
    for name, data in files.items():
        analysis.publish(Path(output) / (name + ".csv"), data)
        print(f"{name}.csv  {len(data.splitlines()) - 1:,} rows")


if __name__ == "__main__":
    export()
