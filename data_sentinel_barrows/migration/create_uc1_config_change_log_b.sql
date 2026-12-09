-- Run manually in Databricks SQL. Do not run from app code.
CREATE TABLE IF NOT EXISTS ${catalog}.${schema}.uc1_config_change_log_b (
    change_id STRING,
    table_id STRING,
    fully_qualified_name STRING,
    change_type STRING,
    changed_by STRING,
    changed_timestamp TIMESTAMP,
    change_reason STRING,
    config_before STRING,
    config_after STRING,
    changes_summary STRING,
    version INT
);
