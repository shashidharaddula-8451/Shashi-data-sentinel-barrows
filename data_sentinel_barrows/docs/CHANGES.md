# DataSentinel — Change Log

## Template for each session:
## YYYY-MM-DD — [Session Theme]
## Files changed:
##   filename.py: what changed (surgical description)
## New components added:
## Open items resolved:
## New open items:

---

## 2026-11-28 — Rule-based column checks, all table checks implemented

Files changed:
  admin_ui/components/column_check_rules.py : NEW. Classifies each column (SYSTEM, ID, DATE,
                      DATE_STRING, BOOLEAN, NUMBER, CATEGORY, TEXT, COMPLEX) from data type,
                      name and an optional sample profile; offers only applicable checks.
  admin_ui/pages/onboarding.py : no "Coming soon" checks; step 2 shows only applicable checks;
                      one bounded sample query profiles columns; settings boxes for
                      REFERENTIAL_INTEGRITY (parent table/column) and CROSS_COLUMN_CONSISTENCY
                      (operator + other column) saved in custom_parameters; table-check units
                      (% / days) and threshold validation.
  agent1/pipeline/01_baseline_computation : SCHEMA_DRIFT/DUPLICATE_CHECK name mapping, schema
                      snapshot, duplicate + freshness baselines, learned allowed values,
                      learned value shapes, daily-mean distribution baseline.
  agent1/pipeline/02_validation_agent : SCHEMA_CONFORMANCE (names+types), PARTITION_FRESHNESS,
                      DUPLICATE_INGESTION, NUMERIC_RANGE (baseline range), CATEGORICAL_DOMAIN
                      (learned values), FORMAT_PATTERN, DATE_VALIDITY, DISTRIBUTION_DRIFT,
                      REFERENTIAL_INTEGRITY, CROSS_COLUMN_CONSISTENCY (rule based).
  admin_ui/config/settings.py : legacy COLUMN_CHECKS_BY_TYPE marked (rules live in the new module).
  admin_ui/tests : test_column_check_rules.py (new), test_check_types.py updated.

No table/DDL changes (uses existing custom_parameters column; per-value baseline rows).

Open items:
  Re-run the baseline after modifying a table so learned values/shapes exist.
  Duplicate check compares all columns except system columns (no business-key picker yet).

## 2026-07-30 — Auto-refresh OFF + Spinners + Cost Page

Files changed:
  dashboard.py      : disabled=True on interval, data=True on store,
                      dcc.Loading wraps agent summary + 4 agent sections
  ai_insights.py    : dcc.Loading with custom_spinner replaces dbc.Spinner
  quality_score.py  : disabled=True on interval, data=True on store,
                      dcc.Loading wraps qs-page-content
  status.py         : disabled=True on interval, data=True on store,
                      dcc.Loading wraps status-page-content
  pipeline_health.py: disabled=True on interval, data=True on store,
                      dcc.Loading wraps ph-page-content
  navbar.py         : Added Cost Analysis under Reports dropdown
  cost.py           : NEW FILE — full cost analysis page

New components:
  cost.py — sections: controls, summary cards, daily trend chart,
             efficiency chart, run detail table, assumptions footnote
  App cost sourced from system.billing.usage (3 app IDs)
  Agent cost = duration_seconds/3600 × 4 DBU/hr × $0.30/DBU

Open items resolved:
  None this session

New open items:
  Cost efficiency chart x-axis µ$ display (Plotly tickvals workaround applied)