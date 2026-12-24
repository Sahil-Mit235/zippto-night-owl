-- Keep the event ID intact. Only an exact terminal -R identifies a candidate parent.
CREATE OR REPLACE VIEW staging.refund_links AS
WITH refunds AS (
    SELECT *, CASE WHEN ends_with(order_id, '-R') THEN left(order_id, -2) END AS parent_order_id
    FROM staging.refund_events
)
SELECT
    r.order_id AS refund_event_id,
    r.parent_order_id,
    r.event_at_ist AS refund_at_ist,
    d.event_at_ist AS order_at_ist,
    r.gmv AS refund_gmv,
    d.gmv AS order_gmv,
    date_diff('second', d.event_at_ist, r.event_at_ist) AS elapsed_seconds,
    CASE
        WHEN r.parent_order_id IS NULL OR regexp_full_match(r.parent_order_id, '[\s\p{Z}]*')
            THEN 'INVALID_ID'
        WHEN d.order_id IS NULL THEN 'UNMATCHED'
        WHEN count(d.order_id) OVER (PARTITION BY r.order_id) <> 1 THEN 'AMBIGUOUS'
        WHEN (r.customer_id, r.store_id, r.rider_id, r.city_standard)
             IS DISTINCT FROM (d.customer_id, d.store_id, d.rider_id, d.city_standard)
          OR r.gmv IS NULL OR r.gmv >= 0
          OR r.event_at_ist IS NULL OR d.event_at_ist IS NULL OR r.event_at_ist < d.event_at_ist
            THEN 'INCONSISTENT'
        ELSE 'LINKED'
    END AS link_status
FROM refunds r
LEFT JOIN staging.delivered_orders d ON d.order_id = r.parent_order_id;

CREATE OR REPLACE VIEW staging.refunds_by_order AS
SELECT parent_order_id AS order_id,
       count(*) AS refund_count,
       sum(-refund_gmv) AS refund_amount,
       min(refund_at_ist) AS first_refund_at_ist,
       max(refund_at_ist) AS last_refund_at_ist
FROM staging.refund_links
WHERE link_status = 'LINKED'
GROUP BY parent_order_id;

-- event_at_ist remains the placement time, even when a refund arrives after the window.
CREATE OR REPLACE VIEW staging.orders_reconciled AS
SELECT d.*,
       coalesce(r.refund_count, 0) AS refund_count,
       coalesce(r.refund_amount, 0.00) AS refund_amount,
       d.gmv - coalesce(r.refund_amount, 0.00) AS net_gmv,
       r.order_id IS NOT NULL AS has_refund,
       CASE WHEN r.order_id IS NULL THEN 'NONE'
            WHEN r.refund_amount = d.gmv THEN 'FULL'
            WHEN r.refund_amount < d.gmv THEN 'PARTIAL' END AS refund_type,
       r.first_refund_at_ist, r.last_refund_at_ist
FROM staging.delivered_orders d
LEFT JOIN staging.refunds_by_order r USING (order_id);

-- The runner checks these aggregates before committing any stage.
CREATE OR REPLACE TEMP VIEW refund_checks AS
WITH link_audit AS (
    SELECT count(*) AS link_rows,
           count(DISTINCT refund_event_id) AS distinct_refunds,
           count(*) FILTER (WHERE link_status = 'LINKED') AS linked,
           count(*) FILTER (WHERE link_status = 'INVALID_ID') AS invalid_ids,
           count(*) FILTER (WHERE link_status = 'UNMATCHED') AS unmatched,
           count(DISTINCT refund_event_id) FILTER (WHERE link_status = 'AMBIGUOUS') AS ambiguous,
           count(*) FILTER (WHERE link_status = 'INCONSISTENT') AS inconsistent,
           count(c.order_id) AS cancelled_parents,
           count(t.order_id) AS test_parents,
           histogram(elapsed_seconds) FILTER (WHERE link_status = 'LINKED') AS elapsed_distribution
    FROM staging.refund_links l
    LEFT JOIN staging.cancelled_orders c ON c.order_id = l.parent_order_id
    LEFT JOIN staging.test_events t ON t.order_id = l.parent_order_id
), source_refunds AS (
    -- Independently derive amounts and dates from signed events, bypassing the link views.
    SELECT regexp_replace(order_id, '-R$', '') AS order_id,
           count(*) AS events, sum(abs(gmv)) AS magnitude,
           min(event_at_ist) AS first_at, max(event_at_ist) AS last_at,
           -- The dataset README defines the placement window. This cutoff only counts late events.
           count(*) FILTER (WHERE event_at_ist >= TIMESTAMP '2026-08-03' + INTERVAL '16 weeks') AS late
    FROM staging.refund_events
    GROUP BY 1
), source_totals AS (
    SELECT coalesce(sum(events), 0) AS refund_events, coalesce(sum(late), 0) AS after_window,
           coalesce(sum(magnitude), 0.00) AS source_refund_amount
    FROM source_refunds
), delivered AS (
    SELECT * FROM staging.delivered_orders
), reconciled AS (
    SELECT * FROM staging.orders_reconciled
), delivery_totals AS (
    SELECT count(*) AS delivered_before, count(DISTINCT order_id) AS unique_before,
           coalesce(sum(gmv), 0.00) AS original_gmv
    FROM delivered
), changed AS (
    SELECT * FROM delivered
    EXCEPT ALL
    SELECT * EXCLUDE (refund_count, refund_amount, net_gmv, has_refund, refund_type,
                      first_refund_at_ist, last_refund_at_ist)
    FROM reconciled
), order_audit AS (
    SELECT count(*) AS delivered_after, count(DISTINCT o.order_id) AS unique_after,
           count(*) FILTER (WHERE refund_type = 'FULL') AS full_refunds,
           count(*) FILTER (WHERE refund_type = 'PARTIAL') AS partial_refunds,
           count(*) FILTER (WHERE refund_type = 'NONE') AS no_refund,
           count(*) FILTER (WHERE refund_count > 1) AS multiple_refunds,
           count(*) FILTER (WHERE refund_amount > gmv) AS over_refunded,
           count(*) FILTER (WHERE net_gmv < 0) AS negative_net,
           coalesce(sum(refund_count), 0) AS applied_events,
           coalesce(sum(refund_amount), 0.00) AS total_refunds,
           coalesce(sum(net_gmv), 0.00) AS total_net_gmv,
           count(*) FILTER (WHERE
               refund_count IS DISTINCT FROM coalesce(s.events, 0)
               OR refund_amount IS DISTINCT FROM coalesce(s.magnitude, 0.00)
               OR net_gmv IS DISTINCT FROM gmv - coalesce(s.magnitude, 0.00)
               OR has_refund IS DISTINCT FROM (s.order_id IS NOT NULL)
               OR first_refund_at_ist IS DISTINCT FROM s.first_at
               OR last_refund_at_ist IS DISTINCT FROM s.last_at
               OR refund_type IS DISTINCT FROM CASE WHEN s.events IS NULL THEN 'NONE'
                    WHEN net_gmv = 0 THEN 'FULL' ELSE 'PARTIAL' END
           ) AS inconsistent_orders
    FROM reconciled o LEFT JOIN source_refunds s ON s.order_id = o.order_id
)
SELECT *, (SELECT count(*) FROM changed) AS changed_deliveries
FROM link_audit CROSS JOIN source_totals CROSS JOIN delivery_totals CROSS JOIN order_audit;
