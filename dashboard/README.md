# Zippto Night Owl dashboard

[Open the live dashboard](https://zippto-night-owl-igk9deukumw8qgqtjgkyr.streamlit.app/) · [Project overview](../README.md)

The Streamlit dashboard covers the first eight launch weeks, 28 September–22 November 2026 (IST). It runs entirely on reviewed CSVs in `reports/aggregates/`. No database, private records or credentials are needed.

## Run locally

From the repository root with a Python 3.14 virtual environment active, run

```sh
python -m pip install -r dashboard/requirements.txt
python -m streamlit run dashboard/app.py
```

## Display options

The header switch changes the entire dashboard between light and dark mode. It applies to this browser session. Reset restores the overview controls and leaves the theme unchanged.

With all weeks selected, each KPI includes a small line showing weeks 1–8 for the chosen city, band and experiment group. Each line uses its own scale. The headline number covers the whole selection. For example, a customer with one order in each of two weeks is a repeat buyer across both weeks but may be a one-time buyer in each week. A single-week selection hides the lines.

## Reading the dashboard

- **Overview** uses one exact row from `dashboard_kpis.csv` for each City, Hour Band, Launch Week and Experiment Group selection. Repeat rates use distinct buyers within that selection.
- **Performance Breakdown** groups `dashboard_daily.csv` by city, week or order date. Contribution sums margin less idle cost. Unallocated store costs apply only to All groups. The CSV download follows the active breakdown. Reset restores the network night view, City breakdown and daily contribution per order.
- **Experiment** is independent of the overview filters. The ITT estimates in `experiment_results.csv` cover all 42,000 assigned users. Deltas are Free minus Control. Significance uses Holm correction within each outcome family. Weekly tests in `weekly_effects.csv` are exploratory. Orders per buyer and the buyer minus non-buyer comparisons in `daytime_comparisons.csv` are descriptive.
- **Fixed study context** includes the [common 10-minute threshold](../reports/unit_economics.md) and the [early-versus-late interaction](../reports/experiment_analysis.md). Review these figures if the study changes.

## Validation

On rerun, changed CSV content invalidates the corresponding cache. The app checks all 405 KPI keys, the complete daily grid, dates, numeric ranges and buyer consistency across assignments. It reconciles orders, on-time counts, gross GMV and contribution for every selection. Daily totals alone cannot verify distinct buyers. Missing or invalid core data blocks the overview and its verification badge. Optional study files fail separately.

The app checks study keys, all weekly and four-week windows, contrasts, lift, confidence intervals and probabilities. It checks Holm adjustments against the original family sizes. A zero treatment with a positive control gives −100% lift without a log-ratio interval. Lift is undefined for a nonpositive control or a negative treatment.

**Inactive segments.** The export groups observed orders. A completely inactive segment may have no KPI or daily row even when idle costs exist. The app requires the full grid of 405 selections and 896 daily activity rows and stops on missing keys. It never assumes a missing segment has zero cost.

```sh
python -m unittest discover -s tests -p "test_streamlit_dashboard.py"
python -m unittest discover -s tests -p "test_dashboard_theme.py"
```

For the dashboard suite including independent SQL and buyer-count checks, use PowerShell with the project dependencies and local analytical database available.

```powershell
$env:ZIPPTO_DASHBOARD_INTEGRATION = "1"
python -m unittest discover -s tests -p "test_*dashboard*.py"
```

## Streamlit Community Cloud

The live app uses `dashboard/app.py` and the dependencies in `dashboard/requirements.txt`. It reads five aggregate CSVs from `reports/aggregates/`. The separate [forecast](../reports/night_forecast.md) uses its own output file.

To check a deployment, open the public link in a signed-out browser. In **Overview**, compare these selections, then test both themes, Reset and a CSV download.

| City | Hour band | Launch week | Experiment group | Orders | Contribution per order |
| --- | --- | --- | --- | ---: | ---: |
| All cities | Night | All weeks | All groups | 29,343 | −₹21.52 |
| All cities | All bands | All weeks | All groups | 173,726 | ₹77.13 |
| Hyderabad | Night | Week 8 | Free delivery | 298 | −₹74.70 |

The Experiment tab should retain all 42,000 assignments under every selection. Keep raw records, local databases and credentials outside the deployment.
