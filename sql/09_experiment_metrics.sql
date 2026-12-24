-- Preserve the assigned population even in entirely inactive weeks.
CREATE OR REPLACE TABLE analytics.experiment_weeks AS
WITH weekly AS (
    SELECT o.customer_id, o.launch_week,
           count(*) FILTER (WHERE o.is_night) AS night_orders,
           count(*) FILTER (WHERE NOT o.is_night) AS day_orders,
           sum(o.gmv) FILTER (WHERE o.is_night) AS night_gmv,
           sum(o.discount) FILTER (WHERE o.is_night) AS night_discount,
           sum(o.delivery_fee) FILTER (WHERE o.is_night) AS night_fees,
           sum(o.refund_amount) FILTER (WHERE o.is_night) AS night_refunds,
           sum(e.variable_contribution) FILTER (WHERE o.is_night) AS night_variable,
           sum(e.contribution_margin) FILTER (WHERE o.is_night) AS night_allocated,
           sum(o.gmv) FILTER (WHERE NOT o.is_night) AS day_gmv,
           sum(e.variable_contribution) FILTER (WHERE NOT o.is_night) AS day_variable
    FROM analytics.orders o JOIN analytics.order_economics e USING (order_id)
    WHERE o.is_post_launch
    GROUP BY o.customer_id, o.launch_week
), panel AS (
    SELECT a.customer_id, a.experiment_group, a.customer_city, w.launch_week,
           coalesce(s.night_orders, 0) AS night_orders, coalesce(s.day_orders, 0) AS day_orders,
           coalesce(s.night_gmv, 0) AS night_gmv, coalesce(s.night_discount, 0) AS night_discount,
           coalesce(s.night_fees, 0) AS night_fees, coalesce(s.night_refunds, 0) AS night_refunds,
           coalesce(s.night_variable, 0) AS night_variable, coalesce(s.night_allocated, 0) AS night_allocated,
           coalesce(s.day_gmv, 0) AS day_gmv, coalesce(s.day_variable, 0) AS day_variable
    FROM analytics.assigned_users a CROSS JOIN range(1, 9) w(launch_week)
    LEFT JOIN weekly s ON s.customer_id = a.customer_id AND s.launch_week = w.launch_week
)
SELECT *, night_orders > 0 AS night_buyer, day_orders > 0 AS day_buyer,
       day_variable + night_variable AS total_variable
FROM panel;

-- Compare two equal four-week windows within the same customer.
CREATE OR REPLACE TABLE analytics.experiment_periods AS
SELECT customer_id, experiment_group, customer_city,
       CASE WHEN launch_week <= 4 THEN 'early' ELSE 'late' END AS period,
       sum(night_orders)::BIGINT AS night_orders, sum(day_orders)::BIGINT AS day_orders,
       bool_or(night_buyer) AS night_buyer, bool_or(day_buyer) AS day_buyer,
       sum(night_gmv) AS night_gmv, sum(night_discount) AS night_discount,
       sum(night_fees) AS night_fees, sum(night_refunds) AS night_refunds,
       sum(night_variable) AS night_variable, sum(night_allocated) AS night_allocated,
       sum(day_gmv) AS day_gmv, sum(day_variable) AS day_variable, sum(total_variable) AS total_variable
FROM analytics.experiment_weeks
GROUP BY customer_id, experiment_group, customer_city, period;

CREATE OR REPLACE TABLE analytics.experiment_users AS
WITH baseline AS (
    SELECT customer_id, count(*) AS pre_orders, sum(gmv) AS pre_gmv,
           count(*) FILTER (WHERE NOT is_night) AS pre_day_orders,
           sum(gmv) FILTER (WHERE NOT is_night) AS pre_day_gmv,
           count(*) FILTER (WHERE NOT is_night AND week_number BETWEEN 5 AND 8) AS recent_day_orders,
           sum(gmv) FILTER (WHERE NOT is_night AND week_number BETWEEN 5 AND 8) AS recent_day_gmv
    FROM analytics.orders WHERE NOT is_post_launch
    GROUP BY customer_id
), outcomes AS (
    SELECT customer_id,
           sum(night_orders)::BIGINT AS night_orders, sum(day_orders)::BIGINT AS day_orders,
           bool_or(night_buyer) AS night_buyer, bool_or(day_buyer) AS day_buyer,
           sum(night_gmv) AS night_gmv, sum(night_discount) AS night_discount,
           sum(night_fees) AS night_fees, sum(night_refunds) AS night_refunds,
           sum(night_variable) AS night_variable, sum(night_allocated) AS night_allocated,
           sum(day_gmv) AS day_gmv, sum(day_variable) AS day_variable, sum(total_variable) AS total_variable,
           sum(night_orders) FILTER (WHERE period = 'early')::BIGINT AS early_orders,
           sum(night_orders) FILTER (WHERE period = 'late')::BIGINT AS late_orders,
           sum(day_orders) FILTER (WHERE period = 'late')::BIGINT AS late_day_orders,
           sum(day_gmv) FILTER (WHERE period = 'late') AS late_day_gmv
    FROM analytics.experiment_periods
    GROUP BY customer_id
)
SELECT a.*, DATE '2026-09-28' - a.signup_date AS tenure_days,
       coalesce(b.pre_orders, 0) AS pre_orders, coalesce(b.pre_gmv, 0) AS pre_gmv,
       coalesce(b.pre_orders, 0) > 0 AS pre_active,
       coalesce(b.pre_day_orders, 0) AS pre_day_orders, coalesce(b.pre_day_gmv, 0) AS pre_day_gmv,
       coalesce(b.recent_day_orders, 0) AS recent_day_orders, coalesce(b.recent_day_gmv, 0) AS recent_day_gmv,
       o.* EXCLUDE (customer_id)
FROM analytics.assigned_users a
LEFT JOIN baseline b USING (customer_id)
LEFT JOIN outcomes o USING (customer_id);
