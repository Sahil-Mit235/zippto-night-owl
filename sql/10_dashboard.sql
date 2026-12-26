-- Local customer counts are needed to deduplicate buyers across dates and bands.
-- Only the two aggregate tables at the end are exported.
CREATE TEMP TABLE dashboard_base AS
SELECT o.customer_id, o.city, o.hour_band, o.launch_week, o.experiment_group,
       o.order_date, o.week_start, o.is_on_time, o.gmv, e.contribution_margin
FROM analytics.orders o JOIN analytics.order_economics e USING (order_id)
WHERE o.is_post_launch;

-- A buyer who shops once in each of two weeks is a repeat buyer across
-- the two weeks even if neither weekly summary counts them as repeating.
CREATE TEMP TABLE dashboard_kpis AS
WITH by_buyer AS (
    SELECT customer_id, city, hour_band, launch_week, experiment_group,
           count(*) AS orders, sum(gmv) AS gmv, sum(contribution_margin) AS margin,
           count(*) FILTER (WHERE is_on_time) AS on_time
    FROM dashboard_base
    GROUP BY customer_id, CUBE(city, hour_band, launch_week, experiment_group)
), totals AS (
    SELECT city, hour_band, launch_week, experiment_group,
           sum(orders) AS orders, sum(gmv) AS gmv, sum(margin) AS margin,
           sum(on_time) AS on_time, count(*) AS buyers,
           count(*) FILTER (WHERE orders >= 2) AS repeat_buyers
    FROM by_buyer GROUP BY city, hour_band, launch_week, experiment_group
), idle AS (
    -- Unallocated costs belong to the full market, never to an experiment arm.
    SELECT city, launch_week, sum(unallocated_cost) AS cost
    FROM analytics.store_nights WHERE orders = 0
    GROUP BY CUBE(city, launch_week)
)
SELECT coalesce(t.city, 'All') AS city, coalesce(t.hour_band, 'All') AS band,
       coalesce(t.launch_week, 0) AS week, coalesce(t.experiment_group, 'All') AS arm,
       t.orders, t.gmv, t.margin - coalesce(i.cost, 0) AS margin,
       t.on_time, t.buyers, t.repeat_buyers
FROM totals t LEFT JOIN idle i ON i.city IS NOT DISTINCT FROM t.city
    AND i.launch_week IS NOT DISTINCT FROM t.launch_week
    AND t.experiment_group IS NULL AND (t.hour_band IS NULL OR t.hour_band = 'Night');

-- One daily row per city, band and arm. Idle costs are separate so the
-- selected-arm calculation can exclude them without reallocating costs.
CREATE TEMP TABLE dashboard_daily AS
SELECT city, hour_band AS band, launch_week AS week, experiment_group AS arm,
       week_start, order_date, count(*) AS orders, sum(gmv) AS gmv,
       sum(contribution_margin) AS margin, count(*) FILTER (WHERE is_on_time) AS on_time,
       0 AS idle_cost
FROM dashboard_base GROUP BY ALL
UNION ALL
SELECT city, 'Night', launch_week, 'Unassigned', date_trunc('week', operating_date)::DATE,
       operating_date, 0, 0, 0, 0, sum(unallocated_cost)
FROM analytics.store_nights WHERE orders = 0
GROUP BY city, launch_week, operating_date;
