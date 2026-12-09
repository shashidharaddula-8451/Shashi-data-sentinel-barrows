# Agent 1 Baseline Job

Create the baseline job:

```bash
databricks jobs create --json @jobs/agent1_baseline_job.json --profile dbxws-gbx0-dev
databricks jobs list --name agent1-baseline-computation --profile dbxws-gbx0-dev
```

Create the validation job:

```bash
databricks jobs create --json @jobs/agent1_validation_job.json --profile dbxws-gbx0-dev
databricks jobs list --name agent1-validation --profile dbxws-gbx0-dev
```

Notes:
- Each environment (tst/stg/prd) needs its own job and notebook path.
- Runs use the caller's identity. Switch to a service principal before creating/running jobs in tst/stg/prd.
- Committing a JSON file does not update the live Databricks job by itself.
  Run `python jobs/apply_jobs.py <job-json> [--profile <name>]` to apply changes
  (create if missing, reset if present).

## Deploy

1. Run every new SQL file in [migration/](/Users/s819534/Downloads/data_sentinel_barrows-2/Revathi_Data_sentinal_barrows/data_sentinel_barrows/migration) **before** deploying the app.
2. Run schema guard:
   ```bash
   python -m common.schema_guard
   ```
   Expected output: `All tables OK`
3. Deploy the app.

## One validation job for every table

`agent1-validation` ([agent1_validation_job.json](agent1_validation_job.json)) validates every active
table. There is no job per table any more, and onboarding no longer creates one.

```
validate     02_validation_agent: every active table (or one, if fqn is set) for one business date
ai_summary   03_ai_summarization for that run's results
```

* **Schedule:** daily 02:00 America/New_York. With no parameters it validates yesterday for every active
  table.
* **Manual runs** from Validation Results pass `fqn` and `business_date`. A date range starts one run per
  date (up to 31 days); the job has a run queue, so up to 5 run at once and the rest wait. "Skip dates
  already validated" drops dates that already have a result before any run is started.
* **Baselines come from `agent1-baseline-computation`** (1st and 15th, onboarding, Modify). The validation
  notebook only computes a baseline itself when the date it is checking has none (an older date); when one
  exists, which is the normal case for scheduled runs, it does nothing.
* **No Teams alerts.** `04_teams_alert_dispatcher` is not part of any job. Failure emails go to the
  address in the job file.
* **Same lag for every table.** The notebook validates yesterday; per-table validation lag and timezone
  are not applied. The scheduled run and a single-date manual run validate the date again even if it
  already has a result (the older run is superseded); only the app's range option can skip validated dates.

### Switching over from per-table jobs

1. Deploy the app. It no longer creates, syncs or reconciles per-table jobs.
2. Apply the job files (creates the job if missing, resets it in place if present, so its job ID is kept):
   ```bash
   python jobs/apply_jobs.py jobs/agent1_validation_job.json --profile <name>
   python jobs/apply_jobs.py jobs/agent1_baseline_job.json --profile <name>
   ```
3. Delete the old per-table jobs so tables are not validated twice at 02:00. List them first:
   ```bash
   python jobs/retire_table_jobs.py --profile <name>           # list only
   python jobs/retire_table_jobs.py --profile <name> --delete  # delete
   ```
   Old runs stay in `uc1_validation_run_b`. The `validation_job_*` and `job_sync_*` registry columns are
   no longer used and can stay.

Do steps 1-3 close together. Deploy the app first, because the previous app version re-creates deleted
per-table jobs whenever it reconciles. Manual runs started between steps 1 and 2 fail (the app already passes
the new parameters, the old job does not define them yet), and the per-table jobs stop working once step 2
resets `agent1-validation`, which is why step 3 follows straight away.

`agent1-daily-validation` (paused) and `agent1-validation-range` are older ways of doing the same thing and
can be deleted once the single job is running.
