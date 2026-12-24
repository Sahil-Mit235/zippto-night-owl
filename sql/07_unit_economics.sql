-- The runner binds the three validated decimal inputs from cost_sheet.json.
CREATE OR REPLACE TABLE analytics.cost_parameters AS
SELECT getvariable('goods_margin')::DECIMAL(10,8) AS goods_margin,
       getvariable('packaging')::DECIMAL(18,6) AS packaging,
       getvariable('nightly_cost')::DECIMAL(18,6) AS nightly_cost;

CREATE OR REPLACE TABLE analytics.rider_rates AS
SELECT CASE WHEN regexp_full_match(hour, '[0-9]+') THEN try_cast(hour AS INTEGER) END AS order_hour,
       CASE WHEN regexp_full_match(rider_cost_per_order, '[0-9]+(\.[0-9]{1,6}0*)?')
            THEN try_cast(rider_cost_per_order AS DECIMAL(18,6)) END AS rider_cost
FROM raw.cost_rider_by_hour;

SELECT CASE WHEN count(*) <> 24 OR count(DISTINCT order_hour) <> 24
                 OR min(order_hour) <> 0 OR max(order_hour) <> 23 OR count(rider_cost) <> 24
            THEN error('Expected one valid rider rate per hour from 0 to 23') ELSE true END
FROM analytics.rider_rates;

-- The documented study runs for 16 weeks. The calendar is independent of sales.
CREATE OR REPLACE TABLE analytics.night_calendar AS
SELECT s.store_id, s.city, d::DATE AS operating_date,
       1 + date_diff('week', DATE '2026-08-03', d) AS week_number,
       1 + date_diff('week', DATE '2026-09-28', d) AS launch_week, p.nightly_cost
FROM raw.stores s CROSS JOIN analytics.cost_parameters p
CROSS JOIN range(DATE '2026-09-28', DATE '2026-08-03' + INTERVAL '16 weeks', INTERVAL '1 day') dates(d)
WHERE s.night_enabled = 'True';

CREATE OR REPLACE TABLE analytics.store_nights AS
WITH demand AS (
    SELECT store_id, order_date AS operating_date, count(*) AS orders
    FROM analytics.orders WHERE is_night AND is_post_launch
    GROUP BY store_id, order_date
)
SELECT c.*, coalesce(d.orders, 0) AS orders,
       CASE WHEN d.orders IS NULL THEN c.nightly_cost ELSE 0 END AS unallocated_cost
FROM analytics.night_calendar c LEFT JOIN demand d USING (store_id, operating_date);

-- Divide integer units of 10^-8 INR. The first remainder orders in ID order
-- receive one extra unit each. Every occupied night reconciles exactly.
CREATE OR REPLACE TABLE analytics.order_economics AS
WITH night_orders AS (
    SELECT o.order_id, n.orders, (n.nightly_cost * 100000000)::HUGEINT AS units,
           row_number() OVER (PARTITION BY o.store_id, o.order_date ORDER BY o.order_id) AS position
    FROM analytics.orders o JOIN analytics.store_nights n
      ON n.store_id = o.store_id AND n.operating_date = o.order_date
    WHERE o.is_night AND o.is_post_launch
), shares AS (
    SELECT order_id, (units // orders + CASE WHEN position <= units % orders THEN 1 ELSE 0 END)
                     * 0.00000001 AS allocated_cost
    FROM night_orders
), priced AS (
    SELECT o.order_id, o.store_id, o.city, o.order_date, o.order_hour, o.hour_band,
           o.is_post_launch, o.week_number, o.launch_week, o.experiment_group,
           o.gmv, o.discount, o.delivery_fee, o.refund_amount, o.net_gmv,
           p.goods_margin * (o.gmv - o.discount) + o.delivery_fee AS net_revenue,
           r.rider_cost, p.packaging AS packaging_cost,
           coalesce(s.allocated_cost, 0)::DECIMAL(24,8) AS allocated_night_cost,
           p.goods_margin * (o.net_gmv::DECIMAL(18,2) - o.discount) + o.delivery_fee AS adjusted_revenue
    FROM analytics.orders o
    JOIN analytics.rider_rates r USING (order_hour)
    CROSS JOIN analytics.cost_parameters p
    LEFT JOIN shares s ON s.order_id = o.order_id
)
SELECT *, net_revenue - rider_cost - packaging_cost AS variable_contribution,
       variable_contribution - allocated_night_cost AS contribution_margin,
       adjusted_revenue - rider_cost - packaging_cost - allocated_night_cost AS adjusted_margin
FROM priced;

-- Only the aggregate ledger includes idle costs. They carry zero demand and
-- no placement hour. Never sum across different breakdowns.
CREATE OR REPLACE TABLE analytics.profitability AS
WITH ledger AS (
    SELECT is_post_launch, city, hour_band, order_hour, week_number, launch_week,
           CASE WHEN hour_band = 'Night' THEN store_id END AS night_store,
           CASE WHEN hour_band = 'Night' THEN order_date END AS operating_date,
           1 AS orders, gmv, discount, delivery_fee, refund_amount, net_gmv, net_revenue,
           rider_cost, packaging_cost, allocated_night_cost AS night_cost, adjusted_revenue
    FROM analytics.order_economics
    UNION ALL
    SELECT true, city, 'Night', NULL, week_number, launch_week, store_id, operating_date,
           0, 0, 0, 0, 0, 0, 0, 0, 0, unallocated_cost, 0
    FROM analytics.store_nights WHERE orders = 0
), totals AS (
    SELECT CASE WHEN grouping(night_store) = 0 THEN 'store_night'
                WHEN grouping(order_hour) = 0 THEN 'hour'
                WHEN grouping(week_number) = 0 THEN 'study_week'
                WHEN grouping(launch_week) = 0 AND grouping(city) = 0 THEN 'city_launch_week'
                WHEN grouping(launch_week) = 0 THEN 'launch_week'
                WHEN grouping(hour_band) = 0 AND grouping(city) = 0 THEN 'city_band'
                WHEN grouping(hour_band) = 0 THEN 'band'
                WHEN grouping(city) = 0 THEN 'city'
                ELSE 'network' END AS breakdown,
           is_post_launch, city, hour_band, order_hour, week_number, launch_week,
           night_store AS store_id, operating_date,
           sum(orders) AS orders, sum(gmv) AS gmv, sum(discount) AS discount,
           sum(delivery_fee) AS delivery_fee, sum(refund_amount) AS refund_amount, sum(net_gmv) AS net_gmv,
           sum(net_revenue) AS net_revenue, sum(rider_cost) AS rider_cost, sum(packaging_cost) AS packaging_cost,
           sum(night_cost) AS night_cost, sum(adjusted_revenue) AS adjusted_revenue
    FROM ledger
    GROUP BY is_post_launch, GROUPING SETS (
        (), (hour_band), (city), (city, hour_band), (order_hour), (week_number, launch_week),
        (launch_week), (city, launch_week), (city, night_store, operating_date)
    )
)
SELECT *, net_revenue - rider_cost - packaging_cost AS variable_contribution,
       variable_contribution - night_cost AS contribution_margin,
       contribution_margin / nullif(orders, 0) AS margin_per_order,
       100 * contribution_margin / nullif(gmv, 0) AS margin_pct_gmv,
       adjusted_revenue - rider_cost - packaging_cost - night_cost AS adjusted_margin
FROM totals
WHERE (breakdown <> 'store_night' OR store_id IS NOT NULL)
  AND (breakdown NOT IN ('launch_week', 'city_launch_week') OR is_post_launch);

-- Integer ceiling at the revenue scale avoids rounding a true break-even
-- boundary up by an extra order. A nonpositive unit contribution has no target.
CREATE OR REPLACE TABLE analytics.night_break_even AS
WITH nights AS (
    SELECT city, count(*) AS store_nights FROM analytics.night_calendar GROUP BY GROUPING SETS ((), (city))
), inputs AS (
    SELECT p.city, n.store_nights, p.orders, p.night_cost, p.variable_contribution,
           (p.night_cost * 10000000000)::HUGEINT AS fixed_units,
           (p.variable_contribution * 10000000000)::HUGEINT AS variable_units
    FROM analytics.profitability p JOIN nights n ON n.city IS NOT DISTINCT FROM p.city
    WHERE p.breakdown IN ('band', 'city_band') AND p.is_post_launch AND p.hour_band = 'Night'
)
SELECT city, store_nights, orders, night_cost,
       variable_contribution / nullif(orders, 0) AS variable_per_order,
       orders / nullif(store_nights, 0) AS actual_per_night,
       CASE WHEN variable_units > 0 THEN night_cost * orders / variable_contribution / store_nights END AS required_per_night,
       CASE WHEN variable_units > 0 THEN (fixed_units * orders + variable_units - 1) // variable_units END AS required_orders,
       required_orders - orders AS demand_gap
FROM inputs;
