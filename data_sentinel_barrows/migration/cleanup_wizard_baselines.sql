-- Preview wizard-written baseline rows before cleanup
SELECT
  fully_qualified_name,
  COUNT(*) AS rows_to_clean,
  SUM(CASE WHEN computed_by = 'onboarding_wizard' THEN 1 ELSE 0 END) AS onboarding_wizard_rows,
  SUM(CASE WHEN baseline_status = 'ACTIVE' THEN 1 ELSE 0 END) AS active_status_rows
FROM ${catalog}.${schema}.uc1_baseline_metrics_b
WHERE computed_by = 'onboarding_wizard'
   OR baseline_status = 'ACTIVE'
GROUP BY fully_qualified_name
ORDER BY rows_to_clean DESC, fully_qualified_name;

-- Manual cleanup (review preview first; execute manually)
-- DELETE FROM ${catalog}.${schema}.uc1_baseline_metrics_b
-- WHERE computed_by = 'onboarding_wizard'
--    OR baseline_status = 'ACTIVE';
