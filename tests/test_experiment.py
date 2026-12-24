"""Customer-level inference and end-to-end checks in temporary databases."""

import csv
from datetime import datetime, timedelta
from decimal import Decimal
import json
import math
import os
from pathlib import Path
import re
from statistics import NormalDist, variance
from tempfile import TemporaryDirectory
import unittest

import duckdb
import numpy as np

from scripts import experiment_stats as stats, run_analysis, run_experiment as experiment, run_pipeline


class InferenceTests(unittest.TestCase):
    def test_probability_export_is_stable_across_roundoff(self):
        p = 0.08887594453800472
        values = [p, math.nextafter(p, 1.0)]
        rows = [dict(p=x, holm_p=2 * x, difference=x) for x in values]
        rows.append(dict(p=0.0, holm_p=None, difference=None))
        records = list(csv.DictReader(experiment.aggregate_csv(rows).splitlines()))
        for key in ("p", "holm_p"):
            self.assertEqual(records[0][key], records[1][key])
        self.assertEqual(records[2], {"p": "1e-300", "holm_p": "", "difference": ""})
        self.assertEqual([float(r["difference"]) for r in records[:2]], values)
        self.assertEqual([row["p"] for row in rows], values + [0.0])

    def test_sample_ratio_mismatch(self):
        self.assertEqual(stats.sample_ratio_p(500, 500), 1)
        self.assertLess(stats.sample_ratio_p(600, 400), 0.001)
        self.assertEqual(stats.sample_ratio_p(510, 490), stats.sample_ratio_p(490, 510))

    def test_known_shift_and_customer_level_uncertainty(self):
        arm = np.repeat([False, True], 4)
        y = np.array([0, 0, 2, 6, 1, 1, 3, 7])
        row = stats.compare(y, arm)
        self.assertEqual((row["control"], row["treatment"], row["difference"], row["lift_pct"]), (2, 3, 1, 50))
        se = math.sqrt(variance(y[:4].tolist()) / 2)
        self.assertAlmostEqual(row["high"], 1 + 1.959963984540054 * se)
        self.assertAlmostEqual(row["p"], 2 * NormalDist().cdf(-1 / se))
        self.assertLess(row["lift_low_pct"], 50)
        self.assertGreater(row["lift_high_pct"], 50)

    def test_zero_and_negative_baselines(self):
        arm = np.array([False, False, True, True])
        for base in (0, -3):
            row = stats.compare([base, base, 1, 2], arm)
            self.assertIsNone(row["lift_pct"])
            self.assertIsNone(row["lift_low_pct"])
            self.assertEqual(row["difference"], 1.5 - base)
        missing = stats.compare([0, 0, 2, 4], arm, [0, 0, 1, 1])
        self.assertIsNone(missing["difference"])
        self.assertIsNone(missing["p"])

    def test_ratio_of_totals_uses_customer_covariance(self):
        # One repeat buyer supplies three correlated orders, one buyer supplies one.
        y = np.array([0., 30., 150., 0.])
        n = np.array([0., 1., 3., 0.])
        ratio, se = stats.group_estimate(y, n)
        self.assertEqual(ratio, 45)
        gradient = np.array([1, -ratio]) / n.mean()
        expected = math.sqrt(gradient @ np.cov(y, n) @ gradient / len(y))
        self.assertAlmostEqual(se, expected)
        arm = np.repeat([False, True], 4)
        effect = stats.compare(np.r_[y, y + 5 * n], arm, np.r_[n, n])
        self.assertAlmostEqual(effect["low"], 5 - 1.959963984540054 * math.sqrt(2) * expected)

    def test_holm_step_down_and_balanced_covariate_adjustment(self):
        rows = [{"p": v} for v in (0.03, 0.01, 0.031)]
        stats.holm(rows)
        np.testing.assert_allclose([r["holm_p"] for r in rows], [0.06, 0.03, 0.06])
        x = np.arange(20, dtype=float)
        arm = x >= 10
        row = stats.adjusted_contrast(3 * x + 4 * arm, arm, x[:, None])
        self.assertAlmostEqual(row["difference"], 4)


def synthetic_inputs(root):
    users = [f"PRIVATE_USER_{i}" for i in range(8)]
    groups = ["control"] * 4 + ["free_delivery"] * 4
    rows = []

    def add(user, week, hour=1, gmv=100, fee=None):
        when = datetime(2026, 9, 28, hour) + timedelta(weeks=week - 1)
        if fee is None:
            fee = 15 if hour >= 4 else (25 if user < 4 else 0)
        rows.append([f"PRIVATE_ORDER_{len(rows)}", users[user], "PRIVATE_STORE", "PRIVATE_RIDER", "Mumbai",
                     when.isoformat(" "), "app", "DELIVERED", gmv, 0, fee, "", 15, 12, "False"])

    add(0, 1)
    rows.append(["PRIVATE_ORDER_0-R", *rows[0][1:5], "2026-09-28 07:00:00", "app",
                 "REFUNDED", "-25", "0", "0", "", "15", "", "False"])
    add(0, 5)
    add(1, 6, fee=0)
    for week in (1, 1, 2, 5):
        add(4, week)
    add(5, 3, gmv=200, fee=5)
    for user, week in [(0, -1), (0, 0), (2, 0), (4, 0), (0, 5), (2, 6), (4, 3), (4, 8), (6, 7)]:
        add(user, week, hour=10)
    tables = {
        "orders": rows, "customers": [[u, "Mumbai", "2026-07-01"] for u in users],
        "experiment_assignment": [[u, g, "2026-09-28"] for u, g in zip(users, groups)],
        "stores": [["PRIVATE_STORE", "Mumbai", "True"]], "riders": [["PRIVATE_RIDER", "Mumbai"]],
        "cost_rider_by_hour": [[h, 10] for h in range(24)],
    }
    for name, values in tables.items():
        with (root / f"{name}.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(run_pipeline.TABLE_COLUMNS[name])
            writer.writerows(values)
    costs = dict(gross_margin_on_goods=0.25, packaging_cost_per_order=2, night_store_cost_per_store_per_night_inr=10)
    (root / "cost_sheet.json").write_text(json.dumps(costs), encoding="utf-8")


def build(cls, private=False):
    temp = TemporaryDirectory()
    cls.addClassCleanup(temp.cleanup)
    cls.root = Path(temp.name)
    cls.path = cls.root / "test.duckdb"
    if not private:
        synthetic_inputs(cls.root)
    raw = run_pipeline.RAW_DIR if private else cls.root
    run_pipeline.run_pipeline(raw, cls.path)
    cls.answers = run_analysis.run_analysis(cls.path, raw, cls.root)
    cls.results = experiment.run_experiment(cls.path, cls.root)


class ExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build(cls)

    def test_panel_preserves_assignment_and_zero_weeks(self):
        with duckdb.connect(str(self.path), read_only=True) as db:
            self.assertEqual(db.execute("""
                SELECT count(*), count(DISTINCT (customer_id, launch_week)),
                       count(*) FILTER (WHERE night_orders + day_orders = 0 AND customer_id = 'PRIVATE_USER_7')
                FROM analytics.experiment_weeks
            """).fetchone(), (64, 64, 8))
            self.assertEqual(db.execute("""
                SELECT count(*) FROM analytics.experiment_users u JOIN raw.experiment_assignment a USING (customer_id)
                WHERE u.experiment_group = a.experiment_group AND u.assigned_at::VARCHAR = a.assigned_at
            """).fetchone(), (8,))
            self.assertEqual(db.execute("SELECT count(*) FROM analytics.experiment_periods").fetchone()[0], 16)

    def test_compliance_conversion_frequency_and_repeat_purchases(self):
        self.assertEqual([f["exceptions"] for f in self.results["checks"]["fees"]], [1, 1])
        rows = {r["metric"]: (r["control"], r["treatment"]) for r in self.results["effects"]}
        self.assertEqual(rows["Night orders / user"], (0.75, 1.25))
        self.assertEqual(rows["Night conversion"], (50, 50))
        self.assertEqual(rows["Night orders / night buyer"], (1.5, 2.5))
        self.assertEqual(rows["Night AOV"], (100, 120))
        self.assertAlmostEqual(rows["Night refund rate"][0], 100 * 25 / 300)

    def test_period_interaction_uses_paired_changes(self):
        row = self.results["paired"]
        self.assertEqual((row["control"], row["treatment"], row["difference"]), (0.25, -0.75, -1))
        expected_se = math.sqrt((variance([0, 1, 0, 0]) + variance([-2, -1, 0, 0])) / 4)
        self.assertAlmostEqual(row["high"], -1 + 1.959963984540054 * expected_se)
        self.assertEqual(len(self.results["weekly"]), 20)

    def test_daytime_cohorts_include_inactive_customers(self):
        rows = [r for r in self.results["daytime"] if r["metric"] == "orders"]
        self.assertEqual((rows[1]["buyers"], rows[1]["nonbuyers"]), (4, 4))
        self.assertEqual((rows[1]["control"], rows[1]["treatment"]), (0.5, 0.75))
        self.assertEqual(rows[2]["difference"], -0.25)
        self.assertEqual(rows[4]["buyers"], 3)

    def test_idle_fixed_costs_are_not_attributed_to_either_arm(self):
        with duckdb.connect(str(self.path), read_only=True) as db:
            self.assertEqual(db.execute("""
                SELECT sum(night_variable), sum(night_variable - night_allocated), sum(night_refunds)
                FROM analytics.experiment_users
            """).fetchone(), (Decimal("184"), Decimal("50"), Decimal("25")))
            self.assertEqual(db.execute("SELECT sum(unallocated_cost) FROM analytics.store_nights").fetchone()[0], 510)

    def test_validation_rejects_assignment_panel_and_financial_corruption(self):
        with duckdb.connect(str(self.path)) as db:
            for sql in ("INSERT INTO raw.experiment_assignment SELECT * FROM raw.experiment_assignment LIMIT 1",
                        "UPDATE analytics.experiment_users SET experiment_group = 'control'",
                        "DELETE FROM analytics.experiment_weeks WHERE launch_week = 7",
                        "UPDATE analytics.experiment_users SET night_variable = night_variable + 1"):
                with self.subTest(sql=sql):
                    db.execute("BEGIN")
                    try:
                        db.execute(sql)
                        with self.assertRaises(run_pipeline.ValidationError):
                            experiment.validate(db)
                    finally:
                        db.execute("ROLLBACK")

    def test_reproduction_and_aggregate_privacy(self):
        expected = experiment.outputs(self.results)
        experiment.run_experiment(self.path, self.root)
        for name, text in expected.items():
            self.assertEqual((self.root / name).read_bytes(), text.encode("utf-8"))
            self.assertNotIn("PRIVATE_", text)
            self.assertNotIn(str(self.root), text)


@unittest.skipUnless(os.environ.get("ZIPPTO_EXPERIMENT_INTEGRATION") == "1", "Private experiment checks are opt-in")
class PrivateExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build(cls, private=True)
        cls.db = duckdb.connect(str(cls.path), read_only=True)
        cls.addClassCleanup(cls.db.close)

    def test_exact_q12_and_independent_customer_moments(self):
        demand, margin = self.results["effects"][:2]
        self.assertEqual((demand["treatment"], demand["control"], demand["lift_pct"]), self.answers["Q12"][2][0])
        # Reconstruct outcomes directly from the two source tables. The period
        # change variance uses the covariance identity rather than paired arrays.
        arms = self.db.execute("""
            WITH customers AS (
                SELECT a.customer_id, a.experiment_group, count(o.order_id) AS n,
                       coalesce(sum(e.variable_contribution), 0) AS vc,
                       count(*) FILTER (WHERE o.launch_week <= 4) AS early,
                       count(*) FILTER (WHERE o.launch_week > 4) AS late
                FROM raw.experiment_assignment a LEFT JOIN analytics.orders o
                  ON o.customer_id = a.customer_id AND o.is_post_launch AND o.is_night
                LEFT JOIN analytics.order_economics e ON e.order_id = o.order_id
                GROUP BY a.customer_id, a.experiment_group
            )
            SELECT avg(n), var_samp(n)/count(*), avg(vc), var_samp(vc)/count(*),
                   avg(late)-avg(early), (var_samp(late)+var_samp(early)-2*covar_samp(early,late))/count(*)
            FROM customers GROUP BY experiment_group ORDER BY experiment_group
        """).fetchall()
        for i, outcome in zip((0, 2, 4), (demand, margin, self.results["paired"])):
            gap = arms[1][i] - arms[0][i]
            se = math.sqrt(arms[0][i + 1] + arms[1][i + 1])
            self.assertAlmostEqual(outcome["difference"], gap, places=10)
            self.assertAlmostEqual(outcome["low"], gap - 1.959963984540054 * se, places=10)
            self.assertAlmostEqual(outcome["high"], gap + 1.959963984540054 * se, places=10)

    def test_published_outputs_and_identifier_privacy(self):
        texts = []
        for name, expected in experiment.outputs(self.results).items():
            text = (run_analysis.REPORTS / name).read_text(encoding="utf-8")
            self.assertEqual(text, expected)
            texts.append(text)
        combined = "\n".join(texts)
        self.assertNotRegex(combined, r"(?i)[a-z]:[\\/]|/(home|tmp|users)/|password|secret|api[_ -]?key|[\w.+-]+@[\w.-]+\.\w+")
        tokens = set(re.findall(r"[\w-]+", combined))
        for table, field in (("customers", "customer_id"), ("orders", "order_id"), ("orders", "customer_id"),
                             ("stores", "store_id"), ("riders", "rider_id")):
            cursor = self.db.execute(f"SELECT {field} FROM raw.{table}")
            while batch := cursor.fetchmany(10000):
                self.assertTrue(tokens.isdisjoint(r[0] for r in batch), "Identifier in public output")


if __name__ == "__main__":
    unittest.main()
