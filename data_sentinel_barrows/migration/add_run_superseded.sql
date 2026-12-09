ALTER TABLE ${catalog}.${schema}.uc1_validation_run_b
ADD COLUMNS (
  is_superseded BOOLEAN,
  superseded_by_run_id STRING,
  superseded_timestamp TIMESTAMP
);
