UPDATE ${catalog}.${schema}.uc1_table_validation_registry_b
SET custom_parameters = '{"key_columns":["id","__START_AT"],"scope":"ALL"}'
WHERE validation_name = 'DUPLICATE_CHECK'
  AND custom_parameters IS NULL
  AND fully_qualified_name IN (
    'comms_media_prd.exposure_data_asset.bronze_barrows_campaign',
    'comms_media_prd.exposure_data_asset.bronze_barrows_placement',
    'comms_media_prd.exposure_data_asset.bronze_barrows_measurement'
  );
