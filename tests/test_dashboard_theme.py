"""Check that appearance settings preserve data scope and viewer independence."""
import unittest

from streamlit.testing.v1 import AppTest

from dashboard.charts import DARK, LIGHT, make_weekly_demand_chart
from dashboard.metrics import REPO_ROOT, filter_daily, load_daily, load_kpis
from dashboard.presentation import sparkline, weekly_series


class ThemeTests(unittest.TestCase):
    def test_theme_is_local_to_session_and_reset_keeps_it(self):
        path = str(REPO_ROOT / "dashboard/app.py")
        user = AppTest.from_file(path, default_timeout=20).run()
        self.assertFalse(user.exception)
        self.assertFalse(user.toggle(key="dark_mode").value)
        user.selectbox(key="filter_city").select("Hyderabad")
        user.selectbox(key="filter_week").select(8)
        user.selectbox(key="filter_arm").select("free_delivery")
        user.radio(key="drill_level").set_value("Order Date")
        user.toggle(key="dark_mode").set_value(True).run()
        self.assertFalse(user.exception)
        self.assertEqual(len(user.dataframe[0].value), 7)
        self.assertEqual(user.dataframe[0].value["Orders"].sum(), 298)
        self.assertNotIn('class="z-spark"', "".join(i.value for i in user.markdown))
        other = AppTest.from_file(path, default_timeout=20).run()
        self.assertFalse(other.toggle(key="dark_mode").value)
        next(b for b in user.button if b.label == "Reset").click().run()
        self.assertTrue(user.toggle(key="dark_mode").value)
        self.assertEqual(user.dataframe[0].value["Orders"].sum(), 29343)
        self.assertEqual("".join(i.value for i in user.markdown).count('class="z-spark"'), 6)
        user.toggle(key="dark_mode").set_value(False).run()
        self.assertFalse(user.exception)
        self.assertEqual(user.dataframe[0].value["Orders"].sum(), 29343)

    def test_weekly_charts_preserve_counts(self):
        data = filter_daily(load_daily(), "All", "Night", 0, "All")
        for palette in (LIGHT, DARK):
            chart = make_weekly_demand_chart(data, "Night", palette=palette)
            self.assertEqual(chart.layout.paper_bgcolor, palette.surface)
            self.assertEqual(sum(chart.data[0].y), 29343)
            self.assertNotEqual(chart.layout.font.color, chart.layout.paper_bgcolor)

    def test_sparkline_uses_weekly_unique_buyers(self):
        kpis = load_kpis()
        values = weekly_series(kpis, "Hyderabad", "Night", 0, "free_delivery")
        self.assertEqual(values["orders"][-1], 298)
        self.assertEqual(round(values["repeat_rate"][-1] * 100, 2), 14.96)
        self.assertEqual(weekly_series(kpis, "All", "Night", 1, "All"), {})
        self.assertEqual(sparkline([1, None, 4]), "")
        self.assertIn("polyline", sparkline([1] * 8))
