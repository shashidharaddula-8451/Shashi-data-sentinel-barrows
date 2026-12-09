-- Run once. Already applied in dev on 2026-12-02.
ALTER TABLE ${catalog}.${schema}.uc1_validation_results_b
  ADD COLUMNS (
    baseline_date DATE,
    baseline_window_start DATE,
    baseline_window_end DATE
  );
