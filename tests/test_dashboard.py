"""Synthetic dashboard checks, plus an opt-in audit of every buyer denominator."""

from collections import Counter, defaultdict
import csv
from decimal import Decimal
from itertools import product
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from scripts import export_dashboard as dashboard


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.db = duckdb.connect()
        self.addCleanup(self.db.close)
        self.db.execute("""
            CREATE SCHEMA analytics;
            CREATE TABLE analytics.orders AS
            SELECT order_id, customer_id, 'Mumbai' AS city, 'Night' AS hour_band, week AS launch_week,
                   arm AS experiment_group, dt AS order_date, dt AS week_start, true AS is_on_time,
                   100 AS gmv, week > 0 AS is_post_launch
            FROM (VALUES
                (1, 'buyer_a', 1, 'control', DATE '2026-09-28'),
                (2, 'buyer_a', 2, 'control', DATE '2026-10-05'),
                (3, 'buyer_b', 1, 'free_delivery', DATE '2026-09-28'),
                (4, 'buyer_b', 0, 'free_delivery', DATE '2026-09-21')
            ) x(order_id,customer_id,week,arm,dt);
            CREATE TABLE analytics.order_economics AS
                SELECT order_id, 10 AS contribution_margin FROM analytics.orders;
            CREATE TABLE analytics.store_nights AS
                SELECT 'Mumbai' AS city, 1 AS launch_week, DATE '2026-09-29' AS operating_date,
                       0 AS orders, 25 AS unallocated_cost;
        """)
        self.db.execute(dashboard.SQL.read_text(encoding="utf-8"))

    def test_cross_week_repeat_and_prelaunch_exclusion(self):
        rows = self.db.execute("""
            SELECT week, orders, buyers, repeat_buyers FROM dashboard_kpis
            WHERE city='All' AND arm='All' AND band='Night' ORDER BY week
        """).fetchall()
        self.assertEqual(rows, [(0, 3, 2, 1), (1, 2, 2, 0), (2, 1, 1, 0)])

    def test_idle_cost_is_charged_once_across_arms(self):
        rows = self.db.execute("""
            SELECT arm, margin FROM dashboard_kpis
            WHERE city='All' AND band='All' AND week=0 ORDER BY arm
        """).fetchall()
        self.assertEqual(rows, [('All', 5), ('control', 20), ('free_delivery', 10)])
        self.assertEqual(self.db.execute("SELECT sum(margin-idle_cost) FROM dashboard_daily").fetchone(), (5,))

    def test_public_schema_excludes_private_fields(self):
        data = dashboard.render(self.db, "dashboard_kpis", dashboard.KPI)
        self.assertNotIn("buyer_a", data)
        with self.assertRaises(dashboard.analysis.ValidationError):
            dashboard.render(self.db, "dashboard_base", dashboard.KPI)


@unittest.skipUnless(os.environ.get("ZIPPTO_DASHBOARD_INTEGRATION") == "1", "Local data required")
class DashboardIntegration(unittest.TestCase):
    def test_every_selection_against_independent_customer_counts(self):
        counts = defaultdict(Counter)
        with duckdb.connect(str(dashboard.analysis.DATABASE), read_only=True) as db:
            source = db.execute("""
                SELECT customer_id, city, hour_band, launch_week, experiment_group
                FROM analytics.orders WHERE is_post_launch
            """)
            while rows := source.fetchmany(10000):
                for buyer, city, band, week, arm in rows:
                    for key in product((city, "All"), (band, "All"), (week, 0), (arm, "All")):
                        counts[key][buyer] += 1
        with TemporaryDirectory() as folder:
            dashboard.export(output=folder)
            with (Path(folder) / "dashboard_kpis.csv").open(encoding="utf-8", newline="") as f:
                for r in csv.DictReader(f):
                    key = r["city"], r["band"], int(r["week"]), r["arm"]
                    buyers = counts.pop(key)
                    self.assertEqual(int(r["orders"]), sum(buyers.values()))
                    self.assertEqual(int(r["buyers"]), len(buyers))
                    self.assertEqual(int(r["repeat_buyers"]), sum(n >= 2 for n in buyers.values()))
                    if key == ("All", "Night", 0, "All"):
                        self.assertEqual((len(buyers), int(r["repeat_buyers"])), (8968, 7687))
                        self.assertEqual(round(Decimal(r["margin"]), 2), Decimal("-631513.43"))
            self.assertFalse(counts)
            for path in Path(folder).glob("*.csv"):
                self.assertEqual(path.read_bytes(), (dashboard.OUT / path.name).read_bytes())
