SELECT COUNT(*) AS rows_to_deactivate
FROM ${catalog}.${schema}.uc1_column_validation_registry_b
WHERE COALESCE(is_active, true) = true
  AND (
    LOWER(TRIM(column_name)) IN ('__start_at', '__end_at', '_rescued_data', '_metadata', '_object_metadata')
    OR (
      LOWER(TRIM(column_name)) LIKE '__%'
      AND LOWER(TRIM(column_name)) NOT LIKE '__rule__:%'
      AND LOWER(TRIM(column_name)) <> '__table__'
    )
    OR LOWER(TRIM(column_name)) LIKE '_rescued%'
  );

UPDATE ${catalog}.${schema}.uc1_column_validation_registry_b
SET is_active = false,
    created_timestamp = current_timestamp(),
    created_by = 'migration_deactivate_system_column_checks'
WHERE COALESCE(is_active, true) = true
  AND (
    LOWER(TRIM(column_name)) IN ('__start_at', '__end_at', '_rescued_data', '_metadata', '_object_metadata')
    OR (
      LOWER(TRIM(column_name)) LIKE '__%'
      AND LOWER(TRIM(column_name)) NOT LIKE '__rule__:%'
      AND LOWER(TRIM(column_name)) <> '__table__'
    )
    OR LOWER(TRIM(column_name)) LIKE '_rescued%'
  );
