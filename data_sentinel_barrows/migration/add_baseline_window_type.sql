ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b
ADD COLUMNS (
  baseline_window_type STRING,
  baseline_history_start DATE
);
