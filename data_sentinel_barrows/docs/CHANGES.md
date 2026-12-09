# DataSentinel — Change Log

## Template for each session:
## YYYY-MM-DD — [Session Theme]
## Files changed:
##   filename.py: what changed (surgical description)
## New components added:
## Open items resolved:
## New open items:

---

## 2026-12-08 — Agent 2 end to end: one day per check, errors reported, one shared job

Files changed:
  agent2/pipeline/01_reconciliation_agent.ipynb : every layer is read for ONE business day (its business date
                      column saved by the wizard on the layer row; "Snapshot" (__SNAPSHOT__) reads the whole table, history tables
                      current rows only; a layer that keeps history - __START_AT and __END_AT - is also reduced
                      to its current rows) and the whole table is never counted; no date column, missing table or
                      missing column gives an ERROR row, never a skip; Silver -> Gold expected rows = silver rows
                      of the day (the transaction_id / event_id logic is gone); the freshness check is "Data
                      present" (rows for the day, no minute thresholds; stored names unchanged); results show the
                      registered layer names (BRONZE) and the filter used; widgets business_date (blank =
                      2 days ago UTC), table_filter, triggered_by, job_run_id; a re-run of a day is a MERGE (no
                      duplicates, no DELETE); sets the task value ai_pending_run_ids for the job.
  admin_ui/pages/layer_onboarding.py : Step 1 asks for a business date column per layer, pre-selected by a rule (DATE/TIMESTAMP/
                      date-named text columns; never __START_AT, __END_AT, updated, created, start_date,
                      end_date), with a green/amber/grey box that tests one settled day (today - 7) against the source;
                      "Snapshot (no date)" is offered and suggested when no column fits; "Data
                      Present" has no thresholds; Save is disabled while saving; after saving, the shared job is
                      found or created and "Run now for latest day" is offered.
  admin_ui/db/connection.py : shared job "DataSentinel Agent2 - Layer Reconciliation, AI Summary and Alerts" (daily
                      07:00 UTC; reconciliation -> ai_summary -> alerts), found by name or created,
                      never edited; start_job_run helper.
  admin_ui/pages/reconciliation.py, db/queries.py : "Run now for latest day" button, Triggered by column, ERROR status
                      and its message, the stored deviation is shown (no longer recomputed).
  agent2/pipeline/03_alert_dispatcher.ipynb : ERROR runs and ERROR checks are alerted (an ERROR row has no values, so
                      it is described by its message). Job: the alerts task now also runs when the AI summary is
                      skipped. Job: no condition task (the Jobs API rejected its dependency without an outcome); the
                      AI summary ends at once when nothing is pending and the alerts run after it (ALL_DONE).
  agent2/pipeline/01_reconciliation_agent.ipynb (later): a day with no rows in either layer is an ERROR ("no data in
                      either layer"), never a PASS for 0 against 0; Data Present is ERROR ("source has no data") when
                      the source itself has none, CRITICAL only when the source has rows and the layer has none.
  agent2/pipeline/02_ai_summarization.ipynb : the prompt must use the shown values and never say an empty layer has data.
  Default day: the data lags about 2 days, so a blank business_date now means today - 2 days (UTC) in the
                      notebook (the job passes blank); the buttons are named "Run now for latest day".
  admin_ui/pages/reconciliation.py (later): a date picker next to "Run now"; blank = the latest day (2 days ago UTC),
                      a picked day is passed to the job as business_date. Agent 1 results are not required for a day.
  agent1/pipeline/04_teams_alert_dispatcher.ipynb, agent2/pipeline/03_alert_dispatcher.ipynb (later): STATUS_EMOJI was
                      missing in Agent 1's notebook (NameError); both dispatchers now post the Adaptive Card envelope
                      (the Power Automate flow answered 200/202 to the old MessageCard but posted nothing).
  admin_ui/tests/ : tests for all of the above.
No table schema change. Not done: catch-up of missed days (a daily run covers the day 2 days ago), the Step 1 layout
  restyle, Campaign (its columns are renamed between layers, so it reports ERROR until decided).

---

## 2026-12-08 — Agent 2 wizard: Silver and Gold always required, no overall aggregate thresholds

Files changed:
  admin_ui/pages/layer_onboarding.py : step 1 starts with SILVER and GOLD rows, catalog comms_media_prd and
                      schema exposure_data_asset pre-filled; Next is refused (warning) until both layers have a
                      table, and a layer chosen twice is refused, so Bronze→Silver and Silver→Gold are always
                      compared; the Aggregate Reconciliation row no longer has overall Warn/Crit boxes (each
                      column has its own); step 2 reads Warn/Crit by box id; the review shows "per column".
                      The saved aggregate check row keeps the 2 / 5 fallback only for a column without its own.
  agent2/pipeline/01_reconciliation_agent.ipynb : the agent now judges only what the wizard saved. Thresholds
                      are read per check AND per layer transition from uc2_layer_check_config_b (it used to read
                      a table that does not exist and silently fell back to built-in numbers, so thresholds
                      typed in the wizard were ignored); a check that is not switched on for a transition is
                      skipped; Aggregate Reconciliation runs only the columns switched on in the metric config,
                      each with its own warning/critical (the Silver->Gold column list was hard-coded to two
                      other tables, so nothing was compared); a BRONZE layer row is the RAW layer; the newest
                      row wins; no built-in default thresholds remain.
  admin_ui/pages/layer_onboarding.py : the aggregate check row is saved with NULL overall thresholds.
  admin_ui/tests/test_check_types.py, test_checks_have_logic.py : tests for the above.

---

## 2026-12-07 — Agent 2 wizard: aggregate switch with per-column thresholds, no duplicate registration

Files changed:
  admin_ui/pages/layer_onboarding.py : wider wizard; source dropdown lists only tables registered in Agent 1;
                      Survival % and Latency kept as before; Aggregate Reconciliation switch per transition
                      opens the list of numeric columns present in BOTH layers, each with its own switch,
                      Warn and Crit (off columns are greyed out); a table that is already configured shows
                      "already configured" with Modify Configuration; Next (step 1) and Save are guarded;
                      saving replaces the previous configuration by row id after all inserts succeeded.
  admin_ui/pages/layer_registry.py : adding a layer that is already registered is refused.
  admin_ui/db/queries.py : active_layer_exists (BRONZE and RAW count as one layer; raises if unreadable).
  agent2/pipeline/01_reconciliation_agent.ipynb : each aggregate column is judged with its own warning and
                      critical thresholds (newest row wins); a column without its own uses the check threshold.
  admin_ui/tests/test_check_types.py, test_checks_have_logic.py : tests for the above.
Not changed (reverted to the earlier logic on request): business date columns, aggregation choice, Data
  Presence rename, latency removal, schema migration.
Open items resolved: the same table could be registered twice.
New open items: notebook reads layer BRONZE as RAW only through the new threshold loader; the existing
  whole-table counts when no date column is set and the read of uc2_check_config_b remain as before.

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

  admin_ui/components/date_column_rules.py : NEW. Instant Date Column suggestion from team
                      rules (bronze campaign/placement -> __START_AT, bronze measurement -> date,
                      silver/gold measurement -> measurement_date) or schema heuristics; one
                      DESCRIBE, no LLM. Also holds the justification (rows per day) logic.
  admin_ui/pages/onboarding.py (step 1) : starting values for catalog, schema, layer, ingestion
                      type, frequency (env: DS_DEFAULT_CATALOG/SCHEMA/LAYER/INGESTION/FREQUENCY);
                      owner email from the signed-in user (X-Forwarded-Email) or
                      DS_DEFAULT_OWNER_EMAIL. Date Column dropdown lists ONLY date-like columns;
                      choosing one shows one aggregate query result ("N rows fall on D different
                      days, about R rows per day") with warnings. Removed: Re-analyse / Deep
                      analyse (AI), Apply-lag button, analysis status, spinner and the unused
                      advisor/LLM code paths in this page.
  column checks on SCD2 timestamps: __START_AT (NULL_SPIKE + DATE_VALIDITY), __END_AT
                      (DATE_VALIDITY + CROSS_COLUMN __END_AT >= __START_AT, prefilled),
                      _commit_timestamp (DATE_VALIDITY); zero-tolerance 0/1 thresholds; columns
                      with no applicable check (_rescued_data ...) start switched off.
  02_validation_agent : a threshold of 0 now means zero tolerance for the new column checks.

  admin_ui/pages/onboarding.py (new step 5 "Job Schedules", Review is now step 6): every table gets
                      TWO jobs named after it: "<table> - baseline" (refreshes the baseline on the 1st
                      and 15th, cron 0 M H 1,15 * ?) and "<table> - validation" (validation -> shared
                      agent_1_ai_summary job: AI summary + Teams alert; frequency/time/cron chosen in the
                      wizard). Both are cloned from the shared agent_1_baseline / agent_1_validation jobs,
                      pinned to the table via table_filter, tagged table/kind/owner, failure email to the
                      owner. The initial baseline run now runs on the table's own baseline job. Modify /
                      re-onboard UPDATES the same jobs (found by name + table tag); if another
                      catalog/schema owns the short name the full "<catalog.schema.table> - <kind>" name is
                      used. Scheduling off pauses an existing job, never deletes it. Job id/schedule live in
                      the job itself (no registry change). Modal and Review show both jobs.

  admin_ui/pages/onboarding_history.py + onboarding.py (edit from history): select a row on Onboarding
                      History and click "Edit selected table" -> /onboarding?modify=<fqn> opens the wizard
                      in edit mode (active tables only). Step 1 shows the registered values with catalog,
                      schema and table LOCKED; layer, ingestion type, frequency, date column, owner,
                      columns, checks, baseline and job schedules are all editable. Saving replaces the
                      setup (old rows kept inactive) and updates the same two jobs. The wizard's own
                      "Modify" button now also goes through step 1. Loader shared in _load_modify_state().

  admin_ui/pages/baselines.py + db/queries.py (baseline version history): the Baselines page now lists
                      one row per baseline version (state Active / Superseded / Scheduled / Not usable,
                      effective date, window start-end and days, run mode, computed at, checks, metrics,
                      data quality, "in use from -> until", job run link). Active is CALCULATED with the
                      validation agent's rule (latest version effective on or before the business date,
                      window ended before it, usable metrics; business date = today - the table's
                      validation lag), nothing stored. Clicking a version shows its metrics (default: the
                      active one) with Previous Mean and % Change against the previous version
                      (new / same for schema, allowed-value and format rows). No table or notebook change.

  Edit-mode step 1 polish (onboarding.py, assets/custom.css): only catalog, schema and table are locked
                      and they now LOOK locked (padlock label, dashed dark field, no arrow, tooltip);
                      layer, ingestion type, frequency, date column and owner stay normal and editable.
                      New edit banner (table name, registered when/by). Fixed unreadable grey text inside
                      the green date-column box. Shorter helper texts; owner field explains its purpose.

  Modify flow = always recompute (onboarding.py, 01_baseline_computation): any edit to a registered
                      table recomputes its baseline, because an edit can affect the active baseline. Step 4
                      shows the window (default = last 30 complete days, or custom dates) and states that
                      the baseline will be recomputed; the checkbox is locked on. Saving: registry ->
                      update "<table> - baseline" job -> run it with the chosen window (creates a new
                      baseline version, the previous one stays in the history) -> update "<table> -
                      validation" job. The edit no longer pre-fills the old custom window. The save window
                      lists the progress of both jobs and each job's outcome (created / updated / paused /
                      unchanged); Review says whether each job will be created or updated and shows
                      "5 days" instead of "5days". Impact-detection logic from the previous iteration
                      was removed. The baseline notebook now FAILS the job when a table failed or no
                      baseline rows were written, so a red/green job status is true (the wizard polls it).

  Edit audit (onboarding.py): saving an edit records who made it in the registry's change_reason
                      ("modify by <signed-in user>"); the editor is captured when Onboard is clicked
                      because the background save has no request headers. registered_by keeps the creator.

  FIX - edits crashed and duplicated the configuration (onboarding.py): the step that switches off
                      the previous configuration bound a pandas Timestamp as a SQL parameter, which the
                      connector rejects ("Could not infer parameter type"). The save crashed AFTER inserting
                      the new rows, so the old rows stayed active (duplicates doubled with every edit, the
                      same check appeared 4x in step 2) and the baseline run and job updates never happened.
                      Now the previous rows are deactivated by id (everything active except the rows just
                      inserted), which also cleans leftovers of earlier failed saves; a failure there is
                      reported in the save window instead of crashing it. Loading an edit shows each check
                      once with the newest settings; a check is never rendered or inserted twice.

  ONE ACTIVE BASELINE per table (02_validation_agent resolve_baseline_version, baselines.py,
                      validations_results.py, baseline_explorer.py, db/queries.py): the newest baseline that
                      finished computing is Active and the only one validation uses; computing a new baseline
                      makes it active immediately and every older one Inactive (kept as history with its
                      values). Run mode (manual / custom / scheduled), window dates and business date no longer
                      play a part (e.g. Oct 1 -> Nov 1 is replaced by a new Oct 15 -> Nov 14). Baselines page:
                      one row per version with State, window start/end/days, run mode, Active From/Until,
                      checks, metrics, data quality and job run; click a version for the values it holds exactly
                      as computed (no comparison columns). The active row reads "Until the next baseline"
                      and a note shows the next scheduled 1st/15th run. Validation Results page: every date uses the active
                      baseline (no earliest-date restriction). Baseline Explorer: shows the active version only.
                      "Pending"/"Superseded" and the effective-date rule are removed.
  DATE COLUMN (date_column_rules.py, onboarding.py): bronze_barrows_measurement now suggests
                      __START_AT (arrival time) instead of `date`: measurement rows keep arriving days or
                      weeks after their `date` (median 3 days, up to 92), while __START_AT is never more than
                      1 day late in measurement, campaign and placement. The green justification box under the
                      Date Column now shows only what the user needs: rows, days, rows per day, date range and
                      a plain reason why the column works (no "team rule" or __END_AT wording). Tables already
                      registered keep `date` until edited and their baseline recomputed.
  VOLUME BASELINE PER DAY TYPE (01_baseline_computation, 02_validation_agent): besides the all-days
                      daily_row_count baseline, 01 stores daily_row_count_weekday (Mon-Fri) and
                      daily_row_count_weekend (Sat-Sun); a group needs 8 days (MIN_GROUP_SAMPLE_COUNT) because a
                      30-day window holds only 8-9 weekend days. 02 compares a day with its own group when that
                      group has enough days, otherwise with the all-days baseline, and records baseline_used /
                      day_type in the check detail. The all-days baseline is looked up by metric name so the
                      group rows are never picked instead. Volume only; column checks unchanged. __START_AT is
                      documented as UTC (checked against 18 daily loads: newest value 18-58 min before commit).
  SCHEDULES ARE PLATFORM-OWNED (onboarding.py, 02_validation_agent): per Vasu, users no longer set any
                      schedule. The wizard has 5 steps (the Schedule step is gone; Baseline Options leads to
                      Review & Confirm, which states that the shared validation job runs daily and the shared
                      baseline job on the 1st/15th for every active table). Saving a table registers it and
                      starts the SHARED baseline job once for that table (table_filter), with its run link;
                      no per-table baseline or validation jobs are created, updated or paused any more (code,
                      save-modal lines and tests removed). Existing per-table jobs must be deleted or left
                      paused on Databricks by hand, otherwise they duplicate the shared job.
                      The shared validation job (blank business_date and table_filter) validates all active
                      tables in a loop. For each table 02 now plans its days: catch-up of every day since the
                      last validated day up to today - validation_lag_days (oldest first, at most 7; a table
                      with no history validates only the latest day); a "day has landed" check (a data commit
                      after D+1 05:00 UTC, from DESCRIBE HISTORY, maintenance operations ignored) - otherwise the
                      day is written as WAITING_FOR_DATA and retried, and after 1 day of grace it is validated
                      anyway so missing data fails a check instead of being skipped; days that already have a
                      completed run (anything but WAITING_FOR_DATA / NO_BASELINE) are skipped, so the job may
                      safely run twice a day; a business_date given by hand always runs. DS_AGENT1_VALIDATION_JOB_ID
                      is no longer used by the app.
  SHARED JOBS ARE FOUND OR CREATED BY NAME (db/connection.py, onboarding.py,
                      validations_results.py, idle_watchdog.py, app.yaml): the app no longer needs job ids from
                      app resources (they pointed at deleted jobs: "Job ... does not exist"). _ensure_shared_job
                      uses the id from DS_AGENT1_BASELINE_JOB_ID only while that job still exists, otherwise finds
                      the job by name, otherwise creates it (after checking the notebooks exist under
                      DS_AGENT1_NOTEBOOK_ROOT) and reports that in the save modal. "DataSentinel Agent1 -
                      Baseline Computation": notebook 01, 1st/15th 02:00 UTC, 30 days ending yesterday.
                      "DataSentinel Agent1 - Validation, AI Summary and Alerts": 02 -> 03 -> 04, daily 06:30 UTC.
                      Both: all active tables (blank table_filter), failure email to the editor. An existing job
                      is never changed, so the platform team keeps the schedule. app.yaml drops the two
                      valueFrom job entries and adds DS_AGENT1_NOTEBOOK_ROOT.
                      The logic lives in db/connection.py (no new file) because three places need it: the wizard, the Validation
                      Results "Validate" button (it failed with "DS_AGENT1_VALIDATION_JOB_ID is not configured"
                      once the setting was removed; it now finds or creates the job and passes triggered_by=UI:<email>)
                      and the idle watchdog (it looks the jobs up by name, never creates them). The validation job
                      has a triggered_by parameter (default SCHEDULED) so manual runs are recorded as UI runs.
  END-TO-END REVIEW FIXES (01_baseline_computation, 02_validation_agent): found by recomputing a real
                      baseline (30 days, 1-30 Oct) and validation run (30 Nov) of bronze_barrows_measurement from
                      the source table. Volume (all-days, weekday, weekend), cardinality, null rates and the
                      observed row count matched the stored values exactly. Fixed: (1) NUMERIC_RANGE lower limit
                      was mean-3sd (reach: -1174), so negative values passed; a column never negative in the
                      baseline now keeps a lower limit of 0; (2) build_result looked the baseline up with a key
                      missing the business date, so baseline_age_days was always null and stale baselines were
                      never flagged; (3) build_result and check_cardinality_drift were each defined twice (the
                      later copy ran); the shadowed copies are removed and a test keeps every notebook function
                      defined once; (4) snapshot baselines (schema columns and types, allowed values, value
                      shapes) were marked INSUFFICIENT_DATA because they have one sample; they are complete with
                      one; (5) a check with no logic is recorded as an INFO result (NOT_SUPPORTED) instead of a
                      log line. Open: the alerts task needs read access to secret scope agent1-secrets for the job's
                      run-as user.
  BASELINE = PREVIOUS CALENDAR MONTH, NOT CHOSEN BY THE USER (01_baseline_computation, onboarding.py,
                      baseline_window_policy.py, db/connection.py, baselines.py): per Vasu. The baseline is always
                      the whole previous calendar month of the day a table is onboarded or the job runs
                      (2 Dec -> 1 Nov to 30 Nov; 3 Mar -> 1 Feb to 28 Feb; leap years 29; 1 Jan -> December).
                      Wizard step 4 is read only (window, when it is computed, next refresh, first validation
                      date); the date range choice, custom dates, presets, Advanced lags and the recompute
                      checkbox are removed, Back and Review stay. Saving always recomputes the baseline; the app
                      starts the baseline job with run_mode INITIAL and an as-of date, no dates. 01_baseline_
                      computation drops the baseline_start / baseline_end / window_days / window_policy /
                      refresh_days parameters; a SCHEDULED run only computes on the 1st (a run on the 15th
                      exits). The shared baseline job is now monthly on the 1st at 06:00 UTC (after the last day
                      of the month has landed) with parameters run_mode, table_filter, as_of_date, catalog,
                      schema. Existing tables keep their stored lag settings. A test keeps the notebook rule and
                      the app rule identical for every day from 2026 to 2029. An existing baseline job in the
                      workspace is never edited by the app: change its cron to 0 0 6 1 * ? or delete it so
                      the app recreates it.
  STEP 4 AND REVIEW TELL THE TRUTH ABOUT THE BASELINE (onboarding.py, baseline_window_policy.py): UI text and
                      read-only queries only; no notebook, job, schema or data change, and still no way to pick
                      dates. One helper (_baseline_facts) feeds Step 4 and the Review step, so both say the same.
                      Shown: baseline window; "Data in window" (n of N days have data, counted like 01 counts
                      them, read only, bound dates, columns checked against the table's real columns, cached 5 min,
                      20 s limit; a warning under 15 days, a red alert at 0, "Could not check" on an error; Save is
                      never blocked); when it is computed (about 3 minutes, no baseline until then); refresh on the
                      1st at 06:00 UTC with the next window; daily validation. The old "starts today - lag" was
                      wrong for a table saved after the 06:30 UTC run, so a new table now shows "First check: <day>,
                      run at 06:30 UTC on <date>" (next run date - lag, as plan_table_days does), and a table being
                      edited shows "Continues from <last validated day + 1>" (last validated day = newest run that
                      is not WAITING_FOR_DATA / NO_BASELINE) and "It replaces baseline <id> (<window>)". Times and
                      the 15-day threshold live in baseline_window_policy.py; tests check they equal JOB_CRONS and
                      01's MIN_BASELINE_DAYS. Dates now come from UTC, not the server's local date.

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