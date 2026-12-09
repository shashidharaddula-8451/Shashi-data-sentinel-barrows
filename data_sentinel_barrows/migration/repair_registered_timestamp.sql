-- Preview before values (only rows where a repair candidate exists)
WITH first_changes AS (
  SELECT
    LOWER(TRIM(fully_qualified_name)) AS fqn_key,
    MIN(changed_timestamp) AS first_changed_timestamp
  FROM ${catalog}.${schema}.uc1_config_change_log_b
  GROUP BY LOWER(TRIM(fully_qualified_name))
)
SELECT
  t.fully_qualified_name,
  t.registered_timestamp AS registered_before,
  f.first_changed_timestamp AS earliest_change
FROM ${catalog}.${schema}.uc1_table_registry_b t
JOIN first_changes f
  ON LOWER(TRIM(t.fully_qualified_name)) = f.fqn_key
WHERE f.first_changed_timestamp IS NOT NULL
  AND t.registered_timestamp IS NOT NULL
  AND f.first_changed_timestamp < t.registered_timestamp
ORDER BY t.fully_qualified_name;

-- Repair only rows where the earliest change is earlier than the current registered timestamp
WITH first_changes AS (
  SELECT
    LOWER(TRIM(fully_qualified_name)) AS fqn_key,
    MIN(changed_timestamp) AS first_changed_timestamp
  FROM ${catalog}.${schema}.uc1_config_change_log_b
  GROUP BY LOWER(TRIM(fully_qualified_name))
)
UPDATE ${catalog}.${schema}.uc1_table_registry_b AS t
SET registered_timestamp = f.first_changed_timestamp
FROM first_changes f
WHERE LOWER(TRIM(t.fully_qualified_name)) = f.fqn_key
  AND f.first_changed_timestamp IS NOT NULL
  AND t.registered_timestamp IS NOT NULL
  AND f.first_changed_timestamp < t.registered_timestamp;

-- Show after values for the same repaired set
WITH first_changes AS (
  SELECT
    LOWER(TRIM(fully_qualified_name)) AS fqn_key,
    MIN(changed_timestamp) AS first_changed_timestamp
  FROM ${catalog}.${schema}.uc1_config_change_log_b
  GROUP BY LOWER(TRIM(fully_qualified_name))
)
SELECT
  t.fully_qualified_name,
  f.first_changed_timestamp AS earliest_change,
  t.registered_timestamp AS registered_after
FROM ${catalog}.${schema}.uc1_table_registry_b t
JOIN first_changes f
  ON LOWER(TRIM(t.fully_qualified_name)) = f.fqn_key
WHERE f.first_changed_timestamp IS NOT NULL
ORDER BY t.fully_qualified_name;
