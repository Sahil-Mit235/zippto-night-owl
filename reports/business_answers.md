# Zippto Night Owl · Business answers (M3)

Launch began on 28 September 2026. Night covers 00:00 inclusive to 04:00 exclusive IST by order placement.
Deliveries include fully refunded orders. Q12 retains every assigned customer and reports observed rates.

| No. | Business question | Answer | Query |
| --- | --- | --- | --- |
| Q01 | Genuine deliveries over all 16 weeks | 316,981 | [SQL](#q01) |
| Q02 | Net GMV by city since launch, ranked | 1. Bengaluru ₹32,123,771.74<br>2. Mumbai ₹29,164,027.49<br>3. Gurugram ₹17,017,372.66<br>4. Hyderabad ₹16,815,852.52 | [SQL](#q02) |
| Q03 | Night share of deliveries since launch | 16.89% | [SQL](#q03) |
| Q04 | Average order value since launch | Day ₹575.30<br>Night ₹475.08 | [SQL](#q04) |
| Q05 | On-time rate against the actual promise since launch | Day 66.58%<br>Night 80.31% | [SQL](#q05) |
| Q06 | Contribution per delivery since launch, including idle store costs | Day ₹97.17<br>Night -₹21.52 | [SQL](#q06) |
| Q07 | Lowest night contribution per delivery since launch | Hyderabad -₹52.14 | [SQL](#q07) |
| Q08 | Repeat rate among night buyers since launch | 85.72% (7,687 of 8,968 night buyers) | [SQL](#q08) |
| Q09 | Refunded GMV as a share of original GMV since launch | Day 1.81%<br>Night 2.72% | [SQL](#q09) |
| Q10 | Duplicate excess rows removed across all raw events | 3,702 | [SQL](#q10) |
| Q11 | UTC-marked raw rows before any exclusions | 102,224 | [SQL](#q11) |
| Q12 | Night deliveries per assigned user since launch and lift relative to control | Free delivery 0.746706, control 0.650129. Lift 14.85% | [SQL](#q12) |

## Executable DuckDB queries

Run these queries against the local database after the economics refresh.

### Q01

```sql
SELECT count(*) AS delivered_orders
FROM analytics.orders;
```

### Q02

```sql
SELECT dense_rank() OVER (ORDER BY sum(net_gmv) DESC) AS city_rank,
       city, sum(net_gmv) AS net_gmv
FROM analytics.orders
WHERE is_post_launch
GROUP BY city
ORDER BY city_rank, city;
```

### Q03

```sql
SELECT 100.0 * count(*) FILTER (WHERE is_night) / nullif(count(*), 0) AS night_share_pct
FROM analytics.orders
WHERE is_post_launch;
```

### Q04

```sql
SELECT hour_band, sum(gmv) / nullif(count(*), 0) AS aov
FROM analytics.orders
WHERE is_post_launch
GROUP BY hour_band
ORDER BY hour_band;
```

### Q05

```sql
SELECT hour_band, 100.0 * count(*) FILTER (WHERE delivered_minutes <= promised_minutes)
                  / nullif(count(*), 0) AS on_time_pct
FROM analytics.orders
WHERE is_post_launch
GROUP BY hour_band
ORDER BY hour_band;
```

### Q06

```sql
SELECT hour_band, margin_per_order
FROM analytics.profitability
WHERE is_post_launch AND breakdown = 'band'
ORDER BY hour_band;
```

### Q07

```sql
SELECT city, margin_per_order
FROM analytics.profitability
WHERE is_post_launch AND breakdown = 'city_band' AND hour_band = 'Night'
  AND margin_per_order IS NOT NULL
QUALIFY dense_rank() OVER (ORDER BY margin_per_order) = 1
ORDER BY city;
```

### Q08

```sql
WITH buyers AS (
    SELECT customer_id, count(*) AS night_orders
    FROM analytics.orders
    WHERE is_post_launch AND is_night
    GROUP BY customer_id
)
SELECT count(*) FILTER (WHERE night_orders >= 2) AS repeat_buyers,
       count(*) AS night_buyers, 100.0 * repeat_buyers / nullif(night_buyers, 0) AS repeat_pct
FROM buyers;
```

### Q09

```sql
SELECT hour_band, 100.0 * sum(refund_amount) / nullif(sum(gmv), 0) AS refund_pct
FROM analytics.orders
WHERE is_post_launch
GROUP BY hour_band
ORDER BY hour_band;
```

### Q10

```sql
SELECT coalesce(sum(source_row_count - 1), 0) AS removed_rows
FROM staging.orders_deduplicated;
```

### Q11

```sql
SELECT count(*) FILTER (WHERE ends_with(created_at, 'Z')) AS utc_rows
FROM raw.orders;
```

### Q12

```sql
WITH user_orders AS (
    SELECT customer_id, count(*) AS deliveries
    FROM analytics.orders
    WHERE is_post_launch AND is_night
    GROUP BY customer_id
), rates AS (
    SELECT u.experiment_group, sum(coalesce(o.deliveries, 0)) / nullif(count(*), 0) AS per_user
    FROM analytics.assigned_users u LEFT JOIN user_orders o USING (customer_id)
    GROUP BY u.experiment_group
)
SELECT max(per_user) FILTER (WHERE experiment_group = 'free_delivery') AS free_delivery,
       max(per_user) FILTER (WHERE experiment_group = 'control') AS control,
       100.0 * (free_delivery - control) / nullif(control, 0) AS lift_pct
FROM rates;
```
