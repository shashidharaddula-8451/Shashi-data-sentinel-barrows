CREATE TABLE IF NOT EXISTS ${catalog}.${schema}.uc1_date_column_profile_b (
    fully_qualified_name STRING,
    profiled_at TIMESTAMP,
    sample_percent DOUBLE,
    recommended_column STRING,
    profile_json STRING,
    duration_ms BIGINT
);
