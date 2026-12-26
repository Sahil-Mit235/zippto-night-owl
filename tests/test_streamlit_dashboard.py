"""Focused validation and Streamlit AppTest smoke tests for dashboard/."""

from __future__ import annotations

import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

from dashboard import metrics


class DashboardMetricsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.kpis = metrics.load_kpis()
        cls.daily = metrics.load_daily()

    def test_loaded_row_counts_and_schemas(self) -> None:
        self.assertEqual(len(self.kpis), 405)
        self.assertEqual(len(self.daily), 896)
        self.assertEqual(tuple(self.kpis.columns), metrics.KPI_REQUIRED_COLUMNS)
        self.assertEqual(tuple(self.daily.columns), metrics.DAILY_REQUIRED_COLUMNS)

    def test_scenario_a_all_night_all_weeks_all_arms(self) -> None:
        row = metrics.select_kpi_row(self.kpis, "All", "Night", 0, "All")
        self.assertEqual(row["orders"], 29343)
        self.assertEqual(metrics.format_inr(row["gmv"]), "\u20b913,940,154.26")
        self.assertEqual(metrics.format_inr(row["aov"]), "\u20b9475.08")
        self.assertEqual(metrics.format_inr(row["cm_per_order"]), "\u2212\u20b921.52")
        self.assertEqual(metrics.format_inr(row["margin"]), "\u2212\u20b9631,513.43")
        self.assertEqual(metrics.format_pct(row["repeat_rate"]), "85.72%")
        self.assertEqual(metrics.format_pct(row["on_time_rate"]), "80.31%")

    def test_scenario_b_all_all_all_weeks_all_arms(self) -> None:
        row = metrics.select_kpi_row(self.kpis, "All", "All", 0, "All")
        self.assertEqual(row["orders"], 173726)
        self.assertEqual(metrics.format_inr(row["gmv"]), "\u20b997,003,805.44")
        self.assertEqual(metrics.format_inr(row["aov"]), "\u20b9558.37")
        self.assertEqual(metrics.format_inr(row["cm_per_order"]), "\u20b977.13")
        self.assertEqual(metrics.format_pct(row["repeat_rate"]), "84.40%")
        self.assertEqual(metrics.format_pct(row["on_time_rate"]), "68.90%")

    def test_scenario_c_hyderabad_night_w8_free_delivery(self) -> None:
        row = metrics.select_kpi_row(self.kpis, "Hyderabad", "Night", 8, "free_delivery")
        self.assertEqual(row["orders"], 298)
        self.assertEqual(metrics.format_inr(row["gmv"]), "\u20b9139,744.83")
        self.assertEqual(metrics.format_inr(row["aov"]), "\u20b9468.94")
        self.assertEqual(metrics.format_inr(row["cm_per_order"]), "\u2212\u20b974.70")
        self.assertEqual(metrics.format_pct(row["repeat_rate"]), "14.96%")
        self.assertEqual(metrics.format_pct(row["on_time_rate"]), "78.19%")

    def test_all_405_selections_reconcile_with_daily(self) -> None:
        res = metrics.reconcile_all_selections(self.kpis, self.daily)
        self.assertTrue(res["ok"], f"Mismatches found: {res}")
        self.assertEqual(res["checked"], 405)
        self.assertEqual(res["mismatches"], 0)

    def test_partial_duplicate_or_unexpected_grid_cannot_reconcile(self) -> None:
        duplicate = self.kpis.copy()
        duplicate.iloc[0] = duplicate.iloc[1]
        unexpected = self.kpis.copy()
        unexpected.loc[0, "city"] = "Other"
        for bad in (self.kpis.iloc[:-1], duplicate, unexpected):
            with self.subTest(grid=len(bad)), self.assertRaises(ValueError):
                metrics.reconcile_all_selections(bad, self.daily)

    def test_invalid_totals_are_rejected_before_casting(self) -> None:
        first = self.kpis.iloc[0]
        for field, value in (
            ("buyers", 0), ("buyers", first.orders + 1), ("repeat_buyers", first.buyers + 1),
            ("repeat_buyers", -1), ("repeat_buyers", 0), ("orders", 12.5),
            ("on_time", first.orders + 1), ("on_time", -1), ("gmv", -1),
            ("margin", float("inf")), ("orders", float("nan")), ("gmv", "invalid"),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                bad = self.kpis.astype({field: object})
                bad.loc[0, field] = value
                metrics.load_kpis(BytesIO(bad.to_csv(index=False).encode()))

    def test_plausible_but_inconsistent_buyer_counts(self) -> None:
        for field in ("buyers", "repeat_buyers"):
            bad = self.kpis.copy()
            bad.loc[0, field] -= 1
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "assignments"):
                metrics.reconcile_all_selections(bad, self.daily)

    def test_daily_keys_dates_and_amounts(self) -> None:
        duplicate = self.daily.copy()
        duplicate.iloc[0] = duplicate.iloc[1]
        with self.assertRaisesRegex(ValueError, "Duplicate daily"):
            metrics.reconcile_all_selections(self.kpis, duplicate)
        with self.assertRaisesRegex(ValueError, "coverage"):
            metrics.reconcile_all_selections(self.kpis, self.daily.iloc[:-1])
        for field, value in (
            ("arm", "All"), ("city", "All"), ("band", "unknown"), ("week", 0),
            ("week_start", pd.Timestamp("2026-09-29")), ("order_date", pd.Timestamp("2027-01-01")),
            ("on_time", -1), ("orders", 1), ("idle_cost", 25.0), ("gmv", float("inf")),
        ):
            bad = self.daily.copy()
            bad.loc[0, field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                metrics.validate_dashboard_frame(bad, daily=True)

    def test_drilldown_sorts_by_values_and_dates(self) -> None:
        daily = metrics.filter_daily(self.daily, "All", "Night", 0, "All")
        grouped = metrics.aggregate_daily(daily, ["week", "order_date"])
        table = metrics.format_drilldown_display(grouped, daily.orders.sum())
        for name in ("Week", "Orders", "Share", "Gross GMV", "Contribution", "AOV", "CM / Order", "On-Time"):
            self.assertTrue(pd.api.types.is_numeric_dtype(table[name]), name)
        self.assertAlmostEqual(table["Share"].sum(), 1)
        self.assertTrue(table["On-Time"].between(0, 1).all())
        self.assertEqual(table.sort_values("Contribution").Contribution.tolist(), sorted(grouped.contribution))
        ordered = table.sort_values("Order Date")
        self.assertEqual(ordered["Order Date"].tolist(), pd.date_range("2026-09-28", periods=56).tolist())

    def test_weighted_aggregation_and_idle_cost(self) -> None:
        # Synthetic dataset where simple mean of ratios differs from weighted ratio
        synthetic = pd.DataFrame(
            [
                {
                    "city": "Bengaluru",
                    "band": "Night",
                    "week": 1,
                    "arm": "control",
                    "week_start": pd.Timestamp("2026-09-28"),
                    "order_date": pd.Timestamp("2026-09-28"),
                    "orders": 100,
                    "gmv": 50000.0,
                    "margin": 1000.0,
                    "on_time": 80,
                    "idle_cost": 0.0,
                },
                {
                    "city": "Bengaluru",
                    "band": "Night",
                    "week": 1,
                    "arm": "free_delivery",
                    "week_start": pd.Timestamp("2026-09-28"),
                    "order_date": pd.Timestamp("2026-09-29"),
                    "orders": 10,
                    "gmv": 4000.0,
                    "margin": -500.0,
                    "on_time": 5,
                    "idle_cost": 0.0,
                },
                {
                    "city": "Bengaluru",
                    "band": "Night",
                    "week": 1,
                    "arm": "Unassigned",
                    "week_start": pd.Timestamp("2026-09-28"),
                    "order_date": pd.Timestamp("2026-09-30"),
                    "orders": 0,
                    "gmv": 0.0,
                    "margin": 0.0,
                    "on_time": 0,
                    "idle_cost": 230.0,
                },
            ]
        )
        all_agg = metrics.aggregate_daily(metrics.filter_daily(synthetic, "All", "Night", 0, "All"), ["city"])
        self.assertEqual(len(all_agg), 1)
        # SUM(margin) - SUM(idle_cost) = (1000 - 500) - 230 = 270; orders = 110
        self.assertAlmostEqual(all_agg.iloc[0]["contribution"], 270.0)
        self.assertAlmostEqual(all_agg.iloc[0]["cm_per_order"], 270.0 / 110.0)
        self.assertAlmostEqual(all_agg.iloc[0]["on_time_rate"], 85.0 / 110.0)

        # Filtering to a single arm excludes Unassigned idle_cost rows
        ctrl = metrics.filter_daily(synthetic, "All", "Night", 0, "control")
        self.assertEqual(len(ctrl), 1)
        self.assertAlmostEqual(metrics.summarize_daily(ctrl)["contribution"], 1000.0)

    def test_zero_denominator_and_negative_zero_formatting(self) -> None:
        self.assertIsNone(metrics.safe_div(100, 0))
        self.assertIsNone(metrics.safe_div(100, None))
        self.assertEqual(metrics.format_inr(None), "N/A")
        self.assertEqual(metrics.format_pct(None), "N/A")
        self.assertEqual(metrics.format_int(None), "N/A")
        self.assertEqual(metrics.format_inr(-0.001), "\u20b90.00")
        self.assertEqual(metrics.format_pct(-0.00001), "0.00%")

    def test_select_kpi_rejects_missing_key(self) -> None:
        with self.assertRaises(ValueError):
            metrics.select_kpi_row(self.kpis, "Pune", "Night", 0, "All")


class ExperimentValidationTests(unittest.TestCase):
    results = metrics.EXPERIMENT_RESULTS_CSV
    weekly = metrics.WEEKLY_EFFECTS_CSV
    daytime = metrics.DAYTIME_COMPARISONS_CSV

    @staticmethod
    def read(path):
        return pd.read_csv(path, dtype=str, keep_default_na=False)

    @staticmethod
    def load(path, frame):
        return metrics.load_experiment_csv(path.name, frame.to_csv(index=False).encode())

    def test_exact_study_keys_and_schema(self):
        for path in (self.results, self.weekly, self.daytime):
            df = self.read(path)
            for bad in (df.iloc[1:], pd.concat([df, df.iloc[:1]]), df.drop(columns="p"),
                        df.assign(metric="unexpected"), df.assign(extra="unexpected")):
                with self.subTest(file=path.name, shape=bad.shape), self.assertRaises(ValueError):
                    self.load(path, bad)

    def test_contrasts_lift_intervals_and_probabilities(self):
        for path, changes in (
            (self.results, {"treatment": "0.9", "lift_pct": "12", "low": "0.1", "high": "0.13",
                            "p": "0.04", "holm_p": "0.08", "lift_high_pct": "19", "lift_low_pct": ""}),
            (self.weekly, {"difference": "0.9", "p": "-0.1", "control": "inf", "lift_pct": "NaN",
                           "high": "", "lift_low_pct": "1000", "launch_week": "1.5"}),
            (self.daytime, {"difference": "0", "p": "1.1", "buyer_mean": "bad", "buyers": "3.5",
                            "nonbuyer_mean": "", "high": "-1", "low": "-inf"}),
        ):
            for column, value in changes.items():
                df = self.read(path)
                df.at[0, column] = value
                with self.subTest(file=path.name, column=column), self.assertRaises(ValueError):
                    self.load(path, df)

    def test_holm_requires_family_adjustment_even_for_nominally_significant_effect(self):
        df = self.read(self.results)
        combined = df.metric == "Combined variable contribution / user"
        df.loc[combined, "holm_p"] = df.loc[combined, "p"]
        with self.assertRaises(ValueError):
            self.load(self.results, df)

    def test_undefined_lift_and_intervals(self):
        df = self.read(self.results)
        allocated = df.metric == "Night allocated contribution / order"
        fees = df.metric == "Night delivery fees / user"
        valid = self.load(self.results, df)
        self.assertTrue(valid.loc[allocated, "lift_pct"].isna().all())
        self.assertEqual(valid.loc[fees, "lift_pct"].item(), -100)
        self.assertTrue(valid.loc[fees, ["lift_low_pct", "lift_high_pct"]].isna().all().all())
        for selection, field, bad in ((allocated, "lift_pct", "0"), (fees, "lift_pct", ""),
                                      (fees, "lift_high_pct", "NaN")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                changed = df.copy()
                changed.loc[selection, field] = bad
                self.load(self.results, changed)

        # Preserve the contrast while moving the baseline through zero.
        for control in (0, 1):
            df.loc[allocated, "control"] = str(control)
            df.loc[allocated, "treatment"] = str(control + float(df.loc[allocated, "difference"].item()))
            self.assertTrue(self.load(self.results, df).loc[allocated, "lift_pct"].isna().all())

    def test_unavailable_inference_must_be_absent_together(self):
        df = self.read(self.weekly)
        df.loc[0, ["low", "high", "p", "lift_low_pct", "lift_high_pct"]] = ""
        self.assertTrue(pd.isna(self.load(self.weekly, df).at[0, "p"]))
        df.at[0, "p"] = "0.5"
        with self.assertRaises(ValueError):
            self.load(self.weekly, df)

    def test_weekly_and_four_week_windows(self):
        df = self.read(self.weekly)
        early = df.window == "early"
        swapped = df.replace({"window": {"early": "late", "late": "early"}})
        for bad in (df[~early], df[df.window != "late"], df.assign(window="week"),
                    pd.concat([df, df[early]]), swapped):
            with self.assertRaises(ValueError):
                self.load(self.weekly, bad)
        outcomes = self.load(self.results, self.read(self.results))
        windows = self.load(self.weekly, df)
        self.assertTrue(metrics.study_windows_match(outcomes, windows))
        outcomes.loc[outcomes.metric == "Night orders / user", "control"] += 0.1
        self.assertFalse(metrics.study_windows_match(outcomes, windows))


class StreamlitAppSmokeTests(unittest.TestCase):
    def test_core_file_replacement_revalidates_and_hides_badge_on_error(self) -> None:
        from streamlit.testing.v1 import AppTest

        with TemporaryDirectory() as folder:
            source = Path(folder) / metrics.KPI_CSV.name
            valid = metrics.KPI_CSV.read_bytes()
            bad = metrics.load_kpis()
            bad.loc[0, "margin"] += 0.01
            with patch.object(metrics, "KPI_CSV", source):
                app = AppTest.from_file(str(metrics.REPO_ROOT / "dashboard/app.py"), default_timeout=20)
                app.run()
                self.assertTrue(app.error)
                self.assertFalse(app.exception)
                for content in (valid, bad.to_csv(index=False).encode(), b'broken,"', valid):
                    source.write_bytes(content)
                    app.run()
                    self.assertFalse(app.exception)
                    self.assertEqual(bool(app.error), content != valid)
                    html = " ".join(m.value for m in app.markdown)
                    self.assertEqual("Keys and additive totals verified" in html, content == valid)
                    self.assertEqual("z-kpi-grid" in html, content == valid)
                    self.assertNotIn(folder, str([error.value for error in app.error]))

    def test_bad_experiment_file_leaves_overview_available(self) -> None:
        from streamlit.testing.v1 import AppTest

        with TemporaryDirectory() as folder:
            source = Path(folder) / metrics.EXPERIMENT_RESULTS_CSV.name
            source.write_text("metric,unit\nunknown,INR\n", encoding="utf-8")
            with patch.object(metrics, "EXPERIMENT_RESULTS_CSV", source):
                at = AppTest.from_file(str(metrics.REPO_ROOT / "dashboard/app.py"), default_timeout=20).run()
                self.assertFalse(at.exception)
                self.assertFalse(at.error)
                self.assertTrue(at.warning)
                self.assertEqual(len(at.selectbox), 4)
                self.assertEqual(len(at.dataframe), 1)
                data = ExperimentValidationTests.read(metrics.REPO_ROOT / "reports/aggregates" / source.name)
                data.at[0, "difference"] = "0"
                data.to_csv(source, index=False)
                at.run()
                self.assertFalse(at.exception)
                self.assertIn("unavailable", at.warning[0].value)
                self.assertEqual(len(at.dataframe), 1)

    def test_app_renders_and_switches_filters_without_exception(self) -> None:
        from streamlit.testing.v1 import AppTest

        app_path = str(metrics.REPO_ROOT / "dashboard" / "app.py")
        at = AppTest.from_file(app_path, default_timeout=20)
        at.run()
        self.assertFalse(at.exception, f"Initial render failed: {at.exception}")

        # Scenario A values should appear in the rendered HTML cards by default
        html_a = " ".join(m.value for m in at.markdown)
        experiment = [m.value for m in at.tabs[1].markdown]
        self.assertIn("All cities · Night · W1–W8 · All groups", html_a)
        self.assertIn("combined day and night variable contribution result is inconclusive", html_a)
        self.assertFalse(at.error)
        self.assertFalse(at.warning)
        self.assertEqual(len(at.selectbox), 4)
        self.assertEqual(len(at.get("download_button")), 1)
        overview = next(m.value for m in at.markdown if "z-kpi-grid" in m.value)
        self.assertEqual(overview.count("z-kpi-card"), 6)
        self.assertIn("−₹4.53 per ₹100", html_a)
        study = next(m.value for m in at.markdown if "Network-wide study" in m.value)
        for token in ("28.35%", "15-minute", "10-minute"):
            self.assertIn(token, study)
        for token in ("42,000", "Free minus Control", "Δ Night Variable CM", "exploratory",
                      "−0.0477", "[−0.0637, −0.0317]", "5.43e-09", "0.1628", "Inconclusive"):
            self.assertIn(token, html_a)
        for token in ("29,343", "\u20b913,940,154.26", "\u20b9475.08", "\u2212\u20b921.52", "85.72%", "80.31%"):
            self.assertIn(token, html_a)

        # Switch to Scenario B: All / All / 0 / All
        at.selectbox(key="filter_band").select("All")
        at.run()
        self.assertFalse(at.exception, f"Scenario B failed: {at.exception}")
        html_b = " ".join(m.value for m in at.markdown)
        self.assertIn("Contribution was +₹", html_b)
        self.assertIn(study, html_b)
        for token in ("173,726", "\u20b997,003,805.44", "\u20b9558.37", "\u20b977.13", "84.40%", "68.90%"):
            self.assertIn(token, html_b)

        # Switch to Scenario C: Hyderabad / Night / 8 / free_delivery
        at.selectbox(key="filter_city").select("Hyderabad")
        at.selectbox(key="filter_band").select("Night")
        at.selectbox(key="filter_week").select(8)
        at.selectbox(key="filter_arm").select("free_delivery")
        at.run()
        self.assertFalse(at.exception, f"Scenario C failed: {at.exception}")
        html_c = " ".join(m.value for m in at.markdown)
        self.assertEqual(experiment, [m.value for m in at.tabs[1].markdown])
        self.assertIn("Hyderabad · Night · Week 8 · Free delivery", html_c)
        self.assertIn(study, html_c)
        self.assertIn("−₹15.93 per ₹100", html_c)
        for token in ("298", "\u20b9139,744.83", "\u20b9468.94", "\u2212\u20b974.70", "14.96%", "78.19%"):
            self.assertIn(token, html_c)

        # Switch drill-down levels and daily toggle
        at.radio(key="drill_level").set_value("Week")
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(at.dataframe[0].value["Week"].tolist(), [8])
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(at.dataframe[0].value["Week Start"]))
        at.radio(key="drill_level").set_value("Order Date")
        at.radio(key="daily_metric_choice").set_value("Total contribution (\u20b9)")
        at.run()
        self.assertFalse(at.exception)
        detail = at.dataframe[0].value
        self.assertEqual(len(detail), 7)
        self.assertEqual(detail["Orders"].sum(), 298)
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(detail["Order Date"]))
        self.assertEqual(len(at.get("download_button")), 1)

        # Reset button restores Scenario A defaults
        reset_buttons = [b for b in at.button if b.label == "Reset"]
        self.assertGreaterEqual(len(reset_buttons), 1)
        reset_buttons[0].click()
        at.run()
        self.assertFalse(at.exception)
        for name, default in metrics.DEFAULT_FILTERS.items():
            self.assertEqual(at.selectbox(key=f"filter_{name}").value, default)
        self.assertEqual(at.radio(key="drill_level").value, "City")
        self.assertEqual(at.radio(key="daily_metric_choice").value, "CM per order (₹)")
        self.assertEqual(len(at.dataframe[0].value), 4)
        html_reset = " ".join(m.value for m in at.markdown)
        for token in ("29,343", "\u20b913,940,154.26", "\u2212\u20b921.52"):
            self.assertIn(token, html_reset)


if __name__ == "__main__":
    unittest.main()
