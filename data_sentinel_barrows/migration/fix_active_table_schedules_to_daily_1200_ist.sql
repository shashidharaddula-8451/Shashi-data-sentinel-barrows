-- One-time data fix for dev config schema.
-- Run manually, then run reconcile_table_jobs("fixed_schedule_migration") from admin_ui.utils.table_job.
UPDATE ${catalog}.${schema}.uc1_table_registry_b
SET
    schedule_enabled = true,
    schedule_frequency = 'DAILY',
    schedule_days = '[]',
    schedule_time = '12:00',
    schedule_timezone = 'Asia/Kolkata'
WHERE is_active = true;
