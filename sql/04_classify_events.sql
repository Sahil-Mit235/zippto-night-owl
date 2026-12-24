-- The runner checks every numeric cast against the original decimal value
-- before commit. DuckDB casts alone can round extra cents or fractional minutes.
CREATE OR REPLACE VIEW staging.events_typed AS
SELECT
    order_id, customer_id, store_id, rider_id, city_standard, event_at_ist, status,
    try_cast(gmv AS DECIMAL(18,2)) AS gmv,
    try_cast(discount AS DECIMAL(18,2)) AS discount,
    try_cast(delivery_fee AS DECIMAL(18,2)) AS delivery_fee,
    promo_code,
    try_cast(promised_minutes AS INTEGER) AS promised_minutes,
    CASE WHEN NOT regexp_full_match(delivered_minutes, '\s*')
         THEN try_cast(delivered_minutes AS INTEGER) END AS delivered_minutes,
    CASE is_test WHEN 'True' THEN true WHEN 'False' THEN false END AS is_test,
    source_row_count
FROM staging.orders_deduplicated;

CREATE OR REPLACE VIEW staging.test_events AS
SELECT * FROM staging.events_typed WHERE is_test;

CREATE OR REPLACE VIEW staging.delivered_orders AS
SELECT * FROM staging.events_typed WHERE NOT is_test AND status = 'DELIVERED';

CREATE OR REPLACE VIEW staging.cancelled_orders AS
SELECT * FROM staging.events_typed WHERE NOT is_test AND status = 'CANCELLED';

CREATE OR REPLACE VIEW staging.refund_events AS
SELECT * FROM staging.events_typed WHERE NOT is_test AND status = 'REFUNDED';

-- Audit the four actual views in one pass. UNION ALL keeps overlap visible.
CREATE OR REPLACE TEMP VIEW event_checks AS
WITH classified AS (
    SELECT 'TEST' AS category, * FROM staging.test_events
    UNION ALL SELECT 'DELIVERED', * FROM staging.delivered_orders
    UNION ALL SELECT 'CANCELLED', * FROM staging.cancelled_orders
    UNION ALL SELECT 'REFUNDED', * FROM staging.refund_events
), membership AS (
    SELECT *, count(*) OVER (PARTITION BY order_id) AS copies FROM classified
)
SELECT
    e.category, e.status, count(*) AS events, sum(e.gmv) AS gmv,
    count(*) FILTER (WHERE e.order_id IS NULL) AS unclassified,
    count(*) FILTER (WHERE d.order_id IS NULL) AS unexpected,
    count(DISTINCT e.order_id) FILTER (WHERE e.copies > 1) AS overlapping,
    count(*) FILTER (WHERE e.status IS DISTINCT FROM d.status
        OR e.is_test IS DISTINCT FROM (d.is_test = 'True')
        OR e.category IS DISTINCT FROM CASE WHEN d.is_test = 'True' THEN 'TEST' ELSE d.status END)
        AS misrouted,
    count(*) FILTER (WHERE c.customer_id IS NULL) AS missing_customers,
    count(*) FILTER (WHERE a.customer_id IS NULL) AS missing_assignments,
    count(*) FILTER (WHERE s.store_id IS NULL) AS missing_stores,
    count(*) FILTER (WHERE r.rider_id IS NULL) AS missing_riders,
    count(*) FILTER (WHERE e.status = 'DELIVERED' AND e.discount > e.gmv) AS excess_discounts,
    count(*) FILTER (WHERE e.status = 'CANCELLED' AND e.discount > e.gmv) AS cancelled_excess,
    count(*) FILTER (WHERE e.status = 'DELIVERED' AND
        (e.gmv <= 0 OR e.discount < 0 OR e.delivery_fee < 0 OR e.discount > e.gmv))
        AS delivered_money_issues,
    count(*) FILTER (WHERE e.status = 'DELIVERED' AND
        (e.promised_minutes <= 0 OR e.delivered_minutes IS NULL OR e.delivered_minutes <= 0))
        AS duration_issues,
    count(*) FILTER (WHERE e.status = 'REFUNDED' AND e.gmv >= 0) AS refund_sign_issues,
    count(*) FILTER (WHERE e.status = 'REFUNDED' AND e.discount <> 0) AS refund_discounts,
    count(*) FILTER (WHERE e.status = 'REFUNDED' AND e.delivery_fee <> 0) AS refund_fees
FROM membership e
FULL JOIN staging.orders_deduplicated d ON d.order_id = e.order_id
-- Only a unique, nonblank dimension key provides an unambiguous reference.
LEFT JOIN (SELECT customer_id FROM raw.customers GROUP BY customer_id HAVING count(*) = 1) c
    ON c.customer_id = e.customer_id AND NOT regexp_full_match(e.customer_id, '\s*')
LEFT JOIN (SELECT customer_id FROM raw.experiment_assignment GROUP BY customer_id HAVING count(*) = 1) a
    ON a.customer_id = e.customer_id AND NOT regexp_full_match(e.customer_id, '\s*')
LEFT JOIN raw.stores s ON s.store_id = e.store_id
LEFT JOIN (SELECT rider_id FROM raw.riders GROUP BY rider_id HAVING count(*) = 1) r
    ON r.rider_id = e.rider_id AND NOT regexp_full_match(e.rider_id, '\s*')
GROUP BY e.category, e.status;
