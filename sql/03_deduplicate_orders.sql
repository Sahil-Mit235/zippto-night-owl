-- Original nonblank order_id identifies an event. A terminal -R is not removed.
-- Group every retained business field; representation/audit fields stay in the source.
SELECT CASE WHEN EXISTS (
    SELECT 1 FROM staging.orders_standardized
    WHERE order_id IS NULL OR regexp_full_match(order_id, '\s*')
) THEN error('Event identifiers must be nonblank before duplicate resolution') ELSE true END;

CREATE OR REPLACE TABLE staging.orders_deduplicated AS
SELECT
    order_id,
    customer_id,
    store_id,
    rider_id,
    city_standard,
    event_at_ist,
    status,
    gmv,
    discount,
    delivery_fee,
    promo_code,
    promised_minutes,
    delivered_minutes,
    is_test,
    count(*) AS source_row_count
FROM staging.orders_standardized
GROUP BY
    order_id, customer_id, store_id, rider_id, city_standard, event_at_ist,
    status, gmv, discount, delivery_fee, promo_code,
    promised_minutes, delivered_minutes, is_test;

-- Different business versions produce multiple groups; fail rather than choose a winner.
SELECT CASE WHEN EXISTS (
    SELECT order_id FROM staging.orders_deduplicated GROUP BY order_id HAVING count(*) > 1
) THEN error('Conflicting business values remain for an event identifier') ELSE true END;
