# Night delivery forecast

Across the four cities, the forecast is **3,538 delivered orders per week** or **14,152 deliveries over four weeks**. The data end on 22 November 2026.

This estimate assumes the same 16 eligible stores, nightly hours (00:00–04:00 IST) and experiment fee policy. It does not estimate demand if everyone pays a delivery fee.

| Week beginning | Week ending | Night orders |
| --- | --- | ---: |
| 23 Nov 2026 | 29 Nov 2026 | 3,538 |
| 30 Nov 2026 | 06 Dec 2026 | 3,538 |
| 07 Dec 2026 | 13 Dec 2026 | 3,538 |
| 14 Dec 2026 | 20 Dec 2026 | 3,538 |

## How the baseline was selected

Night deliveries in launch weeks 1–8 were 3,946, 3,766, 3,791, 3,560, 3,538, 3,637, 3,567, 3,538.

Each candidate predicts the mean of the most recent available weeks. For weeks 5–8, the rolling check uses only observations before each target week. The fixed check uses only weeks 1–4 to forecast all four target weeks at once. The fixed check most closely matches this planning horizon. It has only one forecast origin and shares the same targets as the rolling check.

| Trailing window | Rolling MAE (orders/week) | Fixed MAE (orders/week) |
| --- | ---: | ---: |
| 1 | 55 | 32 |
| 2 | 77.5 | 105.5 |
| 4 | 89.125 | 195.75 |

The 1-week window minimised rolling mean absolute error (MAE). The forecast holds that level constant until a new observation is available. With just four evaluation weeks used for model selection, future error remains uncertain.

Restricting the rolling check to weeks 6–8 gives a weekly MAE of 66.00 orders for the last week and 42.92 for the four-week mean. This illustrates how much the choice of test weeks can matter.

## Demand scenarios

Free delivery lifted orders per assigned user by 22.37% in weeks 1–4 and 7.46% in weeks 5–8. The final observed week already reflects recent demand. The baseline assumes no further change. The experiment cannot tell us how long the effect will last.

| Assumption | Four-week orders | Orders per store-night |
| --- | ---: | ---: |
| Both groups at the recent control rate | 13,764 | 30.72 |
| Selected baseline | 14,152 | 31.59 |
| Repeat the last four weeks | 14,280 | 31.88 |

The first scenario applies the weeks 5–8 control rate (6,850 orders among 20,902 assigned customers) to all 42,000 customers. These scenarios illustrate possible volumes. They do not provide a prediction interval or estimate the effect of withdrawing the offer.

## Break-even volume

At ₹2,300 per store-night and ₹48.71 of variable contribution per order, break-even requires 47.22 deliveries per store-night. Across 448 store-nights the minimum is **21,154 orders**, calculated before rounding the unit figures. Reaching that volume requires **7,002 more orders** (49.48% above forecast). This comparison holds contribution per order constant. Changes in the mix of paid and waived orders can move the threshold. See [unit economics](unit_economics.md).

Run `python scripts/forecast_nights.py` from the repository root. The script uses `dashboard_daily.csv` and `experiment_results.csv` in `reports/aggregates/`.
