-- Run once per environment before enabling custom baseline mode.
-- Dev example: ${catalog}.${schema}
-- Existing rows remain NULL; UI treats NULL baseline_mode as AUTOMATIC.
ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b ADD COLUMNS (
  baseline_mode STRING COMMENT 'AUTOMATIC or CUSTOM: how the initial baseline window was chosen',
  baseline_window_start DATE COMMENT 'Start of the initial baseline window',
  baseline_window_end DATE COMMENT 'End of the initial baseline window'
);
