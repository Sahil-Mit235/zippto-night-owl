-- The runner supplies raw_dir as a bound DuckDB variable and owns the transaction.
-- force_not_null preserves both quoted and unquoted empty CSV fields as strings.
CREATE SCHEMA IF NOT EXISTS raw;

CREATE OR REPLACE TABLE raw.orders AS
SELECT * FROM read_csv(
    getvariable('raw_dir') || '/orders.csv',
    header = true, all_varchar = true, delim = ',', quote = '"', escape = '"',
    strict_mode = true, ignore_errors = false, null_padding = false,
    force_not_null = ['order_id', 'customer_id', 'store_id', 'rider_id', 'city',
        'created_at', 'source_system', 'status', 'gmv', 'discount', 'delivery_fee',
        'promo_code', 'promised_minutes', 'delivered_minutes', 'is_test']
);

CREATE OR REPLACE TABLE raw.customers AS
SELECT * FROM read_csv(
    getvariable('raw_dir') || '/customers.csv',
    header = true, all_varchar = true, delim = ',', quote = '"', escape = '"',
    strict_mode = true, ignore_errors = false, null_padding = false,
    force_not_null = ['customer_id', 'city', 'signup_date']
);

CREATE OR REPLACE TABLE raw.stores AS
SELECT * FROM read_csv(
    getvariable('raw_dir') || '/stores.csv',
    header = true, all_varchar = true, delim = ',', quote = '"', escape = '"',
    strict_mode = true, ignore_errors = false, null_padding = false,
    force_not_null = ['store_id', 'city', 'night_enabled']
);

CREATE OR REPLACE TABLE raw.riders AS
SELECT * FROM read_csv(
    getvariable('raw_dir') || '/riders.csv',
    header = true, all_varchar = true, delim = ',', quote = '"', escape = '"',
    strict_mode = true, ignore_errors = false, null_padding = false,
    force_not_null = ['rider_id', 'city']
);

CREATE OR REPLACE TABLE raw.experiment_assignment AS
SELECT * FROM read_csv(
    getvariable('raw_dir') || '/experiment_assignment.csv',
    header = true, all_varchar = true, delim = ',', quote = '"', escape = '"',
    strict_mode = true, ignore_errors = false, null_padding = false,
    force_not_null = ['customer_id', 'experiment_group', 'assigned_at']
);

CREATE OR REPLACE TABLE raw.cost_rider_by_hour AS
SELECT * FROM read_csv(
    getvariable('raw_dir') || '/cost_rider_by_hour.csv',
    header = true, all_varchar = true, delim = ',', quote = '"', escape = '"',
    strict_mode = true, ignore_errors = false, null_padding = false,
    force_not_null = ['hour', 'rider_cost_per_order']
);
