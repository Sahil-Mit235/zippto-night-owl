-- Assumption: unmarked app clocks are IST; legacy_pos clocks ending in Z are UTC.
-- TIMESTAMP arithmetic uses IST's fixed +05:30 offset, independent of session timezone.
-- The runner owns the transaction and rejects unresolved values before commit.
CREATE SCHEMA IF NOT EXISTS staging;

SELECT CASE WHEN EXISTS (
    SELECT store_id FROM raw.stores GROUP BY store_id HAVING count(*) > 1
) THEN error('Store IDs must be unique before standardisation') ELSE true END;

SELECT CASE WHEN EXISTS (
    SELECT 1 FROM raw.stores
    WHERE store_id IS NULL OR regexp_full_match(store_id, '\s*')
       OR city IS NULL OR regexp_full_match(city, '\s*')
) THEN error('Store keys and authoritative cities must be nonblank') ELSE true END;

CREATE OR REPLACE TABLE staging.orders_standardized AS
WITH parsed AS (
    SELECT *,
        CASE
            WHEN source_system = 'app'
             AND regexp_full_match(created_at, '[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}')
                THEN try_strptime(created_at, '%Y-%m-%d %H:%M:%S')
            WHEN source_system = 'legacy_pos'
             AND regexp_full_match(created_at, '[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z')
                THEN try_strptime(created_at, '%Y-%m-%dT%H:%M:%SZ')
        END AS written_clock
    FROM raw.orders
)
SELECT p.* EXCLUDE (written_clock),
    CASE
        WHEN p.source_system = 'app'
         AND strftime(p.written_clock, '%Y-%m-%d %H:%M:%S') = p.created_at
            THEN p.written_clock
        WHEN p.source_system = 'legacy_pos'
         AND strftime(p.written_clock, '%Y-%m-%dT%H:%M:%SZ') = p.created_at
            THEN p.written_clock + INTERVAL '5 hours 30 minutes'
    END AS event_at_ist,
    s.city AS city_standard,
    CASE WHEN p.source_system = 'legacy_pos' THEN true
         WHEN p.source_system = 'app' THEN false END AS was_utc,
    p.city IS DISTINCT FROM s.city AS city_changed
FROM parsed p
LEFT JOIN raw.stores s ON p.store_id = s.store_id;
