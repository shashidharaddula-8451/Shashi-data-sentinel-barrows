# db/connection.py

import os
import re
import time

from databricks import sql
from config.settings import DATABRICKS_HOST, DATABRICKS_TOKEN, HTTP_PATH
import pandas as pd
import logging

logger = logging.getLogger(__name__)

# Matches a bare SQL identifier or a dotted fully-qualified name of up to
# three parts (e.g. "table", "schema.table", "catalog.schema.table").
# Used as defense-in-depth for any identifier value that isn't a trusted
# internal constant (e.g. one that originates from a UI dropdown, URL, or
# other external input) before it is embedded directly into SQL text, since
# SQL bind parameters cannot represent identifiers.
_IDENTIFIER_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,2}$"
)


def validate_identifier(name: str) -> str:
    """
    Validates that `name` is safe to embed directly into SQL text as an
    identifier (table/column/fully-qualified name). Raises ValueError if it
    doesn't match a safe identifier pattern. Returns the name unchanged so
    it can be used inline, e.g. f"SELECT * FROM {validate_identifier(fqn)}".
    """
    if not isinstance(name, str) or not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return name


# "service_principal" uses the OAuth credentials Databricks Apps injects at
# runtime; "pat" uses DATABRICKS_TOKEN. Service-principal auth additionally
# requires USE CATALOG on the target catalog, which is granted outside this
# app, so the mode is switched explicitly rather than auto-detected.
AUTH_MODE = os.environ.get("DATABRICKS_AUTH_MODE", "pat").strip().lower()


def _service_principal_credentials():
    from databricks.sdk.core import Config, oauth_service_principal

    host = DATABRICKS_HOST if DATABRICKS_HOST.startswith("http") \
        else f"https://{DATABRICKS_HOST}"
    return oauth_service_principal(Config(
        host          = host,
        client_id     = os.environ["DATABRICKS_CLIENT_ID"],
        client_secret = os.environ["DATABRICKS_CLIENT_SECRET"],
    ))


def get_connection():
    """
    Returns a fresh Databricks SQL connection, authenticating per AUTH_MODE.
    """
    if AUTH_MODE == "service_principal":
        return sql.connect(
            server_hostname      = DATABRICKS_HOST,
            http_path            = HTTP_PATH,
            credentials_provider = _service_principal_credentials,
        )

    return sql.connect(
        server_hostname=DATABRICKS_HOST,
        http_path=HTTP_PATH,
        access_token=DATABRICKS_TOKEN
    )


def execute_query(query: str, params: dict = None, conn=None) -> pd.DataFrame:
    """
    Executes a SELECT query and returns results as a pandas DataFrame.
    Returns an empty DataFrame on error.

    `params`, when given, is a dict of named bind parameters referenced in
    `query` via ":name" placeholders (server-side parameter binding).

    `conn`, when given, reuses that open connection instead of opening a new
    one. Pass it when a caller issues many sequential queries/writes (e.g. a
    multi-step onboarding wizard) — opening a fresh SQL-warehouse session
    per call costs about a second each, which multiplies fast and can trip
    the Databricks Apps 120s reverse-proxy request timeout.
    """
    try:
        if conn is not None:
            with conn.cursor() as cursor:
                if params:
                    cursor.execute(query, params)
                else:
                    cursor.execute(query)
                result = cursor.fetchall()
                columns = [desc[0] for desc in cursor.description]
                return pd.DataFrame(result, columns=columns)
        with get_connection() as own_conn:
            with own_conn.cursor() as cursor:
                if params:
                    cursor.execute(query, params)
                else:
                    cursor.execute(query)
                result = cursor.fetchall()
                columns = [desc[0] for desc in cursor.description]
                return pd.DataFrame(result, columns=columns)
    except Exception as e:
        logger.error(f"Query execution failed: {str(e)}")
        logger.error(f"Query was: {query}")
        raise


def execute_write(query: str, params: dict = None, conn=None) -> bool:
    """
    Executes an INSERT, UPDATE, or MERGE query.
    Returns True on success, raises exception on failure.

    `params`, when given, is a dict of named bind parameters referenced in
    `query` via ":name" placeholders (server-side parameter binding).

    `conn`, when given, reuses that open connection instead of opening a new
    one — see `execute_query` for why this matters for multi-step callers.
    """
    try:
        if conn is not None:
            with conn.cursor() as cursor:
                if params:
                    cursor.execute(query, params)
                else:
                    cursor.execute(query)
            conn.commit()
            return True
        with get_connection() as own_conn:
            with own_conn.cursor() as cursor:
                if params:
                    cursor.execute(query, params)
                else:
                    cursor.execute(query)
            own_conn.commit()
            return True
    except Exception as e:
        logger.error(f"Write execution failed: {str(e)}")
        logger.error(f"Query was: {query}")
        raise


def execute_many(queries: list) -> bool:
    """
    Executes multiple write queries in a single connection.
    Each item in `queries` is either a plain SQL string, or a
    (query, params) tuple where `params` is a dict of named bind
    parameters referenced in `query` via ":name" placeholders.
    Returns True if all succeed, raises exception on any failure.
    """
    try:
        with get_connection() as conn:
            with conn.cursor() as cursor:
                for item in queries:
                    if isinstance(item, tuple):
                        cursor.execute(item[0], item[1])
                    else:
                        cursor.execute(item)
            conn.commit()
            return True
    except Exception as e:
        logger.error(f"Batch write execution failed: {str(e)}")
        raise


# ── Shared Agent 1 jobs ──────────────────────────────────────────────────
# Used by the onboarding wizards, the Validation / Reconciliation Results pages and the idle watchdog:
#   baseline    refreshes the baseline of every active table on the 1st of each month (previous month)
#   validation  validation -> AI summary -> Teams alerts, daily, for every active table
# No job id is configured anywhere: a job is found by name (or by the id in DS_AGENT1_*_JOB_ID while
# that job still exists) and CREATED when it is missing. An existing job is never edited, so the
# platform team keeps control of its schedule.

NOTEBOOK_ROOT = os.environ.get(
    "DS_AGENT1_NOTEBOOK_ROOT",
    "/Workspace/Users/s819534@8451.com/Shashi-data-sentinel-barrows-dev/data_sentinel_barrows",
).rstrip("/")
JOB_NAMES = {
    "baseline"      : "DataSentinel Agent1 - Baseline Computation",
    "validation"    : "DataSentinel Agent1 - Validation, AI Summary and Alerts",
    "reconciliation": "DataSentinel Agent2 - Layer Reconciliation, AI Summary and Alerts",
}
# The baseline is the whole previous calendar month, so the job runs once a month, on the 1st, after the
# daily load of the last day has landed (about 05:30 UTC). Running on the 15th would only repeat it.
# It starts at 06:00, half an hour before the daily validation (06:30), so on the 1st the validation
# already finds the new baseline.
# The Agent 2 reconciliation runs at 07:00, after Agent 1's 06:30 validation, so Agent 1's result for the
# same day already exists when the reconciliation reads it for context.
JOB_CRONS = {"baseline": "0 0 6 1 * ?", "validation": "0 30 6 * * ?", "reconciliation": "0 0 7 * * ?"}
JOB_SCHEDULE_TEXT = {
    "baseline"      : "the 1st of every month at 06:00 UTC",
    "validation"    : "every day at 06:30 UTC",
    "reconciliation": "every day at 07:00 UTC",
}
_ENV = {"baseline": "DS_AGENT1_BASELINE_JOB_ID", "validation": "DS_AGENT1_VALIDATION_JOB_ID",
        "reconciliation": "DS_AGENT2_RECON_JOB_ID"}
_CACHE_SECONDS = 300
_cache = {}                         # kind -> (time, job id)


def workspace_client():
    from databricks.sdk import WorkspaceClient
    return WorkspaceClient(host=DATABRICKS_HOST, token=DATABRICKS_TOKEN, auth_type="pat")


def job_body(kind: str, notify_email: str = "") -> dict:
    """Jobs API create body (same tasks and parameters as agent1/infrastructure/01_create_workflow)."""
    pipe = f"{NOTEBOOK_ROOT}/{'agent2' if kind == 'reconciliation' else 'agent1'}/pipeline"
    catalog = os.environ.get("TARGET_CATALOG", "learning_dev")
    schema = os.environ.get("TARGET_SCHEMA", "s819534")
    common = {"catalog": "{{job.parameters.catalog}}", "schema": "{{job.parameters.schema}}"}
    notify = [notify_email] if "@" in (notify_email or "") else []
    on_failure = {"email_notifications": {"on_failure": notify}} if notify else {}

    def task(key, notebook, params, depends=None, **extra):
        body = {"task_key": key, "timeout_seconds": 3600,
                "notebook_task": {"notebook_path": f"{pipe}/{notebook}", "source": "WORKSPACE",
                                  "base_parameters": params}}
        if depends:
            body["depends_on"] = depends
        body.update(extra)
        return body

    if kind == "baseline":
        params = [("run_mode", "SCHEDULED"), ("table_filter", ""), ("as_of_date", ""),
                  ("catalog", catalog), ("schema", schema)]
        tasks = [task("baseline", "01_baseline_computation", {
            "run_mode": "{{job.parameters.run_mode}}", "table_filter": "{{job.parameters.table_filter}}",
            "as_of_date": "{{job.parameters.as_of_date}}",
            **common, "job_run_id": "{{job.run_id}}"}, max_retries=1, **on_failure)]
    elif kind == "reconciliation":
        params = [("business_date", ""), ("table_filter", ""), ("triggered_by", "SCHEDULED"),
                  ("catalog", catalog), ("schema", schema)]
        tasks = [
            task("reconciliation", "01_reconciliation_agent", {
                "business_date": "{{job.parameters.business_date}}", "table_filter": "{{job.parameters.table_filter}}",
                "triggered_by": "{{job.parameters.triggered_by}}", **common,
                "job_run_id": "{{job.run_id}}"}, max_retries=1, **on_failure),
            # an if/else condition task cannot have a timeout (the Jobs API rejects the job)
            {"task_key": "cond_ai_summary", "depends_on": [{"task_key": "reconciliation"}], "run_if": "ALL_DONE",
             "condition_task": {"left": "{{tasks.reconciliation.values.ai_pending_run_ids}}",
                                "op": "EQUAL_TO", "right": "[]"}},
            task("ai_summary", "02_ai_summarization", dict(common),
                 depends=[{"task_key": "cond_ai_summary", "outcome": "false"}]),
            # The alerts run whether or not the AI summary was needed: a run with a single CRITICAL (or an ERROR)
            # does not meet the AI rule, so ai_summary is skipped, and "none failed" still lets the alerts go out.
            task("alerts", "03_alert_dispatcher", dict(common),
                 depends=[{"task_key": "cond_ai_summary"}, {"task_key": "ai_summary"}], run_if="NONE_FAILED"),
        ]
    else:
        params = [("business_date", ""), ("table_filter", ""), ("baseline_version_id", ""),
                  ("run_validation", "true"), ("triggered_by", "SCHEDULED"),
                  ("catalog", catalog), ("schema", schema)]
        tasks = [
            task("validation", "02_validation_agent", {
                "business_date": "{{job.parameters.business_date}}", "table_filter": "{{job.parameters.table_filter}}",
                "baseline_version_id": "{{job.parameters.baseline_version_id}}",
                "run_validation": "{{job.parameters.run_validation}}",
                "triggered_by": "{{job.parameters.triggered_by}}", **common,
                "job_run_id": "{{job.run_id}}"}, max_retries=1, **on_failure),
            # an if/else condition task cannot have a timeout (the Jobs API rejects the job)
            {"task_key": "cond_ai_summary", "depends_on": [{"task_key": "validation"}], "run_if": "ALL_DONE",
             "condition_task": {"left": "{{tasks.validation.values.validation_run_ids}}",
                                "op": "EQUAL_TO", "right": "[]"}},
            task("ai_summary", "03_ai_summarization", {
                **common, "validation_run_ids": "{{tasks.validation.values.validation_run_ids}}"},
                depends=[{"task_key": "cond_ai_summary", "outcome": "false"}]),
            task("alerts", "04_teams_alert_dispatcher", dict(common), depends=[{"task_key": "ai_summary"}]),
        ]
    body = {
        "name": JOB_NAMES[kind],
        "schedule": {"quartz_cron_expression": JOB_CRONS[kind], "timezone_id": "UTC",
                     "pause_status": "UNPAUSED"},
        "max_concurrent_runs": 1,
        "queue": {"enabled": True},
        "parameters": [{"name": n, "default": d} for n, d in params],
        "tasks": tasks,
    }
    if notify:
        body["email_notifications"] = {"on_failure": notify, "no_alert_for_skipped_runs": True}
    return body


def find_job_id(kind: str, w=None):
    """Id of the existing shared job, or None. Raises when Databricks cannot be reached."""
    w = w or workspace_client()
    configured = os.environ.get(_ENV[kind], "").strip()
    if configured.isdigit():
        try:
            w.jobs.get(int(configured))
            return int(configured)
        except Exception:
            pass                                   # stale id (job deleted): look it up by name instead
    name = JOB_NAMES[kind]
    for job in w.jobs.list(name=name):
        if (getattr(getattr(job, "settings", None), "name", None) or "") == name:
            return int(job.job_id)
    return None


def ensure_job(kind: str, notify_email: str = "", w=None) -> dict:
    """
    Id of the shared job of `kind`, created when it does not exist.
    Returns {ok, job_id, created, name, message}. Never raises, never edits an existing job.
    """
    name = JOB_NAMES[kind]
    out = {"ok": False, "kind": kind, "name": name, "created": False, "job_id": None, "message": ""}
    try:
        w = w or workspace_client()
        found = find_job_id(kind, w)
        if found:
            _cache[kind] = (time.time(), found)
            out.update(ok=True, job_id=found)
            return out
        body = job_body(kind, notify_email)
        missing = []
        for t in body["tasks"]:
            path = (t.get("notebook_task") or {}).get("notebook_path")
            if path:
                try:
                    w.workspace.get_status(path)
                except Exception:
                    missing.append(path)
        if missing:
            out["message"] = ("The shared job does not exist and cannot be created: notebook(s) not found: "
                              + ", ".join(missing) + ". Set DS_AGENT1_NOTEBOOK_ROOT to the folder that holds them.")
            return out
        created = w.api_client.do("POST", "/api/2.1/jobs/create", body=body)
        job_id = int(created["job_id"])
        _cache[kind] = (time.time(), job_id)
        out.update(ok=True, created=True, job_id=job_id,
                   message=f"The shared {kind} job did not exist, so it was created: {name} "
                           f"({JOB_SCHEDULE_TEXT[kind]}).")
    except Exception as e:
        logger.error(f"shared {kind} job could not be resolved: {e}")
        out["message"] = f"The shared {kind} job could not be found or created: {str(e)[:250]}"
    return out


def cached_job_id(kind: str):
    """Existing job id for links and the idle watchdog: remembered for a few minutes, never creates a job."""
    hit = _cache.get(kind)
    if hit and time.time() - hit[0] < _CACHE_SECONDS:
        return hit[1]
    try:
        job_id = find_job_id(kind)
    except Exception as e:
        logger.warning(f"shared {kind} job lookup failed: {e}")
        return None
    if job_id:
        _cache[kind] = (time.time(), job_id)
    return job_id


def job_run_url(job_id, run_id) -> str:
    if not DATABRICKS_HOST:
        return ""
    host = DATABRICKS_HOST if DATABRICKS_HOST.startswith("http") else f"https://{DATABRICKS_HOST}"
    return f"{host.rstrip('/')}/jobs/{job_id}/runs/{run_id}"


def start_job_run(kind: str, job_parameters: dict, notify_email: str = "", w=None) -> dict:
    """
    Starts the shared job of `kind` (created first when it does not exist). Never raises.
    Returns {ok, job_id, run_id, run_url, created, message}.
    """
    out = {"ok": False, "job_id": None, "run_id": None, "run_url": "", "created": False, "message": ""}
    try:
        w = w or workspace_client()
        shared = ensure_job(kind, notify_email, w=w)
        out.update(job_id=shared["job_id"], created=shared["created"], message=shared["message"])
        if not shared["ok"]:
            return out
        started = w.jobs.run_now(job_id=int(shared["job_id"]), job_parameters=job_parameters)
        run_id = getattr(started, "run_id", None) or getattr(getattr(started, "response", None), "run_id", None)
        if run_id is None:
            out["message"] = "The job was found but did not return a run id."
            return out
        out.update(ok=True, run_id=int(run_id), run_url=job_run_url(shared["job_id"], run_id),
                   message=out["message"] or f"Started {JOB_NAMES[kind]}.")
    except Exception as e:
        logger.error(f"could not start the {kind} job: {e}")
        out["message"] = f"The {kind} job could not be started: {str(e)[:250]}"
    return out
