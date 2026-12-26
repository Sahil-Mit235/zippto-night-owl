"""Phase 3 checks. The private rebuild is opt-in and always uses a temporary database."""

from collections import Counter
import csv
from datetime import date
from decimal import Decimal
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

import duckdb

from scripts import run_analysis as analysis
from scripts import run_pipeline as pipeline


def read_reports(directory):
    return tuple((directory / name).read_text(encoding="utf-8")
                 for name in ("unit_economics.md", "business_answers.md"))


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db_path = self.root / "fixture.duckdb"
        self.sheet = {"gross_margin_on_goods": 0.25, "packaging_cost_per_order": 2,
                      "night_store_cost_per_store_per_night_inr": 10}
        users = ["PRIVATE_A", "PRIVATE_B", "PRIVATE_C", "PRIVATE_D", "PRIVATE_E"]
        groups = ["free_delivery", "control", "free_delivery", "control", "control"]
        # Three night deliveries share one store-night across the two experiment groups.
        first = ["PRIVATE_1", users[0], "PRIVATE_STORE", "PRIVATE_RIDER", "Mumbai", "2026-09-27T18:30:00Z",
                 "legacy_pos", "DELIVERED", "100", "10", "1", "", "15", "14", "False"]
        self.tables = {
            "customers": [[u, "Mumbai", "2026-07-01"] for u in users],
            "experiment_assignment": [[u, g, "2026-09-28"] for u, g in zip(users, groups)],
            "stores": [["PRIVATE_STORE", "Mumbai", "True"], ["PRIVATE_IDLE", "Hyderabad", "True"],
                       ["PRIVATE_DAY", "Mumbai", "False"]],
            "riders": [["PRIVATE_RIDER", "Mumbai"]],
            "cost_rider_by_hour": [[h, str(3 + h)] for h in range(24)],
            "orders": [
                first, first,
                ["PRIVATE_2", users[0], *first[2:5], "2026-09-28 01:00:00", "app", "DELIVERED",
                 "200", "0", "0", "", "15", "16", "False"],
                ["PRIVATE_3", users[1], *first[2:5], "2026-09-28 02:00:00", "app", "DELIVERED",
                 "300", "0", "5", "", "15", "8", "False"],
                ["PRIVATE_1-R", users[0], *first[2:5], "2026-09-28 06:00:00", "app", "REFUNDED",
                 "-20", "0", "0", "", "15", "", "False"],
                ["PRIVATE_2-R", users[0], *first[2:5], "2026-09-28 07:00:00", "app", "REFUNDED",
                 "-200", "0", "0", "", "15", "", "False"],
                ["PRIVATE_4", users[1], "PRIVATE_DAY", *first[3:5], "2026-09-28 10:00:00", "app",
                 "DELIVERED", "70", "0", "6", "", "10", "11", "False"],
                ["PRIVATE_5", users[0], *first[2:5], "2026-09-27 18:00:00", "app", "DELIVERED",
                 "40", "0", "2", "", "10", "9", "False"],
            ],
        }

    def build(self):
        for table, rows in self.tables.items():
            with (self.root / f"{table}.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(pipeline.TABLE_COLUMNS[table])
                writer.writerows(rows)
        pipeline.run_pipeline(self.root, self.db_path)
        (self.root / "cost_sheet.json").write_text(json.dumps(self.sheet), encoding="utf-8")
        return analysis.run_analysis(self.db_path, self.root, self.root)

    def query(self, sql):
        with duckdb.connect(str(self.db_path), read_only=True) as db:
            return db.execute(sql).fetchall()

    def test_cost_application_and_ist_hour(self):
        self.build()
        self.assertEqual(self.query("""
            SELECT order_hour, rider_cost, packaging_cost, net_revenue, variable_contribution, adjusted_revenue
            FROM analytics.order_economics WHERE order_id = 'PRIVATE_1'
        """), [(0, 3, 2, Decimal("23.50"), Decimal("18.50"), Decimal("18.50"))])
        self.assertEqual(self.query("""
            SELECT order_hour, rider_cost, allocated_night_cost FROM analytics.order_economics
            WHERE hour_band = 'Day' ORDER BY order_hour
        """), [(10, 13, 0), (18, 21, 0)])
        self.assertEqual(self.query("SELECT sum(packaging_cost) FROM analytics.order_economics"), [(10,)])

    def test_missing_duplicate_and_invalid_hourly_costs(self):
        rates = self.tables["cost_rider_by_hour"]
        for last in ([], [[22, "3"]], [[24, "3"]], [[23, "-1"]], [[23, "NaN"]], [[23, "1.0000001"]]):
            self.tables["cost_rider_by_hour"] = rates[:-1] + last
            with self.subTest(last=last), self.assertRaisesRegex(duckdb.Error, "rider rate"):
                self.build()

    def test_residuals_and_empty_store_nights(self):
        self.build()
        shares = self.query("""
            SELECT allocated_night_cost FROM analytics.order_economics WHERE hour_band='Night' ORDER BY order_id
        """)
        self.assertEqual(shares, [(Decimal("3.33333334"),), (Decimal("3.33333333"),), (Decimal("3.33333333"),)])
        self.assertEqual(self.query("""
            SELECT city, count(*), sum(orders), sum(unallocated_cost) FROM analytics.store_nights
            GROUP BY city ORDER BY city
        """), [("Hyderabad", 56, 0, 560), ("Mumbai", 56, 3, 550)])
        self.assertEqual(self.query("""
            SELECT count(*), sum(orders), sum(night_cost), sum(contribution_margin)
            FROM analytics.profitability WHERE breakdown='store_night'
        """), [(112, 3, 1120, Decimal("-984.50"))])
        self.assertEqual(self.query("SELECT count(*) FROM analytics.order_economics"), [(5,)])

    def test_network_city_margin_and_sensitivity(self):
        answers = self.build()
        self.assertEqual(self.query("""
            SELECT city, orders, night_cost, contribution_margin, adjusted_margin FROM analytics.profitability
            WHERE breakdown IN ('band', 'city_band') AND hour_band='Night' ORDER BY city NULLS LAST
        """), [("Hyderabad", 0, 560, -560, -560), ("Mumbai", 3, 560, Decimal("-424.50"), Decimal("-479.50")),
               (None, 3, 1120, Decimal("-984.50"), Decimal("-1039.50"))])
        self.assertAlmostEqual(dict(answers["Q06"][2])["Night"], -984.50 / 3)
        self.assertEqual(answers["Q07"][2], [("Mumbai", -141.5)])

    def test_mechanical_pricing_only_charges_waived_night_deliveries(self):
        # One waived night delivery is fully refunded. The other two already paid fees.
        next(row for row in self.tables["orders"] if row[0] == "PRIVATE_4")[10] = "0"
        self.build()
        text = read_reports(self.root)[0]
        self.assertIn("₹25.00 on night deliveries with a waived fee (1 in total)", text)
        self.assertIn("add **₹25.00**", text)
        self.assertIn("from -₹984.50 to **-₹959.50**", text)
        self.assertIn("does not estimate customer demand", text)
        self.assertEqual(self.query("""
            SELECT contribution_margin FROM analytics.profitability
            WHERE is_post_launch AND breakdown='band' AND hour_band='Night'
        """), [(Decimal("-984.50"),)])

    def test_break_even_and_nonpositive_contribution(self):
        self.build()
        sql = "SELECT city, required_orders, demand_gap FROM analytics.night_break_even ORDER BY city NULLS LAST"
        self.assertEqual(self.query(sql), [("Hyderabad", None, None), ("Mumbai", 13, 10), (None, 25, 22)])
        self.sheet["gross_margin_on_goods"] = 0
        self.build()
        self.assertTrue(all(target is None and gap is None for _, target, gap in self.query(sql)))
        self.assertIn("Undefined", read_reports(self.root)[0])

    def test_business_denominators_and_refunded_deliveries(self):
        results = {key: rows for key, (_, _, rows) in self.build().items()}
        self.assertEqual(results["Q01"], [(5,)])
        self.assertEqual(results["Q02"], [(1, "Mumbai", 450)])
        self.assertEqual(results["Q03"], [(75,)])
        self.assertEqual(dict(results["Q04"]), {"Day": 70, "Night": 200})
        self.assertAlmostEqual(dict(results["Q05"])["Night"], 200 / 3)
        self.assertEqual(results["Q08"], [(1, 2, 50)])
        self.assertAlmostEqual(dict(results["Q09"])["Night"], 100 * 220 / 600)
        self.assertEqual(results["Q10"], [(1,)])
        self.assertEqual(results["Q11"], [(2,)])
        free, control, lift = results["Q12"][0]
        self.assertEqual(free, 1)
        self.assertAlmostEqual(control, 1 / 3)
        self.assertAlmostEqual(lift, 200)

    def test_zero_control_rate(self):
        self.tables["orders"][3][1] = "PRIVATE_A"
        self.assertEqual(self.build()["Q12"][2], [(1.5, 0, None)])

    def test_phase_two_rebuild_rerun_and_privacy(self):
        first = self.build()
        reports = read_reports(self.root)
        self.assertNotIn("PRIVATE_", "".join(reports))
        self.assertNotIn(str(self.root), "".join(reports))
        self.assertEqual(first, self.build())
        self.assertEqual(reports, read_reports(self.root))
        self.tables["orders"][-2][8] = "90"
        self.assertEqual(dict(self.build()["Q04"][2])["Day"], 90)

    def test_failure_rolls_back_economics_and_keeps_reports(self):
        self.build()
        before = read_reports(self.root)
        self.sheet["packaging_cost_per_order"] = 77
        self.tables["cost_rider_by_hour"].pop()
        with self.assertRaisesRegex(duckdb.Error, "rider rate"):
            self.build()
        self.assertEqual(self.query("SELECT packaging FROM analytics.cost_parameters"), [(2,)])
        self.assertEqual(before, read_reports(self.root))


@unittest.skipUnless(os.environ.get("ZIPPTO_ANALYSIS_INTEGRATION") == "1", "Private analysis checks are opt-in")
class PrivateAnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        path = cls.root / "integration.duckdb"
        pipeline.run_pipeline(database=path)
        cls.answers = analysis.run_analysis(database=path, report_dir=cls.root)
        cls.db = duckdb.connect(str(path), read_only=True)
        cls.addClassCleanup(cls.db.close)

    def test_order_preservation_and_city_totals(self):
        projected = "order_id, gmv, discount, delivery_fee, net_gmv"
        differences = self.db.execute(f"""
            WITH source AS (SELECT {projected} FROM analytics.orders),
                 priced AS (SELECT {projected} FROM analytics.order_economics)
            SELECT count(*) FROM (
                (SELECT * FROM source EXCEPT ALL SELECT * FROM priced)
                UNION ALL (SELECT * FROM priced EXCEPT ALL SELECT * FROM source)
            )
        """).fetchone()[0]
        self.assertEqual(differences, 0)
        rows = self.db.execute("""
            SELECT breakdown, sum(orders), sum(contribution_margin), sum(night_cost)
            FROM analytics.profitability WHERE is_post_launch AND breakdown IN ('city', 'band', 'network')
            GROUP BY breakdown
        """).fetchall()
        self.assertEqual(len(rows), 3)
        self.assertEqual(len({r[1:] for r in rows}), 1)
        self.assertEqual(rows[0][1], self.db.execute("SELECT count(*) FROM analytics.orders WHERE is_post_launch").fetchone()[0])

    def test_independent_decimal_margin_and_calendar(self):
        raw = pipeline.RAW_DIR
        costs = json.loads((raw / "cost_sheet.json").read_text(encoding="utf-8"), parse_float=Decimal)
        with (raw / "cost_rider_by_hour.csv").open(encoding="utf-8-sig") as source:
            rates = {int(r["hour"]): Decimal(r["rider_cost_per_order"]) for r in csv.DictReader(source)}
        with (raw / "stores.csv").open(encoding="utf-8-sig") as source:
            stores = Counter(r["city"] for r in csv.DictReader(source) if r["night_enabled"] == "True")
        days = (date(2026, 11, 22) - date(2026, 9, 28)).days + 1
        fixed = {city: n * days * costs["night_store_cost_per_store_per_night_inr"] for city, n in stores.items()}
        margins = Counter()
        cursor = self.db.execute("""
            SELECT city, order_at_ist, gmv, discount, delivery_fee FROM analytics.orders
            WHERE order_at_ist >= TIMESTAMP '2026-09-28'
        """)
        while batch := cursor.fetchmany(10000):
            for city, placed, gmv, discount, fee in batch:
                gross = costs["gross_margin_on_goods"] * (gmv - discount) + fee
                margins[city] += gross - rates[placed.hour] - costs["packaging_cost_per_order"]
        for city, amount, margin in self.db.execute("""
            SELECT city, night_cost, contribution_margin FROM analytics.profitability
            WHERE breakdown='city' AND is_post_launch
        """).fetchall():
            self.assertEqual(amount, fixed.get(city, 0))
            self.assertEqual(margin, margins[city] - amount)
        self.assertEqual(self.db.execute("""
            SELECT night_cost, contribution_margin FROM analytics.profitability WHERE breakdown='network' AND is_post_launch
        """).fetchone(), (sum(fixed.values()), margins.total() - sum(fixed.values())))

    def test_public_reports_and_executable_queries(self):
        reports = read_reports(self.root)
        self.assertEqual(reports, read_reports(analysis.REPORTS))
        sql = re.findall(r"```sql\n(.*?)\n```", reports[1], re.S)
        self.assertEqual(len(sql), 12)
        for query, (_, original, rows) in zip(sql, self.answers.values(), strict=True):
            self.assertEqual(query, original)
            self.assertEqual(self.db.execute(query).fetchall(), rows)
        text = "\n".join(reports)
        self.assertNotRegex(text, r"(?i)[a-z]:[\\/]|/(home|tmp|users)/|password|secret|api[_ -]?key|[\w.+-]+@[\w.-]+\.\w+")
        tokens = set(re.findall(r"[\w-]+", text))
        for table, key in (("orders", "order_id"), ("orders", "customer_id"), ("customers", "customer_id"),
                           ("stores", "store_id"), ("riders", "rider_id")):
            cursor = self.db.execute(f"SELECT {key} FROM raw.{table}")
            while batch := cursor.fetchmany(10000):
                self.assertTrue(tokens.isdisjoint(row[0] for row in batch), "Identifier found in report")


if __name__ == "__main__":
    unittest.main()
