# Zippto Night Owl

[**Live dashboard**](https://zippto-night-owl-igk9deukumw8qgqtjgkyr.streamlit.app/) · [**Business report & CFO memo**](reports/Zippto_Night_Owl_Final.pdf) · [**12 answers with SQL**](reports/business_answers.md) · [**Forecast**](reports/night_forecast.md)

**Night delivery lost ₹21.52 per order.** Across 29,343 night deliveries in four cities, contribution averaged ₹48.71 after rider and packaging costs. Keeping stores open overnight cost another ₹70.23 per order. The gap added up to **₹631,513.43 over eight weeks**.

**Recommendation** — Keep the ₹25 night fee as the default and pause expansion. Test a minimum-basket waiver in Bengaluru, where the loss was ₹1.77 per order. In Gurugram and Hyderabad, check which costs would disappear before reducing coverage. The one-page CFO memo is on **page 2** of the report.

[![Night delivery dashboard showing the contribution loss in each city and the eight-week demand trend](assets/screenshots/dashboard-overview.jpg)](https://zippto-night-owl-igk9deukumw8qgqtjgkyr.streamlit.app/)

## What drove the loss?

| First eight weeks after launch | Day | Night |
| --- | ---: | ---: |
| Delivered orders | 144,383 | 29,343 |
| Average order value | ₹575.30 | ₹475.08 |
| Contribution per order before night store costs | ₹97.17 | ₹48.71 |
| Night store cost per order | ₹0.00 | ₹70.23 |
| **Contribution per order** | **₹97.17** | **−₹21.52** |

Across 16 stores and 56 nights, the network averaged **32.75 deliveries per store-night**. At the observed contribution before store costs, it would take **47.22** to break even. Even charging ₹25 on every waived order would leave a ₹237,663.43 loss if order volume and baskets stayed unchanged.

## Did free delivery build a habit?

The randomised experiment included all 42,000 assigned customers, including those who never ordered. Over eight weeks, the waiver increased night orders per assigned customer by **14.85%** (95% CI 10.09% to 19.83%) and reduced night variable contribution by **₹12.48 per assigned customer**. Shared store costs were excluded from this comparison.

The [experiment](reports/experiment_analysis.md) showed that the lift fell from **22.37%** in weeks 1–4 to **7.46%** in weeks 5–8. Of the 8,968 night buyers, 85.72% ordered at least twice. The study includes no follow-up after offer withdrawal, so lasting habit formation remains an open question.

[![Experiment tab showing the 14.85% order lift, the ₹12.48 decline in night variable contribution per user and the narrowing weekly gap](assets/screenshots/experiment-analysis.jpg)](https://zippto-night-owl-igk9deukumw8qgqtjgkyr.streamlit.app/)

*Open the dashboard and select Experiment to see all 42,000 assignments. The Overview filters apply only to the operational results.*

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

## How the analysis works

```mermaid
flowchart TD
    A["Six CSV files"] --> B["DuckDB · match store cities and convert clocks to IST"]
    B --> C["Deduplicate events, exclude tests and link refunds"]
    C --> D["316,981 deliveries and 42,000 assigned users"]
    D --> E["Order economics"]
    F["Cost sheet"] --> E
    E --> L["12 business answers"]
    E --> G["Customer-level fee experiment"]
    E --> H["Daily and KPI exports"]
    G --> I["Experiment exports"]
    H --> M["Five aggregate CSVs"]
    I --> M
    M --> J["Streamlit dashboard"]
    M --> K["Four-week forecast"]
```

| Stage | Implementation |
| --- | --- |
| Cleaning and reconciliation | Python and DuckDB [SQL stages 01–06](sql/) validate raw events and preserve original placement times. |
| Economics and inference | [Cost allocation](sql/07_unit_economics.sql) includes every eligible store-night. [Statistical tests](scripts/experiment_stats.py) use customer-level comparisons and Holm adjustment. |
| Dashboard and forecast | [Streamlit and Plotly](dashboard/README.md) read five aggregate CSVs. The [forecast](scripts/forecast_nights.py) uses daily counts and experiment data to compare demand scenarios. |

## Run the dashboard

The dashboard reads the public aggregates in this repository. It needs no raw data, database or credentials.

**Locally** — In a Python 3.14 virtual environment, run these commands from the repository root.

```sh
python -m pip install -r dashboard/requirements.txt
python -m streamlit run dashboard/app.py
```

**Codespaces** — The [development container](.devcontainer/devcontainer.json) installs both sets of dependencies during creation. Once setup finishes, run `python -m streamlit run dashboard/app.py` in its terminal and open the preview on port 8501.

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