CREATE SCHEMA IF NOT EXISTS analytics;

-- Reject repeated keys (including conflicting assignments) before joining to orders.
-- Stage 02 already enforces unique, nonblank store keys.
SELECT CASE
    WHEN EXISTS (SELECT customer_id FROM raw.experiment_assignment GROUP BY customer_id HAVING count(*) > 1)
        THEN error('Duplicate or conflicting experiment assignments')
    WHEN EXISTS (SELECT customer_id FROM raw.customers GROUP BY customer_id HAVING count(*) > 1)
        THEN error('Duplicate customer keys')
    ELSE true END;

-- Assignment defines the population independently of purchases.
CREATE OR REPLACE TABLE analytics.assigned_users AS
SELECT a.customer_id, c.city AS customer_city,
       try_strptime(c.signup_date, '%Y-%m-%d')::DATE AS signup_date,
       a.experiment_group, try_strptime(a.assigned_at, '%Y-%m-%d')::DATE AS assigned_at
FROM raw.experiment_assignment a
LEFT JOIN raw.customers c USING (customer_id);

-- Use placement time in IST throughout. Pre-launch group labels support baseline comparisons only.
CREATE OR REPLACE TABLE analytics.orders AS
WITH placements AS (
    SELECT d.order_id, d.customer_id, d.store_id, d.rider_id,
           d.city_standard AS city, d.event_at_ist AS order_at_ist,
           d.gmv, d.discount, d.delivery_fee, d.promo_code, d.promised_minutes, d.delivered_minutes,
           d.refund_count, d.refund_amount, d.net_gmv, d.has_refund, d.refund_type,
           d.first_refund_at_ist, d.last_refund_at_ist, d.source_row_count,
           u.experiment_group, u.assigned_at,
           CASE s.night_enabled WHEN 'True' THEN true WHEN 'False' THEN false END AS night_enabled,
           d.event_at_ist::DATE AS order_date, hour(d.event_at_ist)::INTEGER AS order_hour
    FROM staging.orders_reconciled d
    LEFT JOIN analytics.assigned_users u USING (customer_id)
    LEFT JOIN raw.stores s USING (store_id)
)
SELECT *,
       CASE WHEN order_hour < 4 THEN 'Night' ELSE 'Day' END AS hour_band,
       order_hour < 4 AS is_night,
       order_date >= DATE '2026-09-28' AS is_post_launch,
       date_trunc('week', order_date)::DATE AS week_start,
       (1 + (order_date - DATE '2026-08-03') // 7)::INTEGER AS week_number,
       CASE WHEN is_post_launch THEN (1 + (order_date - DATE '2026-09-28') // 7)::INTEGER END AS launch_week,
       isodow(order_date)::INTEGER AS day_of_week,
       day_of_week IN (6, 7) AS is_weekend,
       delivered_minutes <= promised_minutes AS is_on_time,
       greatest(delivered_minutes - promised_minutes, 0) AS delay_minutes
FROM placements;

-- Check both directions of coverage, including customers with no deliveries.
CREATE OR REPLACE TEMP VIEW population_checks AS
SELECT count(*) AS population_rows, count(DISTINCT u.customer_id) AS unique_users,
       count(*) FILTER (WHERE a.customer_id IS NULL OR c.customer_id IS NULL OR u.customer_id IS NULL
           OR regexp_full_match(u.customer_id, '[\s\p{Z}]*')
           OR u.customer_city IS NULL OR regexp_full_match(u.customer_city, '[\s\p{Z}]*')
           OR u.customer_city IS DISTINCT FROM c.city
           OR u.experiment_group IS DISTINCT FROM a.experiment_group
           OR u.experiment_group IS NULL OR u.experiment_group NOT IN ('control', 'free_delivery')
       ) AS invalid_users,
       count(*) FILTER (WHERE u.signup_date IS NULL OR u.assigned_at IS NULL
           OR u.signup_date::VARCHAR IS DISTINCT FROM c.signup_date
           OR u.assigned_at::VARCHAR IS DISTINCT FROM a.assigned_at
           OR u.signup_date > u.assigned_at
       ) AS invalid_dates,
       count(*) FILTER (WHERE u.assigned_at > DATE '2026-09-28') AS late_assignments
FROM raw.experiment_assignment a
FULL JOIN raw.customers c USING (customer_id)
FULL JOIN analytics.assigned_users u USING (customer_id);

-- Compare preserved values per ID so offsetting monetary changes cannot cancel out.
CREATE OR REPLACE TEMP VIEW analytics_checks AS
SELECT count(*) AS joined_rows, count(DISTINCT o.order_id) AS unique_orders,
       count(*) FILTER (WHERE d.order_id IS NULL OR o.order_id IS NULL
           OR (o.customer_id, o.store_id, o.rider_id, o.city, o.order_at_ist,
               o.gmv, o.discount, o.delivery_fee, o.promo_code, o.promised_minutes, o.delivered_minutes,
               o.refund_count, o.refund_amount, o.net_gmv, o.has_refund, o.refund_type,
               o.first_refund_at_ist, o.last_refund_at_ist, o.source_row_count)
           IS DISTINCT FROM
              (d.customer_id, d.store_id, d.rider_id, d.city_standard, d.event_at_ist,
               d.gmv, d.discount, d.delivery_fee, d.promo_code, d.promised_minutes, d.delivered_minutes,
               d.refund_count, d.refund_amount, d.net_gmv, d.has_refund, d.refund_type,
               d.first_refund_at_ist, d.last_refund_at_ist, d.source_row_count)
       ) AS changed_orders,
       count(*) FILTER (WHERE u.customer_id IS NULL OR s.store_id IS NULL
           OR (o.experiment_group, o.assigned_at) IS DISTINCT FROM (u.experiment_group, u.assigned_at)
           OR o.city IS DISTINCT FROM s.city OR o.night_enabled IS NULL
           OR s.night_enabled IS DISTINCT FROM CASE WHEN o.night_enabled THEN 'True' ELSE 'False' END
           OR o.order_date < u.signup_date OR (o.is_post_launch AND o.order_date < o.assigned_at)
       ) AS invalid_mappings,
       count(*) FILTER (WHERE o.order_at_ist IS NULL
           OR o.order_date IS DISTINCT FROM o.order_at_ist::DATE
           OR o.order_hour IS DISTINCT FROM hour(o.order_at_ist)
           OR o.is_night IS DISTINCT FROM (o.order_at_ist::TIME < TIME '04:00:00')
           OR o.hour_band IS DISTINCT FROM CASE WHEN o.is_night THEN 'Night' ELSE 'Day' END
           OR o.is_post_launch IS DISTINCT FROM (o.order_at_ist >= TIMESTAMP '2026-09-28 00:00:00')
           OR o.order_date < DATE '2026-08-03' OR o.order_date >= DATE '2026-08-03' + INTERVAL '16 weeks'
           OR o.week_number NOT BETWEEN 1 AND 16
           OR o.week_number IS DISTINCT FROM 1 + date_diff('week', DATE '2026-08-03', o.order_date)
           OR o.launch_week IS DISTINCT FROM CASE WHEN o.is_post_launch
                THEN 1 + date_diff('week', DATE '2026-09-28', o.order_date) END
           OR o.day_of_week IS DISTINCT FROM strftime(o.order_date, '%u')::INTEGER
           OR o.week_start IS DISTINCT FROM o.order_date - (o.day_of_week - 1)
           OR o.is_weekend IS DISTINCT FROM (o.day_of_week >= 6)
       ) AS invalid_calendar,
       count(*) FILTER (WHERE o.is_on_time IS DISTINCT FROM (o.delivered_minutes <= o.promised_minutes)
           OR o.delay_minutes IS DISTINCT FROM CASE WHEN o.is_on_time THEN 0
                ELSE o.delivered_minutes - o.promised_minutes END
       ) AS invalid_timing,
       count(*) FILTER (WHERE o.is_night AND NOT o.night_enabled) AS ineligible_nights,
       count(*) FILTER (WHERE o.is_night AND NOT o.is_post_launch) AS prelaunch_nights,
       count(*) FILTER (WHERE o.is_post_launch AND o.is_night AND o.experiment_group = 'free_delivery'
                         AND o.delivery_fee <> 0) AS charged_free,
       count(*) FILTER (WHERE o.is_post_launch AND o.is_night AND o.experiment_group = 'control'
                         AND o.delivery_fee = 0) AS free_control,
       count(*) FILTER (WHERE NOT o.is_post_launch) AS pre_orders,
       count(*) FILTER (WHERE o.is_post_launch) AS post_orders,
       count(*) FILTER (WHERE o.is_post_launch AND NOT o.is_night) AS post_day,
       count(*) FILTER (WHERE o.is_post_launch AND o.is_night) AS post_night,
       count(DISTINCT o.customer_id) FILTER (WHERE NOT o.is_post_launch) AS pre_buyers,
       count(DISTINCT o.customer_id) FILTER (WHERE o.is_post_launch) AS post_buyers,
       count(DISTINCT o.week_number) AS weeks, count(DISTINCT o.order_date) AS dates,
       min(o.order_date) AS first_date, max(o.order_date) AS last_date,
       coalesce(sum(o.gmv), 0) AS gmv, coalesce(sum(o.discount), 0) AS discounts,
       coalesce(sum(o.delivery_fee), 0) AS fees, coalesce(sum(o.refund_amount), 0) AS refunds,
       coalesce(sum(o.net_gmv), 0) AS net_gmv
FROM staging.orders_reconciled d
FULL JOIN analytics.orders o ON o.order_id = d.order_id
LEFT JOIN analytics.assigned_users u ON u.customer_id = o.customer_id
LEFT JOIN raw.stores s ON s.store_id = o.store_id;

CREATE OR REPLACE TEMP VIEW assignment_activity AS
WITH buyers AS (
    SELECT customer_id, bool_or(is_night) AS bought_at_night
    FROM analytics.orders WHERE is_post_launch GROUP BY customer_id
)
SELECT u.experiment_group, count(*) AS assigned,
       count(*) FILTER (WHERE b.customer_id IS NULL) AS zero_orders,
       count(*) FILTER (WHERE b.bought_at_night IS NOT TRUE) AS zero_nights
FROM analytics.assigned_users u LEFT JOIN buyers b USING (customer_id)
GROUP BY u.experiment_group;
