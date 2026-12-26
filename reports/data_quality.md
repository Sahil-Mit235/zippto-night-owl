# Zippto Night Owl · Data quality (M1)

## Scope and definitions

The 16-week study began on 3 August 2026. Midnight delivery launched on 28 September at 00:00 IST. Night runs from 00:00 inclusive to 04:00 exclusive. Each distinct event ID represents an order or a refund. The analytical table contains one row per genuine delivered order, including fully refunded deliveries.

## Row reconciliation

| Stage | Rows | Change from previous stage |
| --- | ---: | --- |
| Raw order rows | 340,249 | All source rows |
| Standardised events | 340,249 | Added IST timestamps and canonical cities |
| Unique events | 336,547 | Removed 3,702 excess copies |
| Genuine events | 335,647 | Set aside 900 test events |
| Genuine delivered orders | 316,981 | Excluded 8,661 cancellations and separated 10,005 refunds |
| Refund-reconciled orders | 316,981 | Applied 10,005 linked refunds to deliveries |
| Final analytical orders | 316,981 | Joined assignments and stores |

## Issue register

### Duplicate events

| Comparison | Raw rows involved | Distinct events | Excess copies removed |
| --- | ---: | ---: | ---: |
| All repeated event IDs | 7,404 | 3,702 | 3,702 |
| Exact copies | 2,266 | 1,133 | 1,133 |
| Multiple raw versions | 5,138 | 2,569 | 2,569 |
| Refund subset | 246 | 123 | 123 |

Exact copies match every source field. For IDs with multiple versions, excess counts only the additional versions after collapsing exact copies. Events can appear in both groups. The total includes refunds. The pipeline rejects conflicting business values. After validation, 0 event IDs remain duplicated.

### Other checks

Affected counts use raw rows unless labelled as events. Issues overlap. Unresolved counts refer to the analytical data.

| Issue | Detection method | Affected rows | Corrective action | Unresolved rows | Business impact |
| --- | --- | ---: | --- | ---: | --- |
| City variants | Compare with store city. 20,665 rows have extra spaces | 102,359 | Use the store city | 0 | Consistent city totals |
| Mixed clocks | UTC marker on legacy POS | 102,224 | Convert UTC to IST | 0 | Aligns order placement times |
| Calendar date | Written date differs from IST | 10,423 | Use the IST date | 0 | Correct day and week |
| Night classification | Written clock differs from IST band | 17,710 | Use the IST hour | 0 | Correct night volume |
| Launch classification | IST conversion crosses launch | 201 | Use IST placement | 0 | Correct baseline and launch periods |
| Test events | Test flag set | 900 events | Separate before status filters | 0 | Removes simulated demand |
| Missing customer | Customer join fails on 900 test events | 917 | Require a unique customer on genuine events | 0 | Protects buyer counts |
| Missing assignment | Assignment join fails on 900 test events | 917 | Require a unique assignment on genuine events | 0 | Protects group attribution |
| Discount above positive GMV | 168 test and 0 genuine events | 171 | Isolate tests and validate deliveries | 0 | Prevents invalid discounts |
| Cancellations | Cancelled status after test removal | 8,661 events | Exclude from deliveries | 0 | Avoids overstated GMV |
| Missing duration | Blank minutes, including 0 delivered rows | 18,921 | Require valid minutes on genuine deliveries | 0 | Protects on-time measurement |
| Missing promo code | Empty or whitespace-only code | 280,899 | Flag blanks with a positive discount | 0 | Preserves observed discounts |
| Negative refunds | Genuine refunds with negative GMV | 10,005 events | Subtract the amount from the original order | 0 | Avoids counting refunds as orders |
| Refund matching | Check parent, attributes, time and amount | 10,005 events | Strip only the final -R to match a delivery | 0 | Reconciles gross and net GMV |
| Late refunds | Refund after study end | 36 events | Retain against the original order | 0 | Avoids overstated net GMV |
| Refund timing | Day/night band differs at refund time | 4,303 events | Classify by placement | 0 | Preserves day and night attribution |

## Delivery patterns across all weeks

| Shared assignment | Overlapping pairs | Distinct deliveries involved | Cross-store pairs | Same-second pairs | Same second across stores |
| --- | ---: | ---: | ---: | ---: | ---: |
| Same rider | 36,850 | 64,324 | 31,066 | 36 | 34 |
| Same customer | 364 | 727 | 295 | 0 | 0 |

The inferred window includes placement and excludes the estimated end time (placement plus recorded delivery minutes). Each overlapping pair counts once, including across midnight. Windows touching only at an endpoint are excluded. Overlap alone does not invalidate an order.

| Timing check | Count |
| --- | ---: |
| Rider-days with at least 20 hours between first and last placement on the same IST date | 9,465 |
| Orders before the registration date | 0 |
| Orders on the registration date | 6 |
| Placements from 04:00 to 05:00 IST | 0 |
| Placements from 05:00 to 06:00 IST | 0 |

Dispatch timestamps, routes and shift records are unavailable. Spans and overlaps cannot establish hours worked or rider capacity. Date-only signups cannot establish the sequence within a day. Empty hours alone cannot distinguish closure from missing coverage.

## Promotions on genuine deliveries

| Code | Deliveries | Outside half a paisa | Different after rounding | Benchmark less recorded (₹) |
| --- | ---: | ---: | ---: | ---: |
| NIGHT15 | 5,317 | 0 | 109 | 1.09 |
| SAVE15 | 51,673 | 0 | 767 | 7.67 |
| Total | 56,990 | 0 | 876 | 8.76 |

The screening benchmark is 15% of GMV capped at ₹75. The tolerance applies before rounding. The last two columns use half-up rounding to paise. The promotion rules are undocumented, so recorded discounts are retained. Another 259,991 deliveries have blank codes, including 0 with a positive discount.

## Refund attribution

Of the delivered orders, 66 had full refunds, 9,939 had partial refunds and 306,976 had none. The link checks found 0 unmatched, 0 ambiguous and 0 inconsistent events.

Every linked refund had the same delay from placement (6:00:00, h:mm:ss).

Using refund time in place of order time would change the date for 3,845 linked events, the day/night band for 4,303 and the launch period for 33. These counts overlap.

| Placement period | Above discounted goods | Excess (₹) | Above inferred checkout | Excess (₹) |
| --- | ---: | ---: | ---: | ---: |
| All weeks | 275 | 8,471.56 | 196 | 4,947.26 |
| Since launch | 174 | 5,604.67 | 127 | 3,372.10 |

Discounted goods equal GMV less discount. Inferred checkout adds the delivery fee. Each comparison counts deliveries whose linked refunds exceed that amount and sums only the excess. The groups overlap. Promotion funding and payment settlement are unknown, so these gaps cannot establish cash overpayments.

## Financial impact

| Measure | INR |
| --- | ---: |
| Excess non-test delivered GMV removed with duplicates | 1,967,844.26 |
| Excess refund magnitude removed with duplicates | 40,235.69 |
| Genuine cancelled GMV excluded | 4,844,611.57 |
| Late refund magnitude retained within total refunds | 13,056.92 |
| Delivered GMV | 179,631,206.20 |
| Refund amount | 3,374,553.45 |
| **Net GMV** | **176,256,652.75** |

Net GMV equals delivered GMV less linked refunds. The earlier adjustments describe separate cleaning steps.

## Integrity checks and limitations

- Deliveries span 2026-08-03 to 2026-11-22 across 112 dates in 16 weeks. The order-level comparison found 0 missing or altered deliveries, 0 mapping errors and 0 timing errors. Monetary values reconcile at decimal precision.
- The model retains 42,000 assigned customers, including non-buyers. Historical group labels support baseline checks. Night deliveries from ineligible stores total 0, with 0 night deliveries before launch.
- Unmarked app times are assumed to be IST. Store records supply the authoritative city, reducing 13 raw spellings to 4 cities. Eligibility is assumed constant over the study.
- Refund coverage is limited to recorded events with a terminal -R and a validated parent. Later unobserved refunds could change net GMV.
