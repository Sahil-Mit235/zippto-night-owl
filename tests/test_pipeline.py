"""End-to-end tests with isolated databases and reports."""

import csv
from datetime import date, datetime
from decimal import Decimal
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

import duckdb

from scripts import run_pipeline as pipeline


def order(key="PRIVATE_ORDER", when="2026-09-28 00:00:00", **changes):
    row = dict(order_id=key, customer_id="PRIVATE_USER", store_id="PRIVATE_STORE",
               rider_id="PRIVATE_RIDER", city="Mumbai", created_at=when, source_system="app",
               status="DELIVERED", gmv="100.25", discount="0.00", delivery_fee="0.00",
               promo_code="", promised_minutes="10", delivered_minutes="10", is_test="False")
    return row | changes


def refund(parent, amount="-20.15", when="2026-09-28 06:00:00"):
    return parent | dict(order_id=parent["order_id"] + "-R", status="REFUNDED", gmv=amount,
                         created_at=when, source_system="app", delivered_minutes="",
                         promo_code="", delivery_fee="0", discount="0")


class PipelineTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = self.root / "test.duckdb"
        self.report = self.root / "reports" / "quality.md"
        self.tables = {
            "customers": [["PRIVATE_USER", "Mumbai", "2026-07-01"], ["PRIVATE_IDLE", "Mumbai", "2026-07-02"]],
            "experiment_assignment": [["PRIVATE_USER", "free_delivery", "2026-09-28"],
                                      ["PRIVATE_IDLE", "control", "2026-09-28"]],
            "stores": [["PRIVATE_STORE", "Mumbai", "True"]],
            "riders": [["PRIVATE_RIDER", "Mumbai"]],
            "cost_rider_by_hour": [[hour, "18.50"] for hour in range(24)],
        }

    def load(self, *orders, stages=pipeline.STAGES):
        columns = pipeline.TABLE_COLUMNS["orders"]
        self.tables["orders"] = [[row[name] for name in columns] for row in orders]
        for name, rows in self.tables.items():
            with (self.root / f"{name}.csv").open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(pipeline.TABLE_COLUMNS[name])
                writer.writerows(rows)
        return pipeline.run_pipeline(self.root, self.database, stages, report_path=self.report)

    def query(self, sql):
        with duckdb.connect(str(self.database), read_only=True) as db:
            return db.execute(sql).fetchall()

    def test_raw_strings_city_and_utc_rollover(self):
        original = order("00001", "2026-09-27T18:30:00Z", city=" Bombay ", source_system="legacy_pos", gmv="0100.20")
        self.load(original)
        self.assertEqual(self.query("SELECT * FROM raw.orders"), [tuple(original[k] for k in pipeline.TABLE_COLUMNS["orders"])])
        self.assertEqual(self.query("SELECT city, order_at_ist, is_post_launch, is_night FROM analytics.orders"),
                         [("Mumbai", datetime(2026, 9, 28), True, True)])

    def test_placement_calendar_and_delivery_boundaries(self):
        # IST placement, duration, night, study week, launch week, ISO weekday, delay
        cases = [
            ("2026-08-03 04:00:00", 10, False, 1, None, 1, 0),
            ("2026-09-27 23:59:59", 8, False, 8, None, 7, 0),
            ("2026-09-28 00:00:00", 13, True, 9, 1, 1, 3),
            ("2026-09-28 03:59:59", 10, True, 9, 1, 1, 0),
            ("2026-09-28 04:00:00", 10, False, 9, 1, 1, 0),
            ("2026-10-04 23:59:59", 10, False, 9, 1, 7, 0),
            ("2026-10-05 00:00:00", 10, True, 10, 2, 1, 0),
            ("2026-11-22 23:59:59", 10, False, 16, 8, 7, 0),
        ]
        self.load(*(order(str(i), t, delivered_minutes=str(minutes)) for i, (t, minutes, *_) in enumerate(cases)))
        rows = self.query("""
            SELECT is_night, hour_band, is_post_launch, week_number, launch_week, day_of_week,
                   is_weekend, is_on_time, delay_minutes, experiment_group FROM analytics.orders ORDER BY order_at_ist
        """)
        self.assertEqual(rows, [(night, "Night" if night else "Day", launch is not None, week, launch,
                                 day, day >= 6, delay == 0, delay, "free_delivery")
                                for _, _, night, week, launch, day, delay in cases])
        self.assertEqual(self.query("SELECT DISTINCT week_start FROM analytics.orders WHERE week_number=9"),
                         [(date(2026, 9, 28),)])

    def test_exact_and_representation_duplicates_with_refund_copies(self):
        first = order()
        other = order(when="2026-09-27T18:30:00Z", city="Bombay ", source_system="legacy_pos")
        summary = self.load(first, first, other, refund(first), refund(first))
        duplicates, _, impacts = summary[2]
        self.assertEqual(duplicates["Exact duplicate excess rows"], 2)
        self.assertEqual(duplicates["Additional representation-based duplicate excess"], 1)
        self.assertEqual(impacts["Excess non-test delivered GMV"], Decimal("200.50"))
        self.assertEqual(impacts["Excess refunded amount (positive magnitude)"], Decimal("20.15"))
        self.assertEqual(self.query("SELECT source_row_count, refund_count, net_gmv FROM analytics.orders"),
                         [(3, 1, Decimal("80.10"))])
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("| All repeated event IDs | 5 | 2 | 3 |", report)
        self.assertIn("| Exact copies | 4 | 2 | 2 |", report)
        self.assertIn("| Multiple raw versions | 3 | 1 | 1 |", report)
        self.assertIn("| Refund subset | 2 | 1 | 1 |", report)

    def test_overlapping_deliveries_across_midnight_and_touching_endpoints(self):
        self.tables["stores"].append(["PRIVATE_OTHER", "Mumbai", "True"])
        self.tables["customers"][0][2] = "2026-09-27"
        # A overlaps B and C across midnight. E starts exactly as A ends.
        # D touches the ends of B, C and E without overlapping any of them.
        self.load(order("A", "2026-09-27 23:55:00", delivered_minutes="8"),
                  order("B", delivered_minutes="5"),
                  order("C", customer_id="PRIVATE_IDLE", store_id="PRIVATE_OTHER", delivered_minutes="5"),
                  order("E", "2026-09-28 00:03:00", delivered_minutes="2"),
                  order("D", "2026-09-28 00:05:00"),
                  order("F", "2026-09-28 20:00:00"))
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("| Same rider | 5 | 4 | 3 | 1 | 1 |", report)
        self.assertIn("| Same customer | 2 | 3 | 0 | 0 | 0 |", report)
        self.assertIn("on the same IST date | 1 |", report)
        self.assertIn("Orders before the registration date | 0 |", report)
        self.assertIn("Orders on the registration date | 1 |", report)
        self.assertIn("04:00 to 05:00 IST | 0 |", report)
        self.assertIn("05:00 to 06:00 IST | 0 |", report)

    def test_delivery_before_registration_fails_before_reporting(self):
        self.tables["customers"][0][2] = "2026-09-28"
        with self.assertRaisesRegex(pipeline.ValidationError, "invalid_mappings"):
            self.load(order(when="2026-09-27 23:55:00"))
        self.assertFalse(self.report.exists())

    def test_refund_excess_uses_strict_thresholds_and_placement_period(self):
        rows = []
        for key, when, fee, amount in [
            ("before", "2026-09-27 23:45:00", "5", "-86"),
            ("checkout", "2026-09-28 00:01:00", "5", "-85"),
            ("goods", "2026-09-28 00:02:00", "5", "-80"),
            ("full", "2026-09-28 00:03:00", "0", "-100"),
        ]:
            parent = order(key, when, gmv="100", discount="20", delivery_fee=fee)
            rows.extend([parent, refund(parent, amount)])
        self.load(*rows)
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("| All weeks | 3 | 31.00 | 2 | 21.00 |", report)
        self.assertIn("| Since launch | 2 | 25.00 | 1 | 20.00 |", report)
        self.assertIn("Refund delays ranged", report)

    def test_promotion_rounding_and_uniform_refund_delay(self):
        first = order("first", gmv="100.30", promo_code="NIGHT15", discount="15.04")
        self.load(first, first, refund(first),
                  order("second", gmv="600", promo_code="SAVE15", discount="75"),
                  order("third", gmv="100", promo_code="PRIVATE_CODE", discount="10"),
                  order("excluded", is_test="True", promo_code="SAVE15"),
                  order("blank"))
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("| NIGHT15 | 1 | 0 | 1 | 0.01 |", report)
        self.assertIn("| SAVE15 | 1 | 0 | 0 | 0.00 |", report)
        self.assertIn("| Total | 3 | 1 | 2 | 5.01 |", report)
        self.assertNotIn("PRIVATE_CODE", report)
        self.assertIn("same delay from placement (6:00:00", report)

    def test_conflicting_duplicates_and_blank_keys_are_rejected(self):
        for change in ({"gmv": "91"}, {"status": "CANCELLED"}, {"customer_id": "PRIVATE_IDLE"}):
            with self.subTest(change=change), self.assertRaisesRegex(duckdb.Error, "Conflicting business"):
                self.load(order(), order(**change))
        with self.assertRaisesRegex(duckdb.Error, "nonblank"):
            self.load(order("  "))

    def test_test_events_cancellations_and_missing_references(self):
        test = order("test", customer_id="UNKNOWN", is_test="True", discount="999.00")
        cancelled = order("cancel", status="CANCELLED", delivered_minutes="")
        summary = self.load(order(), cancelled, test, test)
        self.assertEqual(self.query("SELECT status FROM staging.test_events"), [("DELIVERED",)])
        self.assertEqual(self.query("SELECT delivered_minutes FROM staging.cancelled_orders"), [(None,)])
        self.assertEqual(self.query("SELECT count(*) FROM analytics.orders"), [(1,)])
        self.assertEqual(summary[3][2]["missing_customers"], 1)
        report = self.report.read_text(encoding="utf-8")
        self.assertRegex(report, r"Missing assignment \| [^|]+ \| 2 \|")
        self.assertIn("1 test and 0 genuine events | 2 |", report)
        with self.assertRaisesRegex(pipeline.ValidationError, "missing_customers"):
            self.load(test | {"is_test": "False", "discount": "0"})

    def test_invalid_money_and_duration_conversions(self):
        for field, value in (("gmv", "1.001"), ("delivery_fee", "NaN"), ("discount", ""),
                             ("delivered_minutes", "3.5"), ("promised_minutes", "invalid")):
            with self.subTest(field=field), self.assertRaisesRegex(pipeline.ValidationError, "conversions"):
                self.load(order(**{field: value}))
        with self.assertRaisesRegex(pipeline.ValidationError, "duration_issues"):
            self.load(order(delivered_minutes=""))

    def test_refund_types_and_exact_financial_reconciliation(self):
        partial = order("A", discount="0.10", delivery_fee="1.20", promo_code="PRIVATE_CODE")
        full = order("B", gmv="0.30")
        summary = self.load(partial, refund(partial), full, refund(full, "-0.30"), order("C", gmv="0.01"))
        self.assertEqual(self.query("SELECT refund_type, has_refund, net_gmv FROM analytics.orders ORDER BY order_id"),
                         [("PARTIAL", True, Decimal("80.10")), ("FULL", True, Decimal("0.00")),
                          ("NONE", False, Decimal("0.01"))])
        totals = summary[-1][0]
        self.assertEqual([totals[k] for k in ("gmv", "refunds", "net_gmv", "discounts", "fees")],
                         list(map(Decimal, ("100.56", "20.45", "80.11", "0.10", "1.20"))))

    def test_refunds_follow_original_placement_across_launch_and_study_end(self):
        pre = order("A", "2026-09-27 23:59:59")
        last = order("B", "2026-11-22 21:00:00")
        self.load(pre, refund(pre, when="2026-09-28 00:00:00"), last, refund(last, "-1.23", "2026-11-23 00:00:00"))
        self.assertEqual(self.query("SELECT is_night, launch_week, refund_count FROM analytics.orders ORDER BY order_id"),
                         [(False, None, 1), (False, 8, 1)])
        report = self.report.read_text(encoding="utf-8")
        self.assertIn("Late refund magnitude retained within total refunds | 1.23", report)
        self.assertIn("day/night band for 2 and the launch period for 1", report)

    def test_invalid_unmatched_and_excessive_refunds(self):
        for change, reason in [({"order_id": "PRIVATE_ORDER-X"}, "invalid_ids"),
                               ({"order_id": "MISSING-R"}, "unmatched"),
                               ({"gmv": "-100.26"}, "over_refunded"),
                               ({"gmv": "3.00"}, "refund_sign_issues"),
                               ({"created_at": "2026-09-27 22:00:00"}, "inconsistent")]:
            with self.subTest(reason=reason), self.assertRaisesRegex(pipeline.ValidationError, reason):
                self.load(order(), refund(order()) | change)

    def test_zero_buyers_and_fee_noncompliance_are_preserved(self):
        metrics, activity, _, _ = self.load(order(delivery_fee="5.00"))[-1]
        self.assertEqual(activity, [("control", 1, 1, 1), ("free_delivery", 1, 0, 0)])
        self.assertEqual(metrics["charged_free"], 1)
        self.assertEqual(self.query("SELECT delivery_fee FROM analytics.orders"), [(Decimal("5.00"),)])

    def test_dimension_uniqueness_before_joining(self):
        for name in ("customers", "experiment_assignment", "stores"):
            with self.subTest(table=name):
                rows = self.tables[name]
                rows.append(rows[-1])
                with self.assertRaisesRegex(duckdb.Error, "Duplicate|unique"):
                    self.load(order())
                rows.pop()

    def test_invalid_assignments_including_nonbuyers(self):
        assignments = self.tables["experiment_assignment"]
        idle = assignments.pop()
        with self.assertRaisesRegex(pipeline.ValidationError, "population"):
            self.load(order())
        for group, assigned in (("other", "2026-09-28"), ("control", "2026-09-31"), ("control", "2026-06-01")):
            with self.subTest(group=group, assigned=assigned), self.assertRaisesRegex(pipeline.ValidationError, "population"):
                assignments.append([idle[0], group, assigned])
                self.load(order())
            assignments.pop()
        assignments.extend([idle, [idle[0], "free_delivery", idle[2]]])
        with self.assertRaisesRegex(duckdb.Error, "conflicting"):
            self.load(order())

    def test_ineligible_nights_and_out_of_window_orders(self):
        for when, reason in (("2026-09-27 03:59:59", "prelaunch_nights"),
                             ("2026-11-23 04:00:00", "invalid_calendar")):
            with self.subTest(when=when), self.assertRaisesRegex(pipeline.ValidationError, reason):
                self.load(order(when=when))
        self.tables["stores"][0][-1] = "False"
        with self.assertRaisesRegex(pipeline.ValidationError, "ineligible_nights"):
            self.load(order())

    def test_join_multiplication_rolls_back_database_and_preserves_report(self):
        self.load(order())
        report = self.report.read_bytes()
        fault = self.root / "fault.sql"
        fault.write_text("INSERT INTO analytics.orders SELECT * FROM analytics.orders", encoding="utf-8")
        with self.assertRaisesRegex(pipeline.ValidationError, "multiplicity"):
            self.load(order(gmv="20.00"), stages=(*pipeline.STAGES, fault))
        self.assertEqual(self.query("SELECT gmv FROM raw.orders"), [("100.25",)])
        self.assertEqual(self.query("SELECT gmv FROM analytics.orders"), [(Decimal("100.25"),)])
        self.assertEqual(self.report.read_bytes(), report)

    def test_rerun_report_reproducibility_and_privacy(self):
        first = order(promo_code="PRIVATE_CODE")
        rows = [first, refund(first), order("PRIVATE_SECOND")]
        summary = self.load(*rows)
        report = self.report.read_bytes()
        deliveries = self.query("SELECT * FROM analytics.orders ORDER BY order_id")
        self.assertEqual(self.load(*reversed(rows)), summary)
        self.assertEqual(self.query("SELECT * FROM analytics.orders ORDER BY order_id"), deliveries)
        self.assertEqual(self.report.read_bytes(), report)
        self.assertNotIn(b"PRIVATE_", report)
        self.assertNotIn(str(self.root).encode(), report)
        self.assertIn(b"Final analytical orders | 2 |", report)


@unittest.skipUnless(os.environ.get("ZIPPTO_PIPELINE_INTEGRATION") == "1", "Private pipeline checks are opt-in")
class PrivatePipelineTests(unittest.TestCase):
    def test_rebuild_report_reconcile_sources_and_check_privacy(self):
        with TemporaryDirectory() as directory:
            db_path = Path(directory) / "private.duckdb"
            report = Path(directory) / "quality.md"
            pipeline.run_pipeline(pipeline.RAW_DIR, db_path, report_path=report)
            text = report.read_text(encoding="utf-8")
            self.assertEqual(text, pipeline.REPORT.read_text(encoding="utf-8"))
            self.assertNotRegex(text, r"(?i)[a-z]:[\\/]|/(?:home|users|tmp)/|[\w.+-]+@[\w.-]+\.\w+")
            tokens = set(re.findall(r"[\w-]+", text))
            with duckdb.connect(str(db_path), read_only=True) as db:
                for table, key in (("orders", "order_id"), ("orders", "customer_id"), ("customers", "customer_id"),
                                   ("stores", "store_id"), ("riders", "rider_id")):
                    result = db.execute(f"SELECT {key} FROM raw.{table}")
                    while batch := result.fetchmany(10000):
                        self.assertTrue(tokens.isdisjoint(row[0] for row in batch), "Identifier found in report")
                expected = db.execute("""
                    WITH unique_orders AS (
                        SELECT DISTINCT order_id, gmv::DECIMAL(18,2) AS amount, status
                        FROM raw.orders WHERE is_test = 'False' AND status IN ('DELIVERED', 'REFUNDED')
                    )
                    SELECT count(*) FILTER (WHERE status = 'DELIVERED'), sum(amount) FROM unique_orders
                """).fetchone()
                self.assertEqual(db.execute("SELECT count(*), sum(net_gmv) FROM analytics.orders").fetchone(), expected)
                blanks = db.execute("SELECT count(*) FROM raw.orders WHERE trim(promo_code) = ''").fetchone()[0]
                self.assertIn(f"Empty or whitespace-only code | {blanks:,} |", text)


if __name__ == "__main__":
    unittest.main()
