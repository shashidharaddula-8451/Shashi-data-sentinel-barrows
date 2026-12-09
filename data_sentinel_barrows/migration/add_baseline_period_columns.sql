ALTER TABLE ${catalog}.${schema}.uc1_baseline_metrics_b
ADD COLUMNS (
  baseline_window_start DATE,
  baseline_window_end DATE,
  baseline_mode STRING
);

MERGE INTO ${catalog}.${schema}.uc1_baseline_metrics_b AS baseline
USING (
  WITH latest_registry AS (
    SELECT
      fully_qualified_name,
      baseline_mode,
      baseline_window_start,
      baseline_window_end,
      ROW_NUMBER() OVER (
        PARTITION BY LOWER(TRIM(fully_qualified_name))
        ORDER BY registered_timestamp DESC
      ) AS rn
    FROM ${catalog}.${schema}.uc1_table_registry_b
  )
  SELECT
    LOWER(TRIM(fully_qualified_name)) AS fully_qualified_name_key,
    baseline_window_start,
    baseline_window_end
  FROM latest_registry
  WHERE rn = 1
    AND UPPER(COALESCE(baseline_mode, 'AUTOMATIC')) = 'CUSTOM'
    AND baseline_window_start IS NOT NULL
    AND baseline_window_end IS NOT NULL
) AS custom_registry
ON LOWER(TRIM(baseline.fully_qualified_name)) = custom_registry.fully_qualified_name_key
   AND baseline.baseline_window_start IS NULL
WHEN MATCHED THEN UPDATE SET
  baseline.baseline_window_start = custom_registry.baseline_window_start,
  baseline.baseline_window_end = custom_registry.baseline_window_end,
  baseline.baseline_mode = 'CUSTOM';

UPDATE ${catalog}.${schema}.uc1_baseline_metrics_b
SET
  baseline_window_start = date_sub(baseline_date, baseline_window_days),
  baseline_window_end = date_sub(baseline_date, 1),
  baseline_mode = 'AUTOMATIC'
WHERE baseline_window_start IS NULL;
