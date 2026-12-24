-- Q01 | Genuine deliveries over all 16 weeks
SELECT count(*) AS delivered_orders
FROM analytics.orders;

-- Q02 | Net GMV by city since launch, ranked
SELECT dense_rank() OVER (ORDER BY sum(net_gmv) DESC) AS city_rank,
       city, sum(net_gmv) AS net_gmv
FROM analytics.orders
WHERE is_post_launch
GROUP BY city
ORDER BY city_rank, city;

-- Q03 | Night share of deliveries since launch
SELECT 100.0 * count(*) FILTER (WHERE is_night) / nullif(count(*), 0) AS night_share_pct
FROM analytics.orders
WHERE is_post_launch;

-- Q04 | Average order value since launch
SELECT hour_band, sum(gmv) / nullif(count(*), 0) AS aov
FROM analytics.orders
WHERE is_post_launch
GROUP BY hour_band
ORDER BY hour_band;

-- Q05 | On-time rate against the actual promise since launch
SELECT hour_band, 100.0 * count(*) FILTER (WHERE delivered_minutes <= promised_minutes)
                  / nullif(count(*), 0) AS on_time_pct
FROM analytics.orders
WHERE is_post_launch
GROUP BY hour_band
ORDER BY hour_band;

-- Q06 | Contribution per delivery since launch, including idle store costs
SELECT hour_band, margin_per_order
FROM analytics.profitability
WHERE is_post_launch AND breakdown = 'band'
ORDER BY hour_band;

-- Q07 | Lowest night contribution per delivery since launch
SELECT city, margin_per_order
FROM analytics.profitability
WHERE is_post_launch AND breakdown = 'city_band' AND hour_band = 'Night'
  AND margin_per_order IS NOT NULL
QUALIFY dense_rank() OVER (ORDER BY margin_per_order) = 1
ORDER BY city;

-- Q08 | Repeat rate among night buyers since launch
WITH buyers AS (
    SELECT customer_id, count(*) AS night_orders
    FROM analytics.orders
    WHERE is_post_launch AND is_night
    GROUP BY customer_id
)
SELECT count(*) FILTER (WHERE night_orders >= 2) AS repeat_buyers,
       count(*) AS night_buyers, 100.0 * repeat_buyers / nullif(night_buyers, 0) AS repeat_pct
FROM buyers;

-- Q09 | Refunded GMV as a share of original GMV since launch
SELECT hour_band, 100.0 * sum(refund_amount) / nullif(sum(gmv), 0) AS refund_pct
FROM analytics.orders
WHERE is_post_launch
GROUP BY hour_band
ORDER BY hour_band;

-- Q10 | Duplicate excess rows removed across all raw events
SELECT coalesce(sum(source_row_count - 1), 0) AS removed_rows
FROM staging.orders_deduplicated;

-- Q11 | UTC-marked raw rows before any exclusions
SELECT count(*) FILTER (WHERE ends_with(created_at, 'Z')) AS utc_rows
FROM raw.orders;

-- Q12 | Night deliveries per assigned user since launch and lift relative to control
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
