# Zippto Night Owl

[Live dashboard](https://zippto-night-owl-igk9deukumw8qgqtjgkyr.streamlit.app/) · [12 answers with SQL](reports/business_answers.md) · [Experiment results](reports/experiment_analysis.md) · [Four-week forecast](reports/night_forecast.md)

**Midnight delivery lost ₹21.52 per order across four cities.** In the first eight weeks, 29,343 night deliveries generated ₹1,429,286.57 after rider and packaging costs. Keeping 16 stores open overnight cost ₹2,060,800, leaving a **₹631,513.43 contribution loss**.

**Recommendation.** Keep the ₹25 night fee as the default and pause expansion. Test a minimum-basket waiver in Bengaluru, where the loss was just ₹1.77 per order. In Gurugram and Hyderabad, check which costs would actually disappear before reducing overnight coverage.

## What drove the loss?

| First eight weeks after launch | Day | Night |
| --- | ---: | ---: |
| Delivered orders | 144,383 | 29,343 |
| Average order value | ₹575.30 | ₹475.08 |
| Contribution per order before night store costs | ₹97.17 | ₹48.71 |
| Night store cost per order | ₹0.00 | ₹70.23 |
| **Contribution per order** | **₹97.17** | **−₹21.52** |

Each store averaged **32.75 deliveries per night**. At the observed contribution before store costs, it would take **47.22** to break even. Even charging ₹25 on every waived order would leave a ₹237,663.43 loss if order volume and baskets stayed unchanged.

## Did free delivery build a habit?

The randomised experiment included all 42,000 assigned customers, including those who never ordered. Over eight weeks, the waiver increased night orders per assigned customer by **14.85%** (95% CI 10.09% to 19.83%) and reduced night variable contribution by **₹12.48 per assigned customer**. Shared store costs were excluded from this comparison.

The order lift fell from 22.37% in weeks 1–4 to 7.46% in weeks 5–8. Although 85.72% of night buyers ordered again at night, the study ended before we could measure whether they would keep ordering after the offer ended.

## Explore the analysis

| Question | Evidence |
| --- | --- |
| How did 340,249 raw events become 316,981 genuine deliveries? | [Raw data profile](reports/data_profile.md) · [Cleaning and refund checks](reports/data_quality.md) |
| Which cities came closest to break-even? | [Unit economics](reports/unit_economics.md) · [Cost allocation SQL](sql/07_unit_economics.sql) |
| How were the 12 answers calculated? | [Answer table](reports/business_answers.md) · [Executable queries](sql/08_business_questions.sql) |
| Did the waiver change daytime purchasing? | [Randomised comparison](reports/experiment_analysis.md) · [Night buyers vs other customers](reports/daytime_behavior.md) |
| What if recent demand continues? | [Forecast and backtests](reports/night_forecast.md) · [Weekly estimates](reports/aggregates/night_forecast.csv) |

The study covers 3 August–22 November 2026. Delivery time bands use order placement in IST. Night starts at midnight and ends just before 04:00. The launch date was 28 September.

The cost sheet defines net revenue as `0.22 × (GMV − discounts) + delivery fees`. Contribution subtracts rider, packaging and night store costs, including eligible store-nights with zero orders. Refunds reduce the original order’s net GMV. The unit economics report also shows how deducting refunds from the revenue base changes the result.

## Run the dashboard

The Streamlit and Plotly dashboard runs on the published aggregates alone. From the repository root in an active Python 3.14 virtual environment, run

```sh
python -m pip install -r dashboard/requirements.txt
python -m streamlit run dashboard/app.py
```

Start with **Night** and switch to **All bands** to see how daytime deliveries change the network result. The [dashboard guide](dashboard/README.md) explains the filters, distinct buyer counts and CSV export.

## Reproduce the analysis

Extract the [challenge dataset](#data-source) so that `data/raw/orders.csv`, the other five CSVs, `cost_sheet.json`, `questions.md` and the dataset README sit directly in `data/raw/`. Keep the source files and the local DuckDB database out of Git.

With the dashboard dependencies installed, run these commands from the repository root to rebuild the database, regenerate the reports and aggregate CSVs, and run the default test suite.

```sh
python -m pip install -r requirements.txt
python scripts/profile_data.py
python scripts/run_pipeline.py
python scripts/run_analysis.py
python scripts/run_experiment.py
python scripts/export_dashboard.py
python scripts/forecast_nights.py
python -m unittest discover -s tests -v
```

The pipeline writes `data/interim/zippto.duckdb`. Run the [business queries](sql/08_business_questions.sql) against this database after the analysis step. Tests that require private inputs are opt-in.

## Data source

The dataset was provided as part of the India AI Open 2026 challenge and contains 16 weeks of order, customer, store, rider and experiment assignment data.

[Download dataset (v1.1)](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797833337810-zippto_night_owl_v1.1.zip)