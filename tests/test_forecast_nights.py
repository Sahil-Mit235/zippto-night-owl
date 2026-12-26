"""Check the forecast against the committed public aggregate export."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import csv
import unittest

from scripts.forecast_nights import DATA, build, forecast, weekly_orders


class ForecastTests(unittest.TestCase):
    def test_observed_weekly_totals(self):
        values = weekly_orders(DATA / "dashboard_daily.csv")
        self.assertEqual(values, [3946, 3766, 3791, 3560, 3538, 3637, 3567, 3538])
        self.assertEqual(sum(values), 29343)
        scores, best, expected = forecast(values)
        self.assertEqual(scores, [(55, 1, 32), (77.5, 2, 105.5), (89.125, 4, 195.75)])
        self.assertEqual((best, 4 * expected), (1, 14152))

    def test_only_prior_observations_in_predictions(self):
        scores, _, _ = forecast([1, 2, 3, 4, 10, 10, 10, 10])
        self.assertEqual(scores[0], (1.5, 1, 6))
        self.assertEqual(scores[1], (2.375, 2, 6.5))

    def test_invalid_history(self):
        for values in ([0]*7, [1]*9, [1]*7 + [-1]):
            with self.assertRaises(ValueError):
                forecast(values)

    def test_incomplete_or_repeated_cells(self):
        lines = (DATA / "dashboard_daily.csv").read_text().splitlines()
        i = next(i for i, row in enumerate(lines) if ",Night," in row)
        with TemporaryDirectory() as temp:
            path = Path(temp) / "input.csv"
            for rows in (lines[:i]+lines[i+1:], lines+[lines[i]]):
                path.write_text("\n".join(rows))
                with self.assertRaises(ValueError):
                    weekly_orders(path)

    def test_dates_and_reproduction(self):
        with TemporaryDirectory() as temp:
            data = Path(temp) / "aggregates"
            data.mkdir()
            for name in ("dashboard_daily.csv", "experiment_results.csv"):
                (data / name).write_bytes((DATA / name).read_bytes())
            build(data)
            outputs = [data / "night_forecast.csv", data.parent / "night_forecast.md"]
            before = [p.read_bytes() for p in outputs]
            build(data)
            self.assertEqual(before, [p.read_bytes() for p in outputs])
            with outputs[0].open() as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["week_start"], "2026-11-23")
            self.assertEqual(rows[-1]["week_end"], "2026-12-20")

    def test_wrong_week_start(self):
        with (DATA / "dashboard_daily.csv").open(newline="") as raw:
            rows = list(csv.DictReader(raw))
        next(row for row in rows if row["band"] == "Night")["week_start"] = "2026-10-01"
        with TemporaryDirectory() as temp:
            path = Path(temp) / "daily.csv"
            with path.open("w", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=rows[0].keys())
                writer.writeheader()
                writer.writerows(rows)
            with self.assertRaisesRegex(ValueError, "week_start"):
                weekly_orders(path)

    def test_stale_cost_assumption(self):
        with TemporaryDirectory() as temp:
            data = Path(temp) / "aggregates"
            data.mkdir()
            for name in ("dashboard_daily.csv", "experiment_results.csv"):
                (data / name).write_bytes((DATA / name).read_bytes())
            with patch("scripts.forecast_nights.STORES", 15):
                with self.assertRaisesRegex(ValueError, "fixed costs"):
                    build(data)
            self.assertFalse((data / "night_forecast.csv").exists())

    def test_scenarios_and_break_even(self):
        with TemporaryDirectory() as temp:
            data = Path(temp) / "aggregates"
            data.mkdir()
            for name in ("dashboard_daily.csv", "experiment_results.csv"):
                (data / name).write_bytes((DATA / name).read_bytes())
            build(data)
            report = (data.parent / "night_forecast.md").read_text(encoding="utf-8")
            for value in ("13,764 | 30.72", "14,152 | 31.59", "14,280 | 31.88",
                          "21,154 orders", "7,002 more orders", "49.48%", "22.37%", "7.46%"):
                self.assertIn(value, report)
