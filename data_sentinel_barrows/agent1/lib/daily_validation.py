import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import requests
from pyspark.sql import functions as F

from agent1.lib.baseline_engine import IST_ZONE, ensure_baseline_for_date
from common.schedule import dates_to_validate, is_due, normalize as normalize_schedule

logger = logging.getLogger(__name__)


def ist_today() -> date:
    return datetime.now(IST_ZONE).date()


def _safe_int(value: Any, default: int = 1) -> int:
    try:
        parsed = int(value)
    except Exception:
        return default
    return parsed if parsed >= 0 else 0


def _current_run_id(dbutils) -> Optional[str]:
    try:
        ctx = dbutils.notebook.entry_point.getDbutils().notebook().getContext()
        run_id = ctx.currentRunId()
        if run_id and run_id.isDefined():
            return str(run_id.get())
    except Exception:
        return None
    return None


def _workspace_auth(dbutils) -> Tuple[str, str]:
    ctx = dbutils.notebook.entry_point.getDbutils().notebook().getContext()
    host = str(ctx.apiUrl().get()).rstrip("/")
    token = str(ctx.apiToken().get())
    return host, token


def _table_names(catalog: str, schema: str) -> Dict[str, str]:
    base = f"{catalog}.{schema}"
    return {
        "table_registry": f"{base}.uc1_table_registry_b",
        "validation_run": f"{base}.uc1_validation_run_b",
    }


def load_active_daily_tables(spark, table_registry: str) -> List[Dict[str, Any]]:
    df = spark.table(table_registry).filter(
        (F.col("is_active") == True) & (F.upper(F.col("ingestion_frequency")) == F.lit("DAILY"))
    )
    rows = []
    for row in df.collect():
        rec = row.asDict()
        fqn = str(rec.get("fully_qualified_name") or "").strip()
        if not fqn:
            continue
        rows.append(
            {
                "fully_qualified_name": fqn,
                "validation_lag_days": _safe_int(rec.get("validation_lag_days"), 1),
                "schedule_enabled": rec.get("schedule_enabled"),
                "schedule_frequency": rec.get("schedule_frequency"),
                "schedule_days": rec.get("schedule_days"),
                "schedule_time": rec.get("schedule_time"),
                "schedule_timezone": rec.get("schedule_timezone"),
                "schedule_notify_on": rec.get("schedule_notify_on"),
                "schedule_start_hour": rec.get("schedule_start_hour"),
            }
        )
    rows.sort(key=lambda r: r["fully_qualified_name"])
    return rows


def _successful_dates(spark, validation_run: str, fqn: str) -> set:
    statuses = {"PASS", "WARNING", "CRITICAL"}
    df = spark.table(validation_run)
    if "is_superseded" in df.columns:
        df = df.filter(~F.coalesce(F.col("is_superseded"), F.lit(False)))
    df = (
        df
        .filter(F.lower(F.trim(F.col("fully_qualified_name"))) == F.lit(fqn.strip().lower()))
        .filter(F.upper(F.col("overall_status")).isin(*statuses))
        .select("business_date")
        .distinct()
    )
    return {row["business_date"] for row in df.collect() if row["business_date"] is not None}


def build_validation_plan(
    spark,
    catalog: str,
    schema: str,
    validation_date_override: str = "",
    now_ist: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    names = _table_names(catalog, schema)
    tables = load_active_daily_tables(spark, names["table_registry"])
    override_date = date.fromisoformat(validation_date_override[:10]) if validation_date_override else None
    now_ist = now_ist or datetime.now(IST_ZONE)
    plan: List[Dict[str, Any]] = []

    for table in tables:
        fqn = table["fully_qualified_name"]
        sched_cfg = normalize_schedule(
            {
                "validation_lag_days": table.get("validation_lag_days"),
                "schedule_enabled": table.get("schedule_enabled"),
                "schedule_frequency": table.get("schedule_frequency"),
                "schedule_days": table.get("schedule_days"),
                "schedule_time": table.get("schedule_time"),
                "schedule_timezone": table.get("schedule_timezone"),
                "schedule_notify_on": table.get("schedule_notify_on"),
                "schedule_start_hour": table.get("schedule_start_hour"),
            }
        )
        timezone = ZoneInfo(str(sched_cfg.get("schedule_timezone") or "Asia/Kolkata"))
        local_now = now_ist.astimezone(timezone) if now_ist.tzinfo else now_ist.replace(tzinfo=timezone)
        local_today = local_now.date()
        lag_days = int(sched_cfg["validation_lag_days"])
        target_business_date = local_today - timedelta(days=lag_days)
        existing = _successful_dates(spark, names["validation_run"], fqn)
        existing_dates = {str(dt)[:10] for dt in existing}
        if not override_date and not is_due(
            now_ist,
            sched_cfg,
            validated_dates=existing_dates,
            business_date=target_business_date,
        ):
            continue

        candidate_dates = dates_to_validate(
            today_ist=local_today,
            config=sched_cfg,
            validation_date_override=validation_date_override or None,
        )
        for dt in candidate_dates:
            if dt.isoformat() in existing_dates:
                continue
            plan.append(
                {
                    "fully_qualified_name": fqn,
                    "validation_date": dt.isoformat(),
                    "validation_lag_days": lag_days,
                    "reason": "target" if dt == candidate_dates[-1] else "catch_up",
                    "schedule_notify_on": str(sched_cfg.get("schedule_notify_on") or "FAILURES_ONLY"),
                }
            )

    plan.sort(key=lambda item: (item["fully_qualified_name"], item["validation_date"]))
    return plan


def ensure_baselines_for_plan(
    spark,
    catalog: str,
    schema: str,
    plan: List[Dict[str, Any]],
) -> Dict[str, Any]:
    # Deprecated for per-table agent1-validation flows; retained for shared legacy daily pipeline callers.
    results = []
    failures = []
    seen = set()
    for item in plan:
        key = (item["fully_qualified_name"], item["validation_date"])
        if key in seen:
            continue
        seen.add(key)
        fqn, business_date = key
        try:
            summary = ensure_baseline_for_date(
                spark=spark,
                catalog=catalog,
                schema=schema,
                fqn=fqn,
                business_date=business_date,
                dry_run=False,
            )
            results.append({"fqn": fqn, "business_date": business_date, "status": "ok", "summary": summary})
        except Exception as exc:
            logger.exception("ensure_baseline_for_date failed for %s %s", fqn, business_date)
            failures.append({"fqn": fqn, "business_date": business_date, "error": str(exc)})
    return {"results": results, "failures": failures}


def _resolve_job_id(host: str, token: str, job_name: str) -> Optional[int]:
    offset = 0
    limit = 25
    while True:
        resp = requests.get(
            f"{host}/api/2.1/jobs/list",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            params={"limit": limit, "offset": offset, "name": job_name},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        jobs = payload.get("jobs") or []
        for job in jobs:
            settings = job.get("settings") or {}
            if (settings.get("name") or "").strip() == job_name:
                return int(job.get("job_id"))
        if not payload.get("has_more"):
            return None
        offset += len(jobs) if jobs else limit


def _job_parameter_names(host: str, token: str, job_id: int) -> set:
    resp = requests.get(
        f"{host}/api/2.1/jobs/get",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        params={"job_id": int(job_id)},
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json() or {}
    settings = payload.get("settings") or {}
    params = settings.get("parameters") or []
    names = set()
    for param in params:
        if not isinstance(param, dict):
            continue
        name = str(param.get("name") or "").strip()
        if name:
            names.add(name)
    return names


def _has_active_manual_run_for_date(
    host: str,
    token: str,
    validation_job_id: int,
    fqn: str,
    business_date: str,
) -> bool:
    offset = 0
    limit = 25
    while True:
        resp = requests.get(
            f"{host}/api/2.1/jobs/runs/list",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            params={
                "job_id": int(validation_job_id),
                "active_only": "true",
                "limit": limit,
                "offset": offset,
            },
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        runs = payload.get("runs") or []
        for run in runs:
            params = run.get("job_parameters") or {}
            run_fqn = str(params.get("fqn") or "").strip().lower()
            run_date = str(params.get("business_date") or "").strip()
            run_type = str(params.get("run_type") or "").strip().upper()
            trigger_source = str(params.get("trigger_source") or "").strip().upper()
            if run_fqn == fqn.strip().lower() and run_date == business_date and (
                run_type == "MANUAL" or trigger_source == "MANUAL"
            ):
                return True
        if not payload.get("has_more"):
            return False
        offset += len(runs) if runs else limit


def _already_validated(spark, validation_run: str, fqn: str, business_date: str) -> bool:
    statuses = {"PASS", "WARNING", "CRITICAL"}
    df = spark.table(validation_run)
    if "is_superseded" in df.columns:
        df = df.filter(~F.coalesce(F.col("is_superseded"), F.lit(False)))
    count = (
        df
        .filter(F.lower(F.trim(F.col("fully_qualified_name"))) == F.lit(fqn.strip().lower()))
        .filter(F.col("business_date") == F.lit(business_date))
        .filter(F.upper(F.col("overall_status")).isin(*statuses))
        .limit(1)
        .count()
    )
    return count > 0


def _find_task_run_id(run_payload: Dict[str, Any], task_key: str) -> Optional[int]:
    tasks = (run_payload or {}).get("tasks") or []
    for task in tasks:
        if str((task or {}).get("task_key") or "").strip() != task_key:
            continue
        run_id = (task or {}).get("run_id")
        try:
            return int(run_id)
        except Exception:
            return None
    return None


def _lookup_latest_validation_run_id(
    spark,
    validation_run: str,
    fqn: str,
    business_date: str,
) -> str:
    df = spark.table(validation_run)
    if "is_superseded" in df.columns:
        df = df.filter(~F.coalesce(F.col("is_superseded"), F.lit(False)))
    df = (
        df
        .filter(F.lower(F.trim(F.col("fully_qualified_name"))) == F.lit(fqn.strip().lower()))
        .filter(F.col("business_date") == F.lit(business_date))
        .filter(F.col("validation_run_id").isNotNull())
    )
    if "created_timestamp" in df.columns:
        df = df.orderBy(F.col("created_timestamp").desc())
    row = df.select("validation_run_id").limit(1).collect()
    if not row:
        return ""
    run_id = row[0]["validation_run_id"]
    return str(run_id).strip() if run_id is not None else ""


def run_validations_for_plan(
    spark,
    dbutils,
    catalog: str,
    schema: str,
    plan: List[Dict[str, Any]],
    validation_job_name: str = "agent1-validation",
) -> Dict[str, Any]:
    names = _table_names(catalog, schema)
    host, token = _workspace_auth(dbutils)
    validation_job_id = _resolve_job_id(host, token, validation_job_name)
    if validation_job_id is None:
        raise RuntimeError(f"Could not resolve job id for {validation_job_name}")
    try:
        defined_job_params = _job_parameter_names(host, token, validation_job_id)
    except Exception:
        logger.warning(
            "Could not read defined job parameters for job_id=%s; sending default parameter set.",
            validation_job_id,
            exc_info=True,
        )
        defined_job_params = set()

    pipeline_run_id = _current_run_id(dbutils)
    run_ids: List[str] = []
    failures = []
    skipped = []
    executed = []

    for item in plan:
        fqn = item["fully_qualified_name"]
        business_date = item["validation_date"]
        notify_on = str(item.get("schedule_notify_on") or "FAILURES_ONLY").strip().upper()
        send_alerts = "false" if notify_on == "NONE" else "true"
        if _already_validated(spark, names["validation_run"], fqn, business_date):
            msg = f"{fqn} {business_date}: already validated"
            print(msg)
            skipped.append({"fqn": fqn, "business_date": business_date, "reason": "already validated"})
            continue
        if _has_active_manual_run_for_date(host, token, validation_job_id, fqn, business_date):
            msg = f"{fqn} {business_date}: manual run in progress; skipping"
            print(msg)
            skipped.append({"fqn": fqn, "business_date": business_date, "reason": "manual run in progress"})
            continue
        payload = {
            "job_id": int(validation_job_id),
            "job_parameters": {
                "catalog": catalog,
                "schema": schema,
                "fqn": fqn,
                "business_date": business_date,
                "trigger_source": "SCHEDULE",
                "run_type": "SCHEDULED",
                "pipeline_run_id": pipeline_run_id or "",
                "send_alerts": send_alerts,
            },
        }
        if defined_job_params:
            payload["job_parameters"] = {
                k: v for k, v in payload["job_parameters"].items() if k in defined_job_params
            }
        try:
            resp = requests.post(
                f"{host}/api/2.1/jobs/run-now",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            job_run_id = int((resp.json() or {}).get("run_id"))
            wait_payload = _wait_for_run(host, token, job_run_id)
            result = wait_payload.get("state") or {}
            if (result.get("result_state") or "").upper() != "SUCCESS":
                failures.append(
                    {
                        "fqn": fqn,
                        "business_date": business_date,
                        "error": str(result.get("state_message") or "validation failed"),
                    }
                )
                continue
            validate_task_run_id = _find_task_run_id(wait_payload, "validate")
            run_id = ""
            if validate_task_run_id is not None:
                try:
                    output = _fetch_notebook_output(host, token, validate_task_run_id)
                    run_id = str((output or {}).get("validation_run_id") or "").strip()
                except Exception:
                    logger.warning(
                        "Could not read validate task output for %s %s (job_run_id=%s, task_run_id=%s).",
                        fqn,
                        business_date,
                        job_run_id,
                        validate_task_run_id,
                        exc_info=True,
                    )
            else:
                logger.warning(
                    "Run payload missing validate task run_id for %s %s (job_run_id=%s).",
                    fqn,
                    business_date,
                    job_run_id,
                )
            if not run_id:
                run_id = _lookup_latest_validation_run_id(spark, names["validation_run"], fqn, business_date)
                if not run_id:
                    logger.warning(
                        "Could not resolve validation_run_id for %s %s after successful run.",
                        fqn,
                        business_date,
                    )
            if run_id:
                run_ids.append(run_id)
            executed.append(
                {
                    "fqn": fqn,
                    "business_date": business_date,
                    "job_run_id": job_run_id,
                    "validate_task_run_id": validate_task_run_id,
                    "validation_run_id": run_id,
                }
            )
        except Exception as exc:
            logger.exception("Validation failed for %s %s", fqn, business_date)
            failures.append({"fqn": fqn, "business_date": business_date, "error": str(exc)})

    return {
        "run_ids": run_ids,
        "executed": executed,
        "skipped": skipped,
        "failures": failures,
        "pipeline_run_id": pipeline_run_id,
    }


def _wait_for_run(host: str, token: str, run_id: int, timeout_seconds: int = 3600) -> Dict[str, Any]:
    deadline = datetime.utcnow() + timedelta(seconds=timeout_seconds)
    while True:
        resp = requests.get(
            f"{host}/api/2.1/jobs/runs/get",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            params={"run_id": int(run_id)},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        state = payload.get("state") or {}
        life_cycle = (state.get("life_cycle_state") or "").upper()
        if life_cycle in {"TERMINATED", "INTERNAL_ERROR", "SKIPPED"}:
            return payload
        if datetime.utcnow() >= deadline:
            raise TimeoutError(f"Timed out waiting for run_id={run_id}")
        import time
        time.sleep(10)


def _fetch_notebook_output(host: str, token: str, run_id: int) -> Dict[str, Any]:
    resp = requests.get(
        f"{host}/api/2.1/jobs/runs/get-output",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        params={"run_id": int(run_id)},
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json() or {}
    result = ((payload.get("notebook_output") or {}).get("result") or "").strip()
    if not result:
        return {}
    try:
        parsed = json.loads(result)
    except Exception:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def run_ai_summary_for_run_ids(
    dbutils,
    catalog: str,
    schema: str,
    validation_run_ids: List[str],
    summary_notebook_path: str,
) -> Dict[str, Any]:
    del dbutils, summary_notebook_path
    validation_run_table = _table_names(catalog, schema)["validation_run"]
    run_ids = [str(r).strip() for r in (validation_run_ids or []) if str(r).strip()]
    if not run_ids:
        return {"done": [], "failures": [], "statuses": []}

    from pyspark.sql import SparkSession

    spark = SparkSession.getActiveSession()
    if spark is None:
        raise RuntimeError("No active Spark session available for AI status lookup.")

    rows = (
        spark.table(validation_run_table)
        .filter(F.col("validation_run_id").isin(run_ids))
        .select("validation_run_id", "ai_enrichment_status", "total_checks_critical")
        .collect()
    )
    by_id = {str(r["validation_run_id"]): r for r in rows if r["validation_run_id"] is not None}

    done = []
    failures = []
    statuses = []
    for run_id in run_ids:
        row = by_id.get(run_id)
        if row is None:
            statuses.append(
                {
                    "validation_run_id": run_id,
                    "ai_enrichment_status": "UNKNOWN",
                    "total_checks_critical": None,
                }
            )
            continue
        ai_status = str(row["ai_enrichment_status"] or "").strip().upper()
        total_critical = int(row["total_checks_critical"] or 0)
        statuses.append(
            {
                "validation_run_id": run_id,
                "ai_enrichment_status": ai_status or "UNKNOWN",
                "total_checks_critical": total_critical,
            }
        )
        if total_critical >= 1 and ai_status in {"PENDING", "FAILED"}:
            failures.append(
                {
                    "validation_run_id": run_id,
                    "error": f"AI enrichment status is {ai_status} with {total_critical} critical check(s).",
                }
            )
        else:
            done.append(run_id)
    return {"done": done, "failures": failures, "statuses": statuses}
