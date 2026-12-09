-- Track one managed validation job per table in the registry.
ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b
ADD COLUMNS (
  validation_job_id BIGINT,
  validation_job_name STRING,
  job_sync_status STRING,
  job_sync_message STRING,
  job_synced_at TIMESTAMP
);

-- Track worker and parent job lineage for validation runs.
ALTER TABLE ${catalog}.${schema}.uc1_validation_run_b
ADD COLUMNS (
  job_id BIGINT,
  job_run_id BIGINT,
  parent_job_id BIGINT,
  parent_job_run_id BIGINT
);
