"""Synthetic tests run by default; ZIPPTO_PROFILE_INTEGRATION=1 enables private-data checks."""

from collections import Counter, defaultdict
import csv
from datetime import datetime
from decimal import Decimal, InvalidOperation
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import unittest

import duckdb


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("profile_data", ROOT / "scripts" / "profile_data.py")
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)
DEFAULT_ORDER = dict(
    order_id="PRIVATE_ORDER_CANARY", customer_id="PRIVATE_CUSTOMER_CANARY",
    store_id="PRIVATE_STORE_CANARY", rider_id="PRIVATE_RIDER_CANARY", city="Mumbai",
    created_at="2026-09-27 20:30:00", source_system="app", status="DELIVERED",
    gmv="100.00", discount="0.00", delivery_fee="20.00", promo_code="",
    promised_minutes="15", delivered_minutes="12", is_test="False",
)


def decimal_anomaly(gmv, discount):
    try:
        gmv, discount = Decimal(gmv), Decimal(discount)
        return gmv.is_finite() and discount.is_finite() and gmv > 0 and discount > gmv
    except (InvalidOperation, TypeError, ValueError):
        return False


def tables(report):
    result, title = {}, None
    for line in report.splitlines():
        if line.startswith("### "):
            title = line[4:]
            result[title] = []
        elif title and line.startswith("| ") and not line.startswith("| ---"):
            result[title].append([v.strip() for v in re.split(r"(?<!\\)\|", line.strip("|"))])
    return {title: rows[1:] for title, rows in result.items()}


def assert_private(test, report, identifiers):
    tokens = set(re.findall(r"[\w-]+", report))
    test.assertFalse(tokens.intersection(identifiers), "Report exposed a source identifier")
    test.assertNotRegex(report, r"(?i)\b[A-Z]:[\\/]|file://|/Users/|/home/")
    test.assertNotRegex(report, r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")


class LogicTests(unittest.TestCase):
    def setUp(self):
        self.con = duckdb.connect(":memory:")
        self.addCleanup(self.con.close)
        columns = ", ".join(f'"{column}" VARCHAR' for column in DEFAULT_ORDER)
        self.con.execute(f"CREATE TABLE orders ({columns})")

    def insert(self, **changes):
        row = DEFAULT_ORDER | changes
        self.con.execute("INSERT INTO orders VALUES (" + ",".join("?" for _ in row) + ")", list(row.values()))

    def test_finite_discount_comparisons_and_invalid_inputs(self):
        cases = [("100", "101", True), ("100", "100", False), ("0", "10", False),
                 ("-1", "10", False), ("100", "-1", False), (" 100 ", "101.50", True)]
        invalid = [None, "", " ", "not numeric", "NaN", "Infinity", "-inf", "1e999"]
        cases += [(value, "101", False) for value in invalid]
        cases += [("100", value, False) for value in invalid]
        for index, (gmv, discount, _) in enumerate(cases):
            self.insert(order_id=f"case{index}", gmv=gmv, discount=discount)
        profile.prepare_order_values(self.con)
        for index, (_, _, expected) in enumerate(cases):
            with self.subTest(case=index):
                actual = self.con.execute(f"SELECT {profile.EXCESS_DISCOUNT} FROM order_values WHERE order_id = ?",
                                          [f"case{index}"]).fetchone()[0]
                self.assertEqual(actual, expected)
        excluded = self.con.execute("""SELECT count(*) FROM order_values
            WHERE NOT coalesce(isfinite(gmv_value) AND isfinite(discount_value), false)""").fetchone()[0]
        self.assertEqual(excluded, 2 * len(invalid))

    def test_independent_decimal_discount_reconciliation(self):
        cases = [("100.01", "100.02"), ("0.01", "0.01"), ("0.01", "0.02"),
                 ("1e2", "101"), ("-2", "10"), ("bad", "1"), ("NaN", "2"), ("1", "inf")]
        for index, (gmv, discount) in enumerate(cases):
            self.insert(order_id=str(index), gmv=gmv, discount=discount)
        profile.prepare_order_values(self.con)
        actual = self.con.execute(f"SELECT count(*) FROM order_values WHERE {profile.EXCESS_DISCOUNT}").fetchone()[0]
        self.assertEqual(actual, sum(decimal_anomaly(*case) for case in cases))

    def test_duplicate_measures_keep_refund_ids_separate(self):
        self.insert()
        self.insert()
        self.insert(city="Bombay")
        self.insert(order_id="PRIVATE_ORDER_CANARY-R", status="REFUNDED", gmv="-20")
        metrics = dict(profile.prepare_duplicates(self.con, [c for c in DEFAULT_ORDER if c != "order_id"]))
        self.assertEqual(metrics["Exact duplicate excess rows"], 1)
        self.assertEqual(metrics["Excess rows over nonblank order IDs"], 2)
        self.assertEqual(metrics["Distinct nonblank order IDs"], 2)
        self.assertEqual(metrics["Repeated IDs with conflicting statuses"], 0)
        self.assertEqual(metrics["Repeated IDs with differing financial values (raw GMV, discount, fee)"], 0)

    def test_duplicate_conflicts_are_detected(self):
        self.insert()
        self.insert(status="CANCELLED", discount="5")
        metrics = dict(profile.prepare_duplicates(self.con, [c for c in DEFAULT_ORDER if c != "order_id"]))
        self.assertEqual(metrics["Repeated IDs with conflicting statuses"], 1)
        self.assertEqual(metrics["Repeated IDs with differing financial values (raw GMV, discount, fee)"], 1)

    def test_timestamp_conversion_and_midnight_rollover(self):
        cases = [("2026-09-27T18:30:00Z", "legacy_pos", "2026-09-28 00:00:00"),
                 ("2026-09-27T23:00:00Z", "legacy_pos", "2026-09-28 04:30:00"),
                 ("2026-09-28 00:00:00", "app", "2026-09-28 00:00:00"),
                 ("2026-09-28T00:00:00Z", "app", None),
                 ("2026-09-28 00:00:00", "legacy_pos", None),
                 ("2026-02-30 00:00:00", "app", None), ("bad", "app", None),
                 ("2026-09-28 00:00:00", "unknown", None)]
        for timestamp, source, expected in cases:
            with self.subTest(timestamp=timestamp, source=source):
                actual = self.con.execute(f"SELECT {profile.ist_timestamp_sql()} FROM "
                                          "(SELECT ? AS created_at, ? AS source_system)", [timestamp, source]).fetchone()[0]
                self.assertEqual(actual, datetime.fromisoformat(expected) if expected else None)

    def test_night_and_launch_boundaries(self):
        for stamp, night, launched in [("2026-09-27 23:59:59", False, False),
                                       ("2026-09-28 00:00:00", True, True),
                                       ("2026-09-28 03:59:59", True, True),
                                       ("2026-09-28 04:00:00", False, True),
                                       (None, None, None)]:
            with self.subTest(timestamp=stamp):
                actual = self.con.execute(f"SELECT {profile.night_sql('t')}, {profile.since_launch_sql('t')} "
                                          "FROM (SELECT try_cast(? AS TIMESTAMP) AS t)", [stamp]).fetchone()
                self.assertEqual(actual, (night, launched))

    def test_only_terminal_r_is_linked(self):
        for identifier, expected in [("parent-R", "parent"), ("parent-X", None), ("parent-R-extra", None),
                                     ("parent-r", None), ("parent-R ", None), ("-R", None), ("", None)]:
            actual = self.con.execute(f"SELECT {profile.candidate_parent_sql('id')} FROM (SELECT ? AS id)",
                                      [identifier]).fetchone()[0]
            self.assertEqual(actual, expected)

    def test_duplicate_parents_and_refunds_do_not_multiply_joins(self):
        self.insert()
        self.insert()
        self.insert(source_system="legacy_pos", created_at="2026-09-27T15:00:00Z")
        for _ in range(2):
            self.insert(order_id="PRIVATE_ORDER_CANARY-R", status="REFUNDED", created_at="2026-09-28 02:30:00")
        self.insert(order_id="PRIVATE_ORDER_CANARY-R", status="REFUNDED", source_system="legacy_pos",
                    created_at="2026-09-27T21:00:00Z")
        profile.prepare_time_diagnostics(self.con)
        rows = self.con.execute("""SELECT basis, outcome, count(*), min(date_diff('second', parent_at, refund_at))
            FROM refund_time_links GROUP BY basis, outcome ORDER BY basis""").fetchall()
        self.assertEqual(rows, [("Raw refund rows", "Comparable", 3, 21600), ("Unique refund IDs", "Comparable", 1, 21600)])
        changed = self.con.execute(f"""SELECT count(*) FROM refund_time_links WHERE
            ({profile.night_sql('parent_at')}) <> ({profile.night_sql('refund_at')}) AND
            ({profile.since_launch_sql('parent_at')}) <> ({profile.since_launch_sql('refund_at')})""").fetchone()[0]
        self.assertEqual(changed, 4)

    def test_conflicting_and_unparseable_parent_times_are_excluded(self):
        self.insert()
        self.insert(created_at="2026-09-27 21:30:00")
        self.insert(order_id="PRIVATE_ORDER_CANARY-R", status="REFUNDED")
        self.insert(order_id="bad-parent", created_at="invalid")
        self.insert(order_id="bad-parent-R", status="REFUNDED")
        profile.prepare_time_diagnostics(self.con)
        counts = dict(self.con.execute("SELECT outcome, count(*) FROM refund_time_links GROUP BY outcome").fetchall())
        self.assertEqual(counts, {"Conflicting parent times": 2, "Unparseable parent time": 2})

    def test_conflicting_refund_times_remain_separate_in_raw_counts(self):
        self.insert()
        for stamp in ("2026-09-28 01:00:00", "2026-09-28 02:00:00"):
            self.insert(order_id="PRIVATE_ORDER_CANARY-R", status="REFUNDED", created_at=stamp)
        profile.prepare_time_diagnostics(self.con)
        rows = self.con.execute("SELECT basis, outcome, count(*) FROM refund_time_links GROUP BY ALL ORDER BY basis").fetchall()
        self.assertEqual(rows, [("Raw refund rows", "Comparable", 2), ("Unique refund IDs", "Conflicting refund times", 1)])

    def test_missing_links_and_blank_refund_ids_are_accounted_for(self):
        self.insert()
        for identifier in ("missing-R", "PRIVATE_ORDER_CANARY-X", ""):
            self.insert(order_id=identifier, status="REFUNDED")
        profile.prepare_time_diagnostics(self.con)
        counts = dict(self.con.execute("SELECT outcome, count(*) FROM refund_time_links GROUP BY outcome").fetchall())
        self.assertEqual(counts, {"No delivered parent": 2, "Unsupported refund suffix": 2, "Missing refund ID": 1})


class SyntheticReportTests(unittest.TestCase):
    def test_report_reproducibility_privacy_and_input_preservation(self):
        with tempfile.TemporaryDirectory() as temporary:
            raw = Path(temporary)
            fixtures = {
                "orders": [DEFAULT_ORDER, DEFAULT_ORDER | {"order_id": "PRIVATE_ORDER_CANARY-R", "status": "REFUNDED",
                           "created_at": "2026-09-28 02:30:00", "gmv": "-25", "delivered_minutes": ""}],
                "customers": [dict(customer_id=DEFAULT_ORDER["customer_id"], city="Mumbai", signup_date="2026-08-03")],
                "stores": [dict(store_id=DEFAULT_ORDER["store_id"], city="Mumbai", night_enabled="True")],
                "riders": [dict(rider_id=DEFAULT_ORDER["rider_id"], city="Mumbai")],
                "experiment_assignment": [dict(customer_id=DEFAULT_ORDER["customer_id"], experiment_group="control", assigned_at="2026-09-28")],
                "cost_rider_by_hour": [dict(hour=str(hour), rider_cost_per_order="34.0") for hour in range(24)],
            }
            for name, rows in fixtures.items():
                with (raw / f"{name}.csv").open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=rows[0])
                    writer.writeheader()
                    writer.writerows(rows)
            (raw / "cost_sheet.json").write_text(json.dumps({"packaging_cost_per_order": 7}), encoding="utf-8")
            (raw / "questions.md").write_text("- **Night** = 00:00 to 04:00 IST.\n", encoding="utf-8")
            before = {p.name: profile.fingerprint(p) for p in raw.iterdir()}
            first, second = profile.build_report(raw), profile.build_report(raw)
            self.assertEqual(first, second)
            self.assertEqual(before, {p.name: profile.fingerprint(p) for p in raw.iterdir()})
            identifiers = {row[key] for rows in fixtures.values() for row in rows for key in row if key.endswith("_id")}
            assert_private(self, first, identifiers)
            self.assertNotIn(temporary, first)
            self.assertIn("Timestamp diagnostics", first)
        for link in ("../sql/02_standardize_orders.sql", "../sql/03_deduplicate_orders.sql",
                     "../sql/05_reconcile_refunds.sql", "data_quality.md"):
            self.assertIn(f"]({link})", first)
        self.assertNotIn("unapproved", first)


@unittest.skipUnless(os.environ.get("ZIPPTO_PROFILE_INTEGRATION") == "1", "Private-data integration checks are opt-in")
class PrivateDatasetIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.before = {p.name: profile.fingerprint(p) for p in profile.RAW.iterdir() if p.is_file()}
        cls.report = profile.build_report()
        cls.second = profile.build_report()
        cls.tables = tables(cls.report)

    def test_report_reproducibility_and_unchanged_inputs(self):
        self.assertEqual(self.report, self.second)
        self.assertEqual(self.report, profile.REPORT.read_text(encoding="utf-8"))
        self.assertEqual(self.before, {p.name: profile.fingerprint(p) for p in profile.RAW.iterdir() if p.is_file()})

    def test_private_identifiers_and_paths_are_absent(self):
        identifiers = set()
        for path in profile.RAW.glob("*.csv"):
            with path.open(encoding="utf-8-sig", newline="") as handle:
                for row in csv.DictReader(handle):
                    identifiers.update(value for key, value in row.items() if key.endswith("_id") and value)
        assert_private(self, self.report, identifiers)

    def test_independent_decimal_breakdown_and_duplicate_counts(self):
        counts, ids, repeated, exact = Counter(), defaultdict(set), Counter(), Counter()
        with (profile.RAW / "orders.csv").open(encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                group = row["status"], row["is_test"]
                counts[group] += 0
                if decimal_anomaly(row["gmv"], row["discount"]):
                    counts[group] += 1
                    if row["order_id"].strip():
                        ids[group].add(row["order_id"])
                repeated[row["order_id"]] += 1
                exact[tuple(row.values())] += 1
        expected = {key: (count, len(ids[key])) for key, count in counts.items()}
        observed = {(r[0], r[1]): (int(r[2]), int(r[3])) for r in self.tables["Discount above positive GMV by status and test flag"]}
        self.assertEqual(observed, expected)
        metrics = {r[0]: int(r[1]) for r in self.tables["Duplicate definitions"]}
        self.assertEqual(metrics["Exact duplicate excess rows"], sum(n - 1 for n in exact.values()))
        self.assertEqual(metrics["Excess rows over nonblank order IDs"], sum(n - 1 for key, n in repeated.items() if key.strip()))


if __name__ == "__main__":
    unittest.main()
