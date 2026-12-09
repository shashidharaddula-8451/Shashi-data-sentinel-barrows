DECLARE has_last_modified_timestamp INT;

SET has_last_modified_timestamp = (
  SELECT COUNT(*)
  FROM ${catalog}.information_schema.columns
  WHERE table_schema = '${schema}'
    AND table_name = 'uc1_table_registry_b'
    AND lower(column_name) = 'last_modified_timestamp'
);

IF has_last_modified_timestamp = 0 THEN
  ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b
  ADD COLUMNS (
    last_modified_timestamp TIMESTAMP
  );
END IF;
