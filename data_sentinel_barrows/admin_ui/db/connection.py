# db/connection.py

import os
import re
import time

from databricks import sql
from config.settings import DATABRICKS_HOST, DATABRICKS_TOKEN, HTTP_PATH, TARGET_CATALOG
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


def get_connection(session_configuration=None):
    """
    Returns a fresh Databricks SQL connection, authenticating per AUTH_MODE.
    """
    if AUTH_MODE == "service_principal":
        return sql.connect(
            server_hostname      = DATABRICKS_HOST,
            http_path            = HTTP_PATH,
            credentials_provider = _service_principal_credentials,
            session_configuration = session_configuration,
        )

    return sql.connect(
        server_hostname=DATABRICKS_HOST,
        http_path=HTTP_PATH,
        access_token=DATABRICKS_TOKEN,
        session_configuration=session_configuration,
    )


def _viewing_scope():
    """utils.agent_domain_state, or None when it cannot be imported."""
    try:
        from utils import agent_domain_state as ads
        return ads
    except Exception:  # pragma: no cover - app modules not on the path
        return None


def execute_query(query: str, params: dict = None, conn=None) -> pd.DataFrame:
    """
    Executes a SELECT query and returns results as a pandas DataFrame,
    limited to the domain picked in the Viewing box and to the agents
    switched on for it (see utils/agent_domain_state.scope_sql). This is
    the one place every page reads through, so the scope covers the whole
    app, including counts and totals.
    """
    ads = _viewing_scope()
    scoped = ads.scope_sql(query, params) if ads else query
    if scoped != query:
        try:
            return _execute_query_raw(scoped, params, conn)
        except Exception as e:
            # Fail open on the query, but still hide out-of-scope rows.
            logger.warning(f"Domain-scoped query failed, filtering rows instead: {str(e)[:200]}")
            return ads.filter_scope(_execute_query_raw(query, params, conn))
    return _execute_query_raw(query, params, conn)


def _execute_query_raw(query: str, params: dict = None, conn=None) -> pd.DataFrame:
    """
    Executes a SELECT query and returns results as a pandas DataFrame.
    Raises on error.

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
    if str(TARGET_CATALOG or "").strip().lower().endswith("_prd"):
        msg = (
            "Refusing write because TARGET_CATALOG points to production: "
            f"{TARGET_CATALOG}. Set TARGET_CATALOG to a non-production config catalog."
        )
        logger.error(msg)
        raise ValueError(msg)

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


# ── Shared Agent 2 job: found by name, started by the app ────────────────────
# The job is defined in jobs/agent2_reconciliation_job.json and created or updated with jobs/apply_jobs.py,
# like the Agent 1 jobs. The app never creates or edits it: it only looks it up by name and starts it.
# Job name: env AGENT2_RECON_JOB_NAME (default below); a fixed id can be set with AGENT2_RECON_JOB_ID.

RECON_JOB_NAME = (os.environ.get("AGENT2_RECON_JOB_NAME") or "agent2-reconciliation").strip()
RECON_JOB_SCHEDULE_TEXT = "every day at 07:00 UTC (for the latest day, 2 days ago)"
_JOB_ID_CACHE = {}                  # name -> (time, job id)
_JOB_ID_CACHE_SECONDS = 300


def workspace_client():
    from databricks.sdk import WorkspaceClient
    return WorkspaceClient(host=DATABRICKS_HOST, token=DATABRICKS_TOKEN, auth_type="pat")


def find_recon_job(w=None):
    """{ok, job_id, name, message}: the Agent 2 job looked up by id (env) or by name. Never creates, never raises."""
    out = {"ok": False, "job_id": None, "name": RECON_JOB_NAME, "message": ""}
    configured = (os.environ.get("AGENT2_RECON_JOB_ID") or "").strip()
    hit = _JOB_ID_CACHE.get(RECON_JOB_NAME)
    if hit and time.time() - hit[0] < _JOB_ID_CACHE_SECONDS:
        out.update(ok=True, job_id=hit[1])
        return out
    try:
        w = w or workspace_client()
        if configured.isdigit():
            w.jobs.get(int(configured))
            out.update(ok=True, job_id=int(configured))
        else:
            found = [int(j.job_id) for j in w.jobs.list(name=RECON_JOB_NAME)
                     if (getattr(getattr(j, "settings", None), "name", None) or "") == RECON_JOB_NAME]
            if len(found) > 1:
                out["message"] = (f"Several jobs are named '{RECON_JOB_NAME}' ({', '.join(map(str, sorted(found)))}). "
                                  f"Set AGENT2_RECON_JOB_ID.")
                return out
            if not found:
                out["message"] = (f"The Agent 2 job '{RECON_JOB_NAME}' does not exist. Create it with "
                                  f"python jobs/apply_jobs.py jobs/agent2_reconciliation_job.json")
                return out
            out.update(ok=True, job_id=found[0])
        _JOB_ID_CACHE[RECON_JOB_NAME] = (time.time(), out["job_id"])
    except Exception as e:
        logger.error(f"Agent 2 job lookup failed: {e}")
        out["message"] = f"The Agent 2 job could not be looked up: {str(e)[:250]}"
    return out


def job_run_url(job_id, run_id) -> str:
    if not DATABRICKS_HOST:
        return ""
    host = DATABRICKS_HOST if DATABRICKS_HOST.startswith("http") else f"https://{DATABRICKS_HOST}"
    return f"{host.rstrip('/')}/jobs/{job_id}/runs/{run_id}"


def start_recon_run(job_parameters: dict, notify_email: str = "", w=None) -> dict:
    """Starts the Agent 2 job. Never raises. Returns {ok, job_id, run_id, run_url, message}."""
    out = {"ok": False, "job_id": None, "run_id": None, "run_url": "", "message": ""}
    try:
        w = w or workspace_client()
        job = find_recon_job(w)
        out.update(job_id=job["job_id"], message=job["message"])
        if not job["ok"]:
            return out
        started = w.jobs.run_now(job_id=int(job["job_id"]), job_parameters=job_parameters)
        run_id = getattr(started, "run_id", None) or getattr(getattr(started, "response", None), "run_id", None)
        if run_id is None:
            out["message"] = "The job was found but did not return a run id."
            return out
        out.update(ok=True, run_id=int(run_id), run_url=job_run_url(job["job_id"], run_id),
                   message=f"Started {RECON_JOB_NAME}.")
    except Exception as e:
        logger.error(f"could not start the Agent 2 job: {e}")
        out["message"] = f"The Agent 2 job could not be started: {str(e)[:250]}"
    return out
