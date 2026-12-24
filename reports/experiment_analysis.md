# Zippto Night Owl · Free-delivery experiment (M4)

## Decision and design

Compared with control, free delivery changed night orders by **+0.0966** and night variable contribution by **INR -12.48** per assigned customer. The additional orders did not cover the lost fees. Keep paid delivery as the default while testing a targeted offer.

The intention-to-treat comparison uses original assignment over 28 September through 22 November 2026. Night covers 00:00 inclusive to 04:00 exclusive IST at placement. Genuine deliveries include fully refunded orders. The comparison period before launch begins 3 August. The customer is the unit of assignment and inference.

All 42,000 assigned customers enter each of eight weeks (336,000 customer-weeks). Inactive weeks have zero outcomes. Order counts and financial totals reconcile to Phase 3. The unrounded night rates and lift match Q12 exactly.

## Randomisation checks

| Assignment | Customers | Share |
| --- | --- | --- |
| Control | 20,902 | 49.77% |
| Free delivery | 21,098 | 50.23% |

Against an expected equal split, the two-sided score test gives p = 0.3389, with no clear sample ratio mismatch. All assignments occurred on 2026-09-28. Off-launch assignments 0, duplicate IDs 0, conflicting assignments 0.

| Baseline measure | Control | Free | Absolute SMD | p | Holm p |
| --- | --- | --- | --- | --- | --- |
| Tenure at launch (days) | 256.569 | 253.617 | 0.0255 | 0.0088 | 0.0619 |
| Pre-launch orders | 3.414 | 3.408 | 0.0021 | 0.8257 | 1.0000 |
| Pre-launch active (%) | 85.767 | 86.819 | 0.0306 | 0.0017 | 0.0138 |
| Pre-launch GMV (INR) | 1,972.911 | 1,961.779 | 0.0061 | 0.5337 | 1.0000 |
| Bengaluru (%) | 34.059 | 34.387 | 0.0069 | 0.4784 | 1.0000 |
| Gurugram (%) | 18.171 | 17.675 | 0.0129 | 0.1853 | 1.0000 |
| Hyderabad (%) | 17.850 | 17.665 | 0.0048 | 0.6203 | 1.0000 |
| Mumbai (%) | 29.921 | 30.273 | 0.0077 | 0.4311 | 1.0000 |

Absolute standardised differences divide the mean gap by the root mean of the two arm variances. The largest is 0.0306. After Holm correction, Pre-launch active (%) differs at the 5% level. Observed balance cannot prove the allocation mechanism.

### Recorded night fees

| Assignment | Deliveries | Fee range (INR) | Exceptions | Affected customers |
| --- | --- | --- | --- | --- |
| Control | 13,589 | 25.00 | 0 | 0 |
| Free delivery | 15,754 | 0.00 | 0 | 0 |

Exceptions are charged free-delivery orders or waived control orders. Every customer stays in their assigned arm. Fees only reveal compliance on completed deliveries. Offer visibility to non-buyers is unknown.

## Primary outcomes

| Outcome | Unit | Control | Free | Difference | Lift % | 95% CI for difference | p | Holm p |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Night orders / user | orders | 0.6501 | 0.7467 | 0.0966 | 14.85 | [0.0670, 0.1262] | 1.64e-10 | 1.64e-10 |
| Night variable contribution / user | INR | 40.30 | 27.82 | -12.48 | -30.96 | [-14.16, -10.80] | 4.11e-48 | 8.23e-48 |

The log-ratio 95% interval for night order lift is **[10.09%, 19.83%]**.

## Secondary outcomes

| Outcome | Unit | Control | Free | Difference | Lift % | 95% CI for difference | p | Holm p |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Night conversion | % | 21.1750 | 21.5281 | 0.3531 | 1.67 | [-0.4307, 1.1369] | 0.3773 | 1.0000 |
| Night orders / night buyer | orders | 3.0703 | 3.4685 | 0.3982 | 12.97 | [0.3292, 0.4673] | 1.36e-29 | 1.49e-28 |
| Night AOV | INR | 474.54 | 475.54 | 0.99 | 0.21 | [-4.21, 6.19] | 0.7081 | 1.0000 |
| Night GMV / user | INR | 308.51 | 355.09 | 46.57 | 15.10 | [32.03, 61.11] | 3.44e-10 | 3.44e-09 |
| Night delivery fees / user | INR | 16.25 | 0.00 | -16.25 | -100.00 | [-16.75, -15.76] | <1e-300 | <1e-300 |
| Night refund rate | % | 2.7349 | 2.7048 | -0.0301 | -1.10 | [-0.3841, 0.3240] | 0.8678 | 1.0000 |
| Night variable contribution / order | INR | 61.99 | 37.26 | -24.73 | -39.89 | [-25.87, -23.59] | <1e-300 | <1e-300 |
| Night allocated contribution / order | INR | -8.31 | -32.91 | -24.60 | — | [-26.17, -23.03] | 6.34e-207 | 8.24e-206 |
| Night allocated contribution / user | INR | -5.41 | -24.58 | -19.17 | — | [-20.50, -17.84] | 6.92e-176 | 8.31e-175 |
| Combined variable contribution / user | INR | 371.84 | 364.37 | -7.47 | -2.01 | [-13.77, -1.16] | 0.0203 | 0.1628 |
| Combined allocated contribution / user | INR | 326.13 | 311.97 | -14.16 | -4.34 | [-20.39, -7.93] | 8.41e-06 | 7.57e-05 |
| Day conversion | % | 86.5324 | 86.5722 | 0.0398 | 0.05 | [-0.6128, 0.6924] | 0.9049 | 1.0000 |
| Day orders / user | orders | 3.4213 | 3.4539 | 0.0326 | 0.95 | [-0.0260, 0.0912] | 0.2752 | 1.0000 |
| Day GMV / user | INR | 1,963.94 | 1,991.34 | 27.40 | 1.39 | [-7.69, 62.48] | 0.1259 | 0.7554 |
| Day variable contribution / user | INR | 331.54 | 336.55 | 5.01 | 1.51 | [-1.07, 11.09] | 0.1062 | 0.7433 |

Differences are free delivery minus control. Conversion means at least one delivery in the band. Rate differences and intervals use percentage points. Lift is omitted for nonpositive control values or negative treatment estimates. A dash also marks undefined inference.

The night conversion gap was 0.353 percentage points (95% CI [-0.431, 1.137]). Orders per night buyer condition on purchase after assignment. This contrast is descriptive. AOV, refund amount divided by original GMV and per-order margins reflect the mix of realised orders. They do not identify a change for a fixed set of purchasers.

### Inference and sensitivity

Large arms support two-sided normal tests with separate customer-level sample variances, including binary conversion. For ratios of totals, the delta method uses each customer's numerator minus the arm ratio times their denominator, divided by the mean denominator. Intervals are pointwise 95%. Holm adjustment controls family-wise error separately for the two primary outcomes, the secondary outcomes and baseline checks at 5%. In the aggregate CSV files, p-values below 1e-300 are stored at that lower bound.

An exploratory adjustment fits separate linear models by arm, centred at the pooled baseline mean, with HC2 robust errors. Covariates are customer city, tenure, prior activity, deliveries and GMV. The unadjusted comparison remains primary.

| Adjusted primary outcome | Difference | 95% CI | p |
| --- | --- | --- | --- |
| Night orders / user | 0.0969 | [0.0673, 0.1265] | 1.49e-10 |
| Night variable contribution / user | -12.4925 | [-14.1715, -10.8134] | 3.62e-48 |

## Persistence

| Week | Control conv. % | Free conv. % | Δ pp | Control orders/user | Free orders/user | Δ orders/user | Lift % | 95% CI for Δ orders | p |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 6.61 | 8.57 | 1.96 | 0.07937 | 0.10840 | 0.02903 | 36.57 | [0.02224, 0.03582] | 5.44e-17 |
| 2 | 6.75 | 8.14 | 1.40 | 0.07889 | 0.10034 | 0.02145 | 27.19 | [0.01491, 0.02799] | 1.29e-10 |
| 3 | 7.09 | 7.67 | 0.58 | 0.08511 | 0.09536 | 0.01025 | 12.05 | [0.00365, 0.01685] | 0.0023 |
| 4 | 6.75 | 7.48 | 0.74 | 0.07904 | 0.09044 | 0.01140 | 14.42 | [0.00511, 0.01769] | 0.0004 |
| 5 | 6.78 | 7.31 | 0.53 | 0.08014 | 0.08830 | 0.00817 | 10.19 | [0.00185, 0.01448] | 0.0112 |
| 6 | 6.89 | 7.54 | 0.65 | 0.08148 | 0.09167 | 0.01019 | 12.51 | [0.00381, 0.01657] | 0.0017 |
| 7 | 6.77 | 7.19 | 0.42 | 0.08186 | 0.08797 | 0.00611 | 7.47 | [-0.00031, 0.01253] | 0.0619 |
| 8 | 7.17 | 6.92 | -0.24 | 0.08425 | 0.08423 | -0.00002 | -0.03 | [-0.00632, 0.00627] | 0.9940 |
| 1–4 | 17.08 | 18.61 | 1.53 | 0.32241 | 0.39454 | 0.07213 | 22.37 | [0.05491, 0.08935] | 2.19e-16 |
| 5–8 | 17.34 | 17.60 | 0.26 | 0.32772 | 0.35217 | 0.02445 | 7.46 | [0.00800, 0.04089] | 0.0036 |

Four-week rows use cumulative orders and any purchase during the window. Weekly contrasts are exploratory. The formal comparison subtracts weeks 1–4 from weeks 5–8 within each customer, then compares the two arm means.

Control changed by 0.0053 orders per user and free delivery by -0.0424. The interaction is **-0.0477** (95% CI [-0.0637, -0.0317], two-sided p = 5.43e-09). The demand effect weakened. Eight weeks cannot establish novelty as the cause, habit formation or retention after withdrawal.

## Commercial implications

Night fees changed by INR -16.25 per assigned customer. The remaining variable components changed by INR 3.78. Combined day and night variable contribution changed by INR -7.47 (Holm p = 0.1628). This combined result is inconclusive after adjustment for secondary comparisons.

Variable contribution follows the official goods margin, discount, fee, rider and packaging formula. Fixed operating costs are shared. Allocated margins use the pooled store-night shares and are descriptive, with uncertainty conditional on the observed allocation. Idle costs stay at network level. Reallocating fixed costs between groups creates no direct savings.

Customer-level uncertainty assumes independent customers. Shared capacity, congestion or household spillovers could violate this. Test a capped or minimum-basket waiver against paid delivery, with a longer follow-up after withdrawal. Predefine combined contribution per assigned customer as the decision metric and monitor capacity by store.
