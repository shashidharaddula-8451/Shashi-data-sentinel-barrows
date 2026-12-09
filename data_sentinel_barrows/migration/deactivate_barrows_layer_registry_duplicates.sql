-- Deactivate the older duplicate Barrows layer-registry rows.
-- Verified backup: ${catalog}.t371193.uc2_layer_registry_barrows_duplicates_backup_20261208 (6 rows)
-- Verified duplicate groups on 2026-12-08:
--   comms_media_prd.exposure_data_asset.bronze_barrows_measurement
--   comms_media_prd.exposure_data_asset.silver_barrows_measurement
--   comms_media_prd.exposure_data_asset.gold_barrows_measurement
-- Each group had 2 active rows; this script keeps the newer 2026-12-04T09:57:43.747Z row active
-- and deactivates the older 2026-12-04T09:57:38.890Z row.

UPDATE ${catalog}.${schema}.uc2_layer_registry_b
SET is_active = false
WHERE layer_id IN (
  '54ed4bea-69aa-4b7e-85ff-24f238346c43', -- bronze older duplicate
  '99fadcd0-6d83-477f-956a-c933e8b1ff9e', -- silver older duplicate
  'd01edbe0-d79c-444b-9b1e-76f032bd4a48'  -- gold older duplicate
);

-- Verify that only one active row remains per Barrows layer.
SELECT layer_fully_qualified_name,
       source_fully_qualified_name,
       business_date_column,
       expected_survival_rate,
       COUNT(*) AS active_count
FROM ${catalog}.${schema}.uc2_layer_registry_b
WHERE is_active = true
  AND layer_fully_qualified_name IN (
    'comms_media_prd.exposure_data_asset.bronze_barrows_measurement',
    'comms_media_prd.exposure_data_asset.silver_barrows_measurement',
    'comms_media_prd.exposure_data_asset.gold_barrows_measurement'
  )
GROUP BY 1,2,3,4
ORDER BY layer_fully_qualified_name;
