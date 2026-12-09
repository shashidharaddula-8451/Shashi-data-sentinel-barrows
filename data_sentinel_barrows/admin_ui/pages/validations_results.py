# pages/validations_results.py

from __future__ import annotations

import json
import logging
import os
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import dash
import dash_ag_grid as dag
import dash_bootstrap_components as dbc
import pandas as pd
import requests
from dash import ALL, Input, Output, State, callback, ctx, dcc, html

from components.alerts import (
    AG_STATUS_CELL_STYLE_JS,
    STATUS_COLOR,
    STATUS_EMOJI,
    ag_grid_props,
    build_alert_card_body,
    build_alert_modal,
    compute_signed_deviation,
    error_alert,
    fmt_deviation,
    fmt_number,
    fmt_threshold,
    info_alert,
)
from config.settings import TARGET_CATALOG, TARGET_SCHEMA
from utils.agent_domain_state import query_for

# Hides Validation rows for domains where an admin switched Validation off.
execute_query = query_for("VALIDATION")
from db.queries import (
    get_validation_results_for_run,
    get_validation_run_summary,
)
from db.schema_check import MIGRATION_HINTS, get_schema_snapshot
from utils.table_options import (
    disambiguate_table_labels as _disambiguate_table_labels,
    table_option as _table_option,
)
from utils.baseline_job import (
    DEFAULT_VALIDATION_JOB_NAME,
    DEFAULT_VALIDATION_RANGE_JOB_NAME,
    resolve_job_id,
)
from utils.check_detail_summary import summarize_check_detail
from common.schedule import describe as describe_schedule, next_runs as schedule_next_runs, normalize as normalize_schedule
from common.check_catalog import (
    BASELINE_FREE_CHECKS,
    LABELS as CHECK_LABELS,
    canonical_check_name,
    threshold_unit as catalog_threshold_unit,
)

logger = logging.getLogger(__name__)

CATALOG = TARGET_CATALOG
SCHEMA = TARGET_SCHEMA
TABLE_REGISTRY = f"{CATALOG}.{SCHEMA}.uc1_table_registry_b"
BASELINE_METRICS = f"{CATALOG}.{SCHEMA}.uc1_baseline_metrics_b"
VALIDATION_RESULTS = f"{CATALOG}.{SCHEMA}.uc1_validation_results_b"

STAGE_KEY_TO_LABEL = {
    "ensure_baseline": "Baseline check",
    "validate": "Validation",
    "ai_summary": "AI summary",
}
STAGE_ORDER = ["validate", "ai_summary"]
RECENT_RUNS_PAGE_SIZE = 5  # rows per page in the Recent runs card
DRAINING_LABEL = "Daily validation in progress"
IST_ZONE = ZoneInfo("Asia/Kolkata")
DAILY_VALIDATION_JOB_NAME = DEFAULT_VALIDATION_JOB_NAME
SCHEDULE_LOOKUP_TTL_SECONDS = 300
_SCHEDULE_LOOKUP_CACHE: Dict[str, Any] = {"text": "", "expires_at": 0.0}
RUN_STATUS_CELL_STYLE_JS = """
    function(params) {
        var val = String(params.value || '').toUpperCase();
        if (val === 'CRITICAL') return {color: '#ff4444', fontWeight: 'bold'};
        if (val === 'WARNING')  return {color: '#b45309', fontWeight: 'bold'};
        if (val === 'PASS')     return {color: '#047857', fontWeight: 'bold'};
        if (val === 'ERROR')    return {color: '#6b7280', fontWeight: 'bold'};
        if (val === 'REPLACED BY A LATER RUN') return {color: '#6b7280', fontWeight: 'bold'};
        return null;
    }
"""


def _display_column_name(value: Any) -> str:
    """Column label for the grid: NULL / NaN / blank means a table-level check."""
    if value is None:
        return "table-level"
    try:
        if pd.isna(value):
            return "table-level"
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return text if text and text.lower() not in ("nan", "none") else "table-level"


def _check_type_label(check_type: str) -> str:
    raw = canonical_check_name(check_type)
    if not raw:
        return ""
    return CHECK_LABELS.get(raw, raw.replace("_", " ").title())


def _check_type_unit(check_type: str) -> str:
    unit = str(catalog_threshold_unit(check_type) or "%").strip()
    return unit if unit else "%"


def _fmt_value_with_unit(value: Any, unit: str) -> str:
    base = fmt_threshold(value)
    if base == "—":
        return base
    return f"{base} {unit}".strip()


def _append_unit_text(text_value: str, unit: str) -> str:
    text = str(text_value or "").strip()
    if not text or text == "—":
        return "—"
    return f"{text} {unit}".strip()


def _merge_check_type_history_series(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    merged: Dict[Tuple[str, str], int] = {}
    for row in rows or []:
        bdate = str(row.get("business_date") or "")[:10]
        check_name = canonical_check_name(row.get("check_type"))
        if not bdate or not check_name:
            continue
        count = _safe_int(row.get("count"), default=0)
        merged[(bdate, check_name)] = merged.get((bdate, check_name), 0) + count
    return [
        {"business_date": bdate, "check_type": check_type, "count": count}
        for (bdate, check_type), count in sorted(merged.items())
    ]


def _normalize_host(host: str) -> str:
    host = (host or "").strip()
    if not host:
        return ""
    if not host.startswith("http://") and not host.startswith("https://"):
        host = f"https://{host}"
    return host.rstrip("/")


def _headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def _short_error(exc: Exception, limit: int = 300) -> str:
    msg = str(exc).strip() or exc.__class__.__name__
    return msg[:limit]


def _cron_schedule_text_ist(quartz_cron_expression: str) -> str:
    parts = str(quartz_cron_expression or "").strip().split()
    if len(parts) < 3:
        return ""
    minute_raw = parts[1]
    hour_raw = parts[2]
    if not minute_raw.isdigit():
        return ""
    minute = int(minute_raw)
    if hour_raw == "*":
        return f"hourly at :{minute:02d}"
    if hour_raw.isdigit():
        return f"{int(hour_raw):02d}:{minute:02d}"
    return ""


def _daily_auto_validation_text() -> str:
    now = time.time()
    if _SCHEDULE_LOOKUP_CACHE["expires_at"] > now and _SCHEDULE_LOOKUP_CACHE["text"]:
        return str(_SCHEDULE_LOOKUP_CACHE["text"])

    host = _normalize_host(os.environ.get("DATABRICKS_HOST", ""))
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    text = "Daily auto-validation: not set up"

    if host and token:
        try:
            resp = requests.get(
                f"{host}/api/2.1/jobs/list",
                headers=_headers(token),
                params={"name": DAILY_VALIDATION_JOB_NAME, "limit": 25, "offset": 0},
                timeout=30,
            )
            resp.raise_for_status()
            jobs = (resp.json() or {}).get("jobs") or []
            exact = [
                job
                for job in jobs
                if str((job.get("settings") or {}).get("name") or "").strip() == DAILY_VALIDATION_JOB_NAME
            ]
            if exact:
                settings = exact[0].get("settings") or {}
                schedule = settings.get("schedule") or {}
                pause_status = str(schedule.get("pause_status") or "").upper()
                if pause_status == "PAUSED":
                    text = "Daily auto-validation: paused"
                else:
                    schedule_text = _cron_schedule_text_ist(str(schedule.get("quartz_cron_expression") or ""))
                    if schedule_text:
                        tz_id = str(schedule.get("timezone_id") or "").strip() or "UTC"
                        tz_label = {"Asia/Kolkata": "IST", "America/New_York": "ET"}.get(tz_id, tz_id)
                        text = f"Daily auto-validation: {schedule_text} {tz_label} (each table uses its own lag)."
                    else:
                        text = "Daily auto-validation: not set up"
        except Exception as exc:
            logger.warning("Could not resolve daily validation schedule: %s", _short_error(exc))

    _SCHEDULE_LOOKUP_CACHE["text"] = text
    _SCHEDULE_LOOKUP_CACHE["expires_at"] = now + SCHEDULE_LOOKUP_TTL_SECONDS
    return text


def _selected_table_schedule_text(selected_table: str) -> str:
    fqn = str(selected_table or "").strip()
    if not fqn:
        return "All active tables are validated by the same daily job."
    try:
        df = execute_query(
            f"""
            SELECT
              schedule_enabled,
              schedule_frequency,
              schedule_days,
              schedule_time,
              schedule_timezone,
              schedule_notify_on,
              validation_lag_days,
              schedule_start_hour
            FROM {TABLE_REGISTRY}
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
            ORDER BY registered_timestamp DESC
            LIMIT 1
            """,
            {"fqn": fqn},
        )
        if df.empty:
            return "All active tables are validated by the same daily job."
        meta = df.iloc[0].to_dict()
        return describe_schedule(normalize_schedule(meta))
    except Exception:
        logger.exception("Could not load schedule text for %s", fqn)
        return "All active tables are validated by the same daily job."


def _format_next_run_label(run_dt: datetime) -> str:
    hour = run_dt.strftime("%I").lstrip("0") or "12"
    return f"{run_dt.strftime('%d %b %Y')}, {hour}:{run_dt.strftime('%M %p')}"


def _recent_runs_empty_message_for_table(selected_table_fqn: str) -> str:
    fqn = str(selected_table_fqn or "").strip()
    table_name = fqn if fqn else "selected table"
    if not fqn:
        return "No runs found for the selected filters."
    try:
        df = execute_query(
            f"""
            SELECT
              schedule_enabled,
              schedule_frequency,
              schedule_days,
              schedule_time,
              schedule_timezone,
              schedule_notify_on,
              validation_lag_days,
              schedule_start_hour
            FROM {TABLE_REGISTRY}
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
              AND COALESCE(is_active, true) = true
            ORDER BY registered_timestamp DESC
            LIMIT 1
            """,
            {"fqn": fqn},
        )
        if df is None or df.empty:
            return f"No validation runs yet for {table_name}."
        meta = df.iloc[0].to_dict()
        cfg = normalize_schedule(meta)
        if not bool(cfg.get("schedule_enabled")):
            return f"No validation runs yet for {table_name}. Scheduling is off."
        next_runs = schedule_next_runs(datetime.now(IST_ZONE), cfg, count=1)
        if not next_runs:
            return f"No validation runs yet for {table_name}. Scheduling is off."
        return (
            f"No validation runs yet for {table_name}. "
            f"Next scheduled run: {_format_next_run_label(next_runs[0])}."
        )
    except Exception:
        logger.exception("Could not compute recent-runs empty message for %s", fqn)
        return f"No validation runs yet for {table_name}."


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _fmt_human_date(raw_value: Any) -> str:
    raw = str(raw_value or "").strip()
    if not raw:
        return ""
    try:
        return date.fromisoformat(raw[:10]).strftime("%d %b %Y")
    except Exception:
        return raw[:10]


def _baseline_period_text(window_start: Any, window_end: Any, mode: Any) -> str:
    start_text = _fmt_human_date(window_start)
    end_text = _fmt_human_date(window_end)
    if not start_text or not end_text:
        return "Not recorded"
    suffix = " (custom)" if str(mode or "").strip().upper() == "CUSTOM" else ""
    return f"{start_text} - {end_text}{suffix}"


def _normalize_baseline_column_name(value: Any) -> str:
    raw = _display_column_name(value)
    if raw.lower() == "table-level":
        return "__table__"
    return raw


def _anchor_for_business_date(value: Any) -> Optional[str]:
    try:
        dt = date.fromisoformat(str(value or "")[:10])
    except Exception:
        return None
    return date(dt.year, dt.month, 15 if dt.day >= 15 else 1).isoformat()


def _load_baseline_period_map(
    fully_qualified_name: str,
    business_date_key: str,
    lookup_keys: List[Tuple[str, str, str]],
) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    if not fully_qualified_name or not lookup_keys or not business_date_key:
        return {}
    try:
        biz_dt = date.fromisoformat(business_date_key[:10])
    except Exception:
        return {}
    min_date = (biz_dt - timedelta(days=62)).isoformat()
    max_date = biz_dt.isoformat()
    df = execute_query(
        f"""
        SELECT
            column_name,
            check_type,
            baseline_date,
            baseline_window_start,
            baseline_window_end,
            baseline_mode,
            computed_timestamp
        FROM {BASELINE_METRICS}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
          AND baseline_date >= :min_date
          AND baseline_date <= :max_date
        ORDER BY computed_timestamp DESC
        """,
        {
            "fqn": fully_qualified_name,
            "min_date": min_date,
            "max_date": max_date,
        },
    )
    if df is None or df.empty:
        return {}
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for _, baseline_row in df.iterrows():
        grouped.setdefault((
            _normalize_baseline_column_name(baseline_row.get("column_name")),
            canonical_check_name(baseline_row.get("check_type")),
        ), []).append({
            "baseline_date_key": str(baseline_row.get("baseline_date") or "")[:10],
            "baseline_window_start": baseline_row.get("baseline_window_start"),
            "baseline_window_end": baseline_row.get("baseline_window_end"),
            "baseline_mode": baseline_row.get("baseline_mode"),
        })

    for rows in grouped.values():
        rows.sort(key=lambda item: (item.get("baseline_date_key") or ""), reverse=True)

    out: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for column_key, check_type, wanted_date_key in lookup_keys:
        options = grouped.get((column_key, check_type), [])
        if not options:
            continue
        preferred = None
        if wanted_date_key:
            preferred = next((row for row in options if row.get("baseline_date_key") == wanted_date_key), None)
        if preferred is None:
            preferred = next((row for row in options if str(row.get("baseline_date_key") or "") <= business_date_key), None)
        if preferred is None:
            continue
        out[(column_key, check_type, wanted_date_key)] = preferred
    return out


def _schema_blocking_message(required_tables: List[str]) -> str:
    snapshot = get_schema_snapshot()
    missing = snapshot.get("missing") or {}
    needed_details = []
    for table in required_tables:
        for col in missing.get(table, []):
            migration = MIGRATION_HINTS.get(table, {}).get(col, "agent1/admin/ddl_scripts.ipynb")
            needed_details.append((table, col, migration))
    if not needed_details:
        return ""
    migrations = sorted({item[2] for item in needed_details})
    return f"Database update needed: run {', '.join(migrations)}"


def _validation_results_query_for_run(validation_run_id: str, include_baseline_columns: bool = True):
    baseline_cols = """
            baseline_date,
            baseline_window_start,
            baseline_window_end,
    """ if include_baseline_columns else """
            CAST(NULL AS DATE) AS baseline_date,
            CAST(NULL AS DATE) AS baseline_window_start,
            CAST(NULL AS DATE) AS baseline_window_end,
    """
    query = f"""
        SELECT
            result_id,
            check_type,
            check_level,
            column_name,
            check_status,
            ROUND(observed_value, 6)        AS observed_value,
            ROUND(baseline_value, 6)        AS baseline_value,
            ROUND(deviation_percentage, 4)  AS deviation_pct,
            threshold_warning,
            threshold_critical,
{baseline_cols}
            ai_summary,
            ai_recommended_action,
            ai_failure_category,
            ROUND(ai_confidence_score, 2)   AS ai_confidence_score,
            check_detail,
            ROUND(check_duration_seconds, 3) AS duration_sec
        FROM {VALIDATION_RESULTS}
        WHERE validation_run_id = :validation_run_id
        ORDER BY
            CASE check_status
                WHEN 'CRITICAL' THEN 1
                WHEN 'WARNING'  THEN 2
                WHEN 'ERROR'    THEN 3
                WHEN 'PASS'     THEN 4
                ELSE 5
            END,
            check_type,
            column_name
    """
    return query, {"validation_run_id": validation_run_id}


def validate_run_business_date(value: str, today: Optional[date] = None) -> date:
    if not value:
        raise ValueError("Select a business date.")
    today = today or date.today()
    try:
        selected = date.fromisoformat(str(value)[:10])
    except Exception as exc:
        raise ValueError("Invalid date format. Expected YYYY-MM-DD.") from exc
    if selected >= today:
        raise ValueError("Business date must be on or before yesterday.")
    return selected


def _yesterday_ist() -> date:
    return datetime.now(IST_ZONE).date() - timedelta(days=1)


def _is_active_table(fqn: str) -> bool:
    df = execute_query(
        f"""
        SELECT 1
        FROM {TABLE_REGISTRY}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
          AND COALESCE(is_active, true) = true
        LIMIT 1
        """,
        {"fqn": fqn},
    )
    return not df.empty


def _build_date_range(
    start_date_value: str,
    end_date_value: str,
    max_days: int = 31,
) -> Tuple[List[date], Optional[str]]:
    if not start_date_value or not end_date_value:
        return [], "Select both start and end dates."
    try:
        start_dt = date.fromisoformat(str(start_date_value)[:10])
        end_dt = date.fromisoformat(str(end_date_value)[:10])
    except Exception:
        return [], "Invalid date format. Expected YYYY-MM-DD."
    if start_dt > end_dt:
        return [], "Start date must be on or before end date."
    yday = _yesterday_ist()
    if end_dt > yday:
        return [], "End date must be on or before yesterday (IST)."
    days = (end_dt - start_dt).days + 1
    if days > max_days:
        return [], f"Date range can include at most {max_days} days."
    return [start_dt + timedelta(days=i) for i in range(days)], None


def _existing_success_dates_for_table(fqn: str) -> set:
    df = execute_query(
        f"""
        SELECT DISTINCT business_date
        FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
          AND UPPER(COALESCE(overall_status, '')) IN ('PASS', 'WARNING', 'CRITICAL')
          AND COALESCE(is_superseded, false) = false
        """,
        {"fqn": fqn},
    )
    values = set()
    for _, row in df.iterrows():
        raw = row.get("business_date")
        if raw is None:
            continue
        values.add(str(raw)[:10])
    return values


def _resolve_validation_jobs(host: str, token: str) -> Tuple[Optional[int], str, Optional[int], str]:
    validation_job_id, validation_source = resolve_job_id(
        host=host,
        token=token,
        env_id_var="VALIDATION_JOB_ID",
        env_name_var="VALIDATION_JOB_NAME",
        default_name=DEFAULT_VALIDATION_JOB_NAME,
    )
    range_job_id, range_source = resolve_job_id(
        host=host,
        token=token,
        env_id_var="VALIDATION_RANGE_JOB_ID",
        env_name_var="VALIDATION_RANGE_JOB_NAME",
        default_name=DEFAULT_VALIDATION_RANGE_JOB_NAME,
    )
    return validation_job_id, validation_source, range_job_id, range_source


def _list_active_runs(host: str, token: str, job_id: int) -> List[Dict[str, Any]]:
    all_runs: List[Dict[str, Any]] = []
    offset = 0
    limit = 25
    while True:
        response = requests.get(
            f"{host}/api/2.1/jobs/runs/list",
            headers=_headers(token),
            params={
                "job_id": int(job_id),
                "active_only": "true",
                "limit": limit,
                "offset": offset,
            },
            timeout=30,
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"runs/list failed ({response.status_code}): {response.text[:300]}"
            )
        response.raise_for_status()
        payload = response.json() or {}
        runs = payload.get("runs") or []
        all_runs.extend(runs)
        if not payload.get("has_more"):
            break
        offset += len(runs) if runs else limit
    return all_runs


def _has_active_app_run_for_table(host: str, token: str, job_ids: List[int], fqn: str) -> bool:
    """True while any run started from the app (single date or range) is active for this table."""
    target_fqn = (fqn or "").strip().lower()
    for job_id in job_ids:
        for run in _list_active_runs(host, token, int(job_id)):
            params = _extract_run_params(run)
            if (params.get("fqn") or "").strip().lower() == target_fqn \
                    and (params.get("trigger_source") or "").strip().upper() == "APP":
                return True
    return False


def _has_manual_run_for_table(host: str, token: str, job_ids: List[int], fqn: str) -> bool:
    target_fqn = (fqn or "").strip().lower()
    for job_id in job_ids:
        runs = _list_active_runs(host, token, int(job_id))
        for run in runs:
            params = _extract_run_params(run)
            run_fqn = (params.get("fqn") or "").strip().lower()
            trigger_source = (params.get("trigger_source") or "").strip().upper()
            run_type = (params.get("run_type") or "").strip().upper()
            if run_fqn != target_fqn:
                continue
            if trigger_source == "MANUAL" or run_type == "MANUAL":
                return True
    return False


def _duration_seconds(start_ms: Optional[int], end_ms: Optional[int]) -> Optional[int]:
    if not start_ms:
        return None
    end_value = end_ms or int(datetime.now().timestamp() * 1000)
    if end_value < start_ms:
        return None
    return int((end_value - start_ms) / 1000)


def _fmt_duration(total_seconds: Optional[int]) -> str:
    if total_seconds is None:
        return "—"
    if total_seconds < 60:
        return f"{total_seconds}s"
    minutes = total_seconds // 60
    seconds = total_seconds % 60
    return f"{minutes}m {seconds}s"


def map_task_state(life_cycle_state: str, result_state: str) -> str:
    life = (life_cycle_state or "").upper()
    result = (result_state or "").upper()
    if result == "SKIPPED":
        return "skipped"
    if life in {"PENDING", "QUEUED", "BLOCKED", "WAITING_FOR_RETRY"}:
        return "waiting"
    if life in {"RUNNING", "TERMINATING"}:
        return "running"
    if life == "TERMINATED" and result == "SUCCESS":
        return "done"
    if life in {"INTERNAL_ERROR"}:
        return "failed"
    if life == "TERMINATED":
        return "failed"
    return "waiting"


def _extract_run_params(run_payload: Dict[str, Any]) -> Dict[str, str]:
    def _from_list(items: Any) -> Dict[str, str]:
        out: Dict[str, str] = {}
        if not isinstance(items, list):
            return out
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            value = item.get("value")
            if value is None:
                value = item.get("default")
            if value is None:
                continue
            out[name] = str(value)
        return out

    if isinstance(run_payload.get("job_parameters"), dict):
        return {
            str(k): str(v)
            for k, v in (run_payload.get("job_parameters") or {}).items()
        }
    params_list = _from_list(run_payload.get("job_parameters"))
    if params_list:
        return params_list
    overriding = run_payload.get("overriding_parameters") or {}
    if isinstance(overriding.get("job_parameters"), dict):
        return {
            str(k): str(v)
            for k, v in (overriding.get("job_parameters") or {}).items()
        }
    params_list = _from_list(overriding.get("job_parameters"))
    if params_list:
        return params_list
    return {}


def find_duplicate_active_run(
    host: str,
    token: str,
    job_id: int,
    fqn: str,
    business_date: str,
) -> Optional[Dict[str, Any]]:
    offset = 0
    limit = 25  # Databricks jobs/runs/list maximum
    while True:
        response = requests.get(
            f"{host}/api/2.1/jobs/runs/list",
            headers=_headers(token),
            params={
                "job_id": int(job_id),
                "active_only": "true",
                "limit": limit,
                "offset": offset,
            },
            timeout=30,
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"runs/list failed ({response.status_code}): {response.text[:300]}"
            )
        response.raise_for_status()
        payload = response.json() or {}
        runs = payload.get("runs") or []
        for run in runs:
            params = _extract_run_params(run)
            run_fqn = (params.get("fqn") or "").strip().lower()
            run_business_date = (params.get("business_date") or "").strip()
            if (
                run_business_date == business_date
                and (
                    run_fqn == fqn.strip().lower()
                    or run_fqn == ""
                )
            ):
                return run
        if not payload.get("has_more"):
            return None
        offset += len(runs) if runs else limit


def has_active_scheduled_run_for_table(
    host: str,
    token: str,
    job_id: int,
    fqn: str,
) -> bool:
    offset = 0
    limit = 25
    target_fqn = (fqn or "").strip().lower()
    while True:
        response = requests.get(
            f"{host}/api/2.1/jobs/runs/list",
            headers=_headers(token),
            params={
                "job_id": int(job_id),
                "active_only": "true",
                "limit": limit,
                "offset": offset,
            },
            timeout=30,
        )
        response.raise_for_status()
        payload = response.json() or {}
        runs = payload.get("runs") or []
        for run in runs:
            params = _extract_run_params(run)
            run_fqn = (params.get("fqn") or "").strip().lower()
            trigger_source = (params.get("trigger_source") or "").strip().upper()
            run_type = (params.get("run_type") or "").strip().upper()
            if run_fqn == target_fqn and (trigger_source == "SCHEDULED" or run_type == "SCHEDULED"):
                return True
        if not payload.get("has_more"):
            return False
        offset += len(runs) if runs else limit


def _parse_notebook_output(output_text: str) -> Dict[str, Any]:
    raw = (output_text or "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _task_icon(step_state: str):
    if step_state == "running":
        return html.Span(
            [html.Span(dbc.Spinner(size="sm", color="primary"), className="me-1"), "Running"],
            className="text-primary",
        )
    if step_state == "done":
        return html.Span("✅ Done", className="text-success")
    if step_state == "skipped":
        return html.Span("➖ Skipped", className="text-secondary")
    if step_state == "failed":
        return html.Span("❌ Failed", className="text-danger")
    return html.Span("● Waiting", className="text-secondary")


def _load_active_table_options() -> List[Dict[str, str]]:
    df = execute_query(f"SELECT * FROM {TABLE_REGISTRY} WHERE is_active = true")
    if df.empty or "fully_qualified_name" not in df.columns:
        return []

    ts_col = None
    for candidate in [
        "registered_timestamp",
        "created_timestamp",
        "registration_timestamp",
        "onboarded_timestamp",
        "created_at",
    ]:
        if candidate in df.columns:
            ts_col = candidate
            break

    work = df.copy()
    work["_fqn_norm"] = work["fully_qualified_name"].astype(str).str.strip().str.lower()
    if ts_col:
        work = work.sort_values(by=[ts_col], ascending=False, na_position="last")
    work = work.drop_duplicates(subset=["_fqn_norm"], keep="first")

    options = []
    for _, row in work.sort_values(by=["fully_qualified_name"]).iterrows():
        fqn = str(row.get("fully_qualified_name") or "").strip()
        if not fqn:
            continue
        options.append(_table_option(fqn))
    return _disambiguate_table_labels(options)


def _history_table_filter_options() -> List[Dict[str, str]]:
    active_fqns: Dict[str, Dict[str, str]] = {}
    for opt in _load_active_table_options():
        fqn = str(opt.get("value") or "").strip()
        if not fqn:
            continue
        active_fqns[fqn.lower()] = _table_option(fqn)

    runs_df = execute_query(
        f"""
        SELECT DISTINCT fully_qualified_name
        FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
        WHERE fully_qualified_name IS NOT NULL
        """
    )
    run_only_fqns = set()
    for _, row in runs_df.iterrows():
        fqn = str(row.get("fully_qualified_name") or "").strip()
        if not fqn or fqn.lower() in active_fqns:
            continue
        run_only_fqns.add(fqn)

    options = list(active_fqns.values())
    for fqn in sorted(run_only_fqns):
        options.append(_table_option(fqn, inactive=True))
    options.sort(key=lambda item: str(item.get("label") or "").lower())
    return _disambiguate_table_labels(options)


def _status_pill(status: str):
    status_norm = (status or "").upper()
    color = {
        "QUEUED": "secondary",
        "RUNNING": "primary",
        "SUCCEEDED": "success",
        "FAILED": "danger",
    }.get(status_norm, "secondary")
    return dbc.Badge(status_norm.title() if status_norm else "Unknown", color=color, className="ms-2")


def _trigger_pill(trigger_source: str):
    source = (trigger_source or "").upper()
    mapping = {
        "SCHEDULE": ("Scheduled", "secondary"),
        "MANUAL": ("Manual", "primary"),
        "ONBOARDING": ("Onboarding", "info"),
    }
    label, color = mapping.get(source, ("Unknown", "light"))
    return dbc.Badge(label, color=color, className="ms-2")


def _run_type_badge(run_type: str):
    kind = str(run_type or "").upper()
    if kind == "SCHEDULED":
        return dbc.Badge("Scheduled", color="secondary")
    if kind == "RANGE":
        return dbc.Badge("Range", color="info")
    if kind == "MANUAL":
        return dbc.Badge("Manual", color="primary")
    return dbc.Badge(kind or "Unknown", color="light")


def _status_badge(status: str):
    normalized = str(status or "").upper()
    mapping = {
        "PASS": "success",
        "WARNING": "warning",
        "CRITICAL": "danger",
        "ERROR": "danger",
        "FAILED": "danger",
        "SKIPPED": "secondary",
        "RUNNING": "primary",
        "PENDING": "secondary",
        "QUEUED": "secondary",
    }
    label = "Skipped" if normalized == "SKIPPED" else (normalized or "UNKNOWN")
    return dbc.Badge(label, color=mapping.get(normalized, "secondary"))


def _format_started_ist(raw_value: Any) -> str:
    if raw_value is None:
        return "—"
    text = str(raw_value).strip()
    if not text:
        return "—"
    try:
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text.replace(" ", "T"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=ZoneInfo("UTC"))
        return dt.astimezone(IST_ZONE).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return text[:19]


def _recent_runs_table_options() -> List[Dict[str, str]]:
    active = _load_active_table_options()
    options = [{"label": "All tables", "value": "ALL"}]
    known_values = set()
    for opt in active:
        value = str(opt.get("value") or "").strip()
        if not value:
            continue
        options.append(_table_option(value))
        known_values.add(value.lower())

    runs_df = execute_query(
        f"""
        SELECT DISTINCT fully_qualified_name
        FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
        WHERE fully_qualified_name IS NOT NULL
        """
    )
    for _, row in runs_df.iterrows():
        fqn = str(row.get("fully_qualified_name") or "").strip()
        if not fqn:
            continue
        fqn_norm = fqn.lower()
        if fqn_norm in known_values:
            continue
        options.append(_table_option(fqn, inactive=True))
    options = [options[0]] + sorted(options[1:], key=lambda item: str(item.get("label") or "").lower())
    return _disambiguate_table_labels(options)


def _load_recent_runs_page(
    *,
    table_fqn: str,
    run_type: str,
    status: str,
    date_from: str,
    date_to: str,
    page: int,
    page_size: int = 20,
) -> Tuple[pd.DataFrame, int]:
    offset = max(0, int(page)) * page_size
    table_param = "" if str(table_fqn or "ALL").upper() == "ALL" else str(table_fqn or "")
    run_type_param = str(run_type or "ALL").upper()
    status_param = str(status or "ALL").upper()
    date_from_param = str(date_from or "").strip()
    date_to_param = str(date_to or "").strip()

    base_sql = f"""
        WITH latest_registry AS (
            SELECT
                fully_qualified_name,
                table_name,
                ROW_NUMBER() OVER (
                    PARTITION BY LOWER(TRIM(fully_qualified_name))
                    ORDER BY registered_timestamp DESC
                ) AS rn
            FROM {TABLE_REGISTRY}
        ),
        runs AS (
            SELECT
                v.validation_run_id,
                v.fully_qualified_name,
                COALESCE(
                    r.table_name,
                    regexp_extract(v.fully_qualified_name, '([^\\\\.]+)$', 1)
                ) AS table_name,
                v.business_date,
                UPPER(
                    COALESCE(
                        NULLIF(TRIM(v.run_type), ''),
                        CASE
                            WHEN UPPER(COALESCE(v.trigger_source, '')) IN ('SCHEDULE', 'SCHEDULED') THEN 'SCHEDULED'
                            ELSE 'MANUAL'
                        END
                    )
                ) AS run_type,
                UPPER(COALESCE(v.overall_status, '')) AS overall_status,
                v.created_timestamp,
                COALESCE(v.validation_duration_seconds, 0) AS validation_duration_seconds,
                CASE
                    WHEN UPPER(COALESCE(v.overall_status, '')) = 'SKIPPED' THEN COALESCE(NULLIF(TRIM(v.triggered_by), ''), '')
                    ELSE ''
                END AS skipped_reason,
                COALESCE(v.parent_job_id, v.job_id) AS open_job_id,
                COALESCE(v.parent_job_run_id, v.job_run_id) AS open_job_run_id
            FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b v
            LEFT JOIN latest_registry r
              ON LOWER(TRIM(v.fully_qualified_name)) = LOWER(TRIM(r.fully_qualified_name))
             AND r.rn = 1
            WHERE (:table_fqn = '' OR LOWER(TRIM(v.fully_qualified_name)) = LOWER(TRIM(:table_fqn)))
              AND (:run_type = 'ALL' OR UPPER(
                    COALESCE(
                        NULLIF(TRIM(v.run_type), ''),
                        CASE
                            WHEN UPPER(COALESCE(v.trigger_source, '')) IN ('SCHEDULE', 'SCHEDULED') THEN 'SCHEDULED'
                            ELSE 'MANUAL'
                        END
                    )
                 ) = :run_type)
              AND (:status = 'ALL' OR UPPER(COALESCE(v.overall_status, '')) = :status)
              AND (:date_from = '' OR CAST(v.business_date AS STRING) >= :date_from)
              AND (:date_to = '' OR CAST(v.business_date AS STRING) <= :date_to)
        )
    """
    params = {
        "table_fqn": table_param,
        "run_type": run_type_param,
        "status": status_param,
        "date_from": date_from_param,
        "date_to": date_to_param,
        "limit": int(page_size),
        "offset": int(offset),
    }
    total_df = execute_query(
        base_sql + """
        SELECT COUNT(*) AS total_count
        FROM runs
        """,
        params,
    )
    total_count = _safe_int(total_df.iloc[0].get("total_count"), default=0) if not total_df.empty else 0
    page_df = execute_query(
        base_sql + """
        SELECT
            validation_run_id,
            fully_qualified_name,
            table_name,
            business_date,
            run_type,
            overall_status,
            created_timestamp,
            validation_duration_seconds,
            skipped_reason,
            open_job_id,
            open_job_run_id
        FROM runs
        ORDER BY created_timestamp DESC
        LIMIT :limit OFFSET :offset
        """,
        params,
    )
    return page_df, total_count


dash.register_page(
    __name__,
    path="/validation-results",
    name="Validation Results",
)


layout = dbc.Container(
    [
        html.H2("Validation Agent — Raw Ingestion", className="mt-4 mb-2"),
        html.P(
            "View validation history, run on-demand validation for one table and one date or date range, "
            "and track live job progress.",
            className="text-muted mb-4",
        ),
        html.P(
            "Each table runs on its own schedule.",
            id="val-daily-auto-note",
            className="text-muted mt-n3 mb-4",
        ),
        html.Div(id="val-schema-alert"),
        html.Div(id="val-results-alert"),
        dcc.Store(id="a1-alert-store", data=None),
        dcc.Store(id="val-run-tracker-store", storage_type="session"),
        dcc.Store(id="val-recent-runs-page", data=0),
        dcc.Store(id="val-results-run-id-filter", data=""),
        dcc.Interval(id="val-run-poll-interval", interval=5 * 1000, n_intervals=0, disabled=True),
        dcc.Interval(id="val-recent-runs-poll", interval=30 * 1000, n_intervals=0, disabled=True),
        dcc.Interval(id="val-schedule-refresh", interval=5 * 60 * 1000, n_intervals=0),
        dbc.Card(
            [
                dbc.CardHeader(html.H5("Run Validation", className="mb-0 text-white")),
                dbc.CardBody(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        dbc.Label("Table (active only)", className="text-white"),
                                        dcc.Dropdown(
                                            id="val-run-table",
                                            options=[],
                                            placeholder="Select one table...",
                                            clearable=True,
                                            searchable=True,
                                            optionHeight=40,
                                            maxHeight=260,
                                            style={"fontWeight": 500},
                                        ),
                                        html.Small(
                                            id="val-run-table-fqn",
                                            className="text-muted d-block mt-2",
                                        ),
                                    ],
                                    md=6,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("Mode", className="text-white"),
                                        dbc.RadioItems(
                                            id="val-run-mode",
                                            options=[
                                                {"label": "Single date", "value": "single"},
                                                {"label": "Date range", "value": "range"},
                                            ],
                                            value="single",
                                            inline=True,
                                            className="text-white",
                                        ),
                                    ],
                                    md=3,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("\u00a0", className="text-white"),
                                        dbc.Checkbox(
                                            id="val-skip-validated",
                                            value=False,
                                            className="me-2",
                                        ),
                                        dbc.Label("Skip dates already validated", html_for="val-skip-validated", className="text-white"),
                                    ],
                                    md=3,
                                ),
                            ]
                        ),
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        html.Div(
                                            dcc.DatePickerSingle(
                                                id="val-run-date",
                                                display_format="DD MMM YYYY",
                                                max_date_allowed=_yesterday_ist().isoformat(),
                                                date=None,
                                                clearable=True,
                                                className="ds-date",
                                            ),
                                            id="val-single-date-wrap",
                                        ),
                                        html.Div(
                                            dcc.DatePickerRange(
                                                id="val-run-date-range",
                                                display_format="DD MMM YYYY",
                                                max_date_allowed=_yesterday_ist().isoformat(),
                                                start_date=None,
                                                end_date=None,
                                                clearable=True,
                                                className="ds-date",
                                            ),
                                            id="val-range-date-wrap",
                                            style={"display": "none"},
                                        ),
                                        html.Small(
                                            id="val-run-range-summary",
                                            className="text-muted d-block mt-2",
                                        ),
                                    ],
                                    md=9,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("\u00a0", className="text-white"),
                                        dbc.Button(
                                            "▶ Run Validation",
                                            id="val-run-start-btn",
                                            color="primary",
                                            className="d-block w-100",
                                            disabled=True,
                                            n_clicks=0,
                                            style={"fontWeight": 600},
                                        ),
                                    ],
                                    md=3,
                                ),
                            ]
                        ),
                    ]
                ),
            ],
            className="mb-4",
        ),
        dbc.Card(
            [
                dbc.CardHeader(html.H5("Live run tracker", className="mb-0 text-white")),
                dbc.CardBody(id="val-run-tracker-card"),
            ],
            className="mb-4",
        ),
        dbc.Card(
            [
                dbc.CardHeader(html.H5("Recent runs", className="mb-0 text-white")),
                dbc.CardBody(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        dbc.Label("Table", className="text-white"),
                                        dcc.Dropdown(
                                            id="val-recent-table-filter",
                                            options=[{"label": "All tables", "value": "ALL"}],
                                            value="ALL",
                                            clearable=False,
                                            style={"backgroundColor": "#ffffff", "color": "#111827"},
                                        ),
                                    ],
                                    md=4,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("Run type", className="text-white"),
                                        dcc.Dropdown(
                                            id="val-recent-run-type-filter",
                                            options=[
                                                {"label": "All", "value": "ALL"},
                                                {"label": "Scheduled", "value": "SCHEDULED"},
                                                {"label": "Manual", "value": "MANUAL"},
                                                {"label": "Range", "value": "RANGE"},
                                            ],
                                            value="ALL",
                                            clearable=False,
                                            style={"backgroundColor": "#ffffff", "color": "#111827"},
                                        ),
                                    ],
                                    md=3,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("Status", className="text-white"),
                                        dcc.Dropdown(
                                            id="val-recent-status-filter",
                                            options=[
                                                {"label": "All", "value": "ALL"},
                                                {"label": "Running", "value": "RUNNING"},
                                                {"label": "Pending", "value": "PENDING"},
                                                {"label": "Queued", "value": "QUEUED"},
                                                {"label": "Pass", "value": "PASS"},
                                                {"label": "Warning", "value": "WARNING"},
                                                {"label": "Critical", "value": "CRITICAL"},
                                                {"label": "Error", "value": "ERROR"},
                                            ],
                                            value="ALL",
                                            clearable=False,
                                            style={"backgroundColor": "#ffffff", "color": "#111827"},
                                        ),
                                    ],
                                    md=3,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("\u00a0", className="text-white"),
                                        dbc.Button(
                                            "Refresh",
                                            id="val-recent-refresh-btn",
                                            color="secondary",
                                            className="d-block w-100",
                                            n_clicks=0,
                                        ),
                                    ],
                                    md=2,
                                ),
                            ],
                            className="g-2 mb-3",
                        ),
                        html.Div(id="val-recent-runs-content"),
                        dbc.Row(
                            [
                                dbc.Col(
                                    dbc.Button("Previous", id="val-recent-prev-btn", color="secondary", outline=True, size="sm"),
                                    width="auto",
                                ),
                                dbc.Col(
                                    html.Small(id="val-recent-page-label", className="text-muted"),
                                    className="d-flex align-items-center justify-content-center",
                                ),
                                dbc.Col(
                                    dbc.Button("Next", id="val-recent-next-btn", color="secondary", outline=True, size="sm"),
                                    width="auto",
                                ),
                            ],
                            className="align-items-center",
                        ),
                    ]
                ),
            ],
            className="mb-4",
        ),
        dbc.Button(
            "Cancel",
            id="val-cancel-range-run-btn",
            color="danger",
            outline=True,
            size="sm",
            n_clicks=0,
            className="mb-4",
            style={"display": "none"},
        ),
        dbc.Modal(
            [
                dbc.ModalHeader(dbc.ModalTitle("Cancel range validation")),
                dbc.ModalBody("Cancel the remaining dates? Dates already finished keep their results."),
                dbc.ModalFooter(
                    [
                        dbc.Button("Close", id="val-cancel-range-close-btn", color="secondary", className="me-2"),
                        dbc.Button("Cancel remaining dates", id="val-cancel-range-confirm-btn", color="danger"),
                    ]
                ),
            ],
            id="val-cancel-range-modal",
            is_open=False,
            size="sm",
            centered=True,
        ),
        dbc.Card(
            [
                dbc.CardHeader(html.H5("Last scheduled runs", className="mb-0 text-white")),
                dbc.CardBody(id="val-last-daily-run"),
            ],
            className="mb-4",
        ),
        dbc.Card(
            [
                dbc.CardBody(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        dbc.Label("Status", className="text-white"),
                                        dcc.Dropdown(
                                            id="val-status-filter",
                                            options=[
                                                {"label": "All", "value": "ALL"},
                                                {"label": "🔴 Critical", "value": "CRITICAL"},
                                                {"label": "🟡 Warning", "value": "WARNING"},
                                                {"label": "🟢 Pass", "value": "PASS"},
                                            ],
                                            value="ALL",
                                            clearable=False,
                                            style={"backgroundColor": "#ffffff", "color": "#111827"},
                                        ),
                                    ],
                                    md=3,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("Table", className="text-white"),
                                        dcc.Dropdown(
                                            id="val-table-filter",
                                            placeholder="All tables...",
                                            clearable=True,
                                            style={"backgroundColor": "#ffffff", "color": "#111827"},
                                        ),
                                    ],
                                    md=4,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("Date", className="text-white"),
                                        # Block wrapper: the picker is inline, so without it the label and the
                                        # picker share a line instead of the picker sitting below the label.
                                        html.Div(
                                            dcc.DatePickerSingle(
                                                id="val-date-filter",
                                                display_format="DD MMM YYYY",
                                                clearable=True,
                                                placeholder="Any date",
                                                className="ds-date",
                                            )
                                        ),
                                    ],
                                    md=3,
                                ),
                                dbc.Col(
                                    [
                                        dbc.Label("\u00a0", className="text-white"),
                                        dbc.Button(
                                            "Refresh",
                                            id="refresh-val-runs-btn",
                                            color="secondary",
                                            className="d-block w-100",
                                        ),
                                    ],
                                    md=2,
                                ),
                            ]
                        ),
                        dbc.Row(
                            [
                                dbc.Col(
                                    dbc.Switch(
                                        id="val-show-earlier-runs",
                                        label="Show earlier runs",
                                        value=False,
                                        className="text-white mt-2",
                                    ),
                                    md=4,
                                ),
                            ]
                        ),
                        html.Div(
                            [
                                html.Small(id="val-run-filter-note", className="text-info"),
                                dbc.Button(
                                    "Clear",
                                    id="val-run-filter-clear-btn",
                                    color="link",
                                    size="sm",
                                    className="p-0 ms-2",
                                    style={"display": "none"},
                                ),
                            ],
                            className="mt-2 d-flex align-items-center",
                        ),
                    ]
                )
            ],
            className="mb-4",
        ),
        dbc.Card(
            [
                dbc.CardHeader(html.H5("Validation Run History", className="mb-0 text-white")),
                dbc.CardBody(
                    [
                        html.Div(
                            dag.AgGrid(
                                **ag_grid_props(
                                    grid_id="val-runs-table",
                                    row_data=[],
                                    col_defs=[
                                        {"field": "business_date", "headerName": "Date", "minWidth": 120},
                                        {"field": "table_name", "headerName": "Table", "flex": 2, "minWidth": 220},
                                        {"field": "run_type", "headerName": "Run Type", "minWidth": 120},
                                        {
                                            "field": "overall_status",
                                            "headerName": "Status",
                                            "minWidth": 150,
                                            "cellStyle": {"function": RUN_STATUS_CELL_STYLE_JS},
                                        },
                                        {"field": "total_checks_run", "headerName": "Checks", "width": 90},
                                        {"field": "total_checks_passed", "headerName": "Passed", "width": 90},
                                        {"field": "total_checks_warned", "headerName": "Warned", "width": 90},
                                        {"field": "total_checks_critical", "headerName": "Critical", "width": 95},
                                        {"field": "total_checks_info", "headerName": "Info", "width": 80},
                                        {"field": "total_checks_errored", "headerName": "Error", "width": 85},
                                        {"field": "status_reason", "headerName": "Reason", "flex": 1.4, "minWidth": 220},
                                        {"field": "ai_enrichment_status", "headerName": "AI", "minWidth": 150},
                                        {"field": "alert_fired", "headerName": "Alert", "width": 90},
                                    ],
                                    page_size=12,
                                    selection="single",
                                    status_col="overall_status",
                                )
                            ),
                            style={"padding": "0 16px 16px"},
                        ),
                        html.Div(
                            id="val-runs-empty-note",
                            className="text-muted px-3 pb-2",
                        ),
                        html.Div(
                            dbc.Button(
                                "👁 Preview Teams Alert",
                                id="a1-preview-btn",
                                color="info",
                                outline=True,
                                size="sm",
                                n_clicks=0,
                                style={"display": "none"},
                            ),
                            className="mt-2",
                        ),
                    ]
                ),
            ],
            className="mb-4",
        ),
        dcc.Loading(
            id="val-results-loading",
            type="circle",
            color="#047857",
            children=[
                dbc.Card(
                    [
                        dbc.CardHeader(html.H5("Check Results Detail", className="mb-0", id="check-detail-header")),
                        dbc.CardBody(
                            [
                                html.Div(
                                    "Select a run above to see check details.",
                                    id="check-detail-container",
                                    className="text-muted",
                                )
                            ]
                        ),
                    ],
                    className="mb-4",
                ),
                dbc.Card(
                    [
                        dbc.CardHeader(html.H5("🤖 AI Analysis", className="mb-0")),
                        dbc.CardBody(
                            [
                                html.Div(
                                    "AI analysis appears here when a run with AI enrichment is selected.",
                                    id="ai-analysis-panel",
                                    className="text-muted",
                                )
                            ]
                        ),
                    ],
                    className="mb-4",
                ),
            ],
        ),
        build_alert_modal(modal_id="a1-alert-modal"),
    ],
    fluid=True,
)


def _default_tracker_content() -> html.Div:
    return html.Div(
        [
            html.P("No active validation run. Start one using the controls above.", className="text-muted mb-0")
        ]
    )


def _state_chip(life_cycle_state: str, result_state: str, stage: str = ""):
    mapped = map_task_state(life_cycle_state, result_state)
    if mapped == "running":
        text = f"Running{f' ({stage})' if stage else ''}"
        return dbc.Badge(text, color="primary")
    if mapped == "done":
        return dbc.Badge("Succeeded", color="success")
    if mapped == "failed":
        return dbc.Badge("Failed", color="danger")
    if mapped == "skipped":
        return dbc.Badge("Skipped", color="secondary")
    return dbc.Badge("Queued", color="secondary")


def _range_child_stage(task_payload: Dict[str, Any]) -> str:
    tasks = task_payload.get("tasks") or []
    for task in tasks:
        task_key = str(task.get("task_key") or "")
        state = task.get("state") or {}
        life_cycle = str(state.get("life_cycle_state") or "").upper()
        if life_cycle in {"RUNNING", "TERMINATING", "PENDING", "QUEUED"}:
            return STAGE_KEY_TO_LABEL.get(task_key, task_key.replace("_", " ").title())
    return ""


def _fetch_child_run_payload(host: str, token: str, run_id: int) -> Dict[str, Any]:
    resp = requests.get(
        f"{host}/api/2.1/jobs/runs/get",
        headers=_headers(token),
        params={"run_id": int(run_id), "include_history": "false"},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json() or {}


def _load_pipeline_run_id(validation_run_id: str) -> Optional[str]:
    if not validation_run_id:
        return None


def _load_ai_status(validation_run_id: str) -> str:
    if not validation_run_id:
        return ""
    try:
        df = execute_query(
            f"""
            SELECT ai_enrichment_status
            FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
            WHERE validation_run_id = :validation_run_id
            LIMIT 1
            """,
            {"validation_run_id": validation_run_id},
        )
        if df.empty:
            return ""
        return str(df.iloc[0].get("ai_enrichment_status") or "").upper()
    except Exception as exc:
        logger.exception("Failed to load ai_enrichment_status for validation_run_id=%s", validation_run_id)
        logger.debug("ai_enrichment_status lookup error: %s", exc)
        return ""
    try:
        df = execute_query(
            f"""
            SELECT pipeline_run_id
            FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
            WHERE validation_run_id = :validation_run_id
            LIMIT 1
            """,
            {"validation_run_id": validation_run_id},
        )
        if df.empty:
            return None
        pipeline_run_id = str(df.iloc[0].get("pipeline_run_id") or "").strip()
        return pipeline_run_id or None
    except Exception as exc:
        logger.exception("Failed to load pipeline_run_id for validation_run_id=%s", validation_run_id)
        logger.debug("pipeline_run_id lookup error: %s", exc)
        return None


def _load_ai_failure_message(validation_run_id: str) -> str:
    pipeline_run_id = _load_pipeline_run_id(validation_run_id)
    if not pipeline_run_id:
        return "Unknown error."
    host = _normalize_host(os.environ.get("DATABRICKS_HOST", ""))
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if not host or not token:
        return "Unknown error."
    try:
        parent_payload = _fetch_child_run_payload(host, token, int(pipeline_run_id))
        for task in parent_payload.get("tasks") or []:
            if str(task.get("task_key") or "") != "ai_summary":
                continue
            task_run_id = _safe_int(task.get("run_id"), default=0)
            if task_run_id <= 0:
                continue
            out_resp = requests.get(
                f"{host}/api/2.1/jobs/runs/get-output",
                headers=_headers(token),
                params={"run_id": task_run_id},
                timeout=30,
            )
            out_resp.raise_for_status()
            out_payload = out_resp.json() or {}
            notebook_result = str(((out_payload.get("notebook_output") or {}).get("result")) or "").strip()
            if not notebook_result:
                continue
            try:
                parsed = json.loads(notebook_result)
            except Exception:
                parsed = {}
            first_error = str(parsed.get("first_error") or "").strip()
            if first_error:
                return first_error[:300]
    except Exception as exc:
        logger.exception("Failed to load AI failure message for validation_run_id=%s", validation_run_id)
        logger.debug("ai failure message error: %s", exc)
    return "Unknown error."


def _extract_range_iterations(
    host: str,
    token: str,
    parent_payload: Dict[str, Any],
    expected_dates: List[str],
    validation_job_id: Optional[int],
    fqn: str,
) -> Tuple[List[Dict[str, Any]], str]:
    def _is_template_value(value: Any) -> bool:
        raw = str(value or "").strip()
        return raw.startswith("{{") and raw.endswith("}}")

    def _list_validation_runs_since(
        _job_id: int,
        _parent_start_ms: Optional[int],
    ) -> List[Dict[str, Any]]:
        runs_out: List[Dict[str, Any]] = []
        offset = 0
        page_token = None
        limit = 25
        while True:
            params: Dict[str, Any] = {"job_id": int(_job_id), "limit": limit}
            if page_token:
                params["page_token"] = page_token
            else:
                params["offset"] = offset
            resp = requests.get(
                f"{host}/api/2.1/jobs/runs/list",
                headers=_headers(token),
                params=params,
                timeout=30,
            )
            resp.raise_for_status()
            payload = resp.json() or {}
            runs = payload.get("runs") or []
            stop_early = False
            for run in runs:
                started_ms = _safe_int(run.get("start_time"), default=0)
                if _parent_start_ms and started_ms and started_ms < int(_parent_start_ms):
                    stop_early = True
                    continue
                runs_out.append(run)
            if stop_early:
                break
            next_page_token = payload.get("next_page_token")
            if next_page_token:
                page_token = str(next_page_token)
                continue
            if not payload.get("has_more"):
                break
            offset += len(runs) if runs else limit
        return runs_out

    notes: List[str] = []
    parent_start_ms = _safe_int(parent_payload.get("start_time"), default=0) or None
    by_date: Dict[str, Dict[str, Any]] = {d: {"date": d, "run_id": None, "life_cycle": "QUEUED", "result_state": ""} for d in expected_dates}
    tasks = parent_payload.get("tasks") or []
    for task in tasks:
        if not isinstance(task.get("for_each_task"), dict):
            continue
        task_run_id = task.get("run_id")
        if not task_run_id:
            continue
        iterations = []
        try:
            task_payload = _fetch_child_run_payload(host, token, int(task_run_id))
            iterations = task_payload.get("iterations") or []
        except Exception as exc:
            logger.exception("Failed to fetch for-each task run payload for run_id=%s", task_run_id)
            notes.append(_short_error(exc, limit=160))
            continue
        for item in iterations:
            run_id = item.get("run_id")
            params = _extract_run_params(item)
            biz_date = str(params.get("business_date") or "").strip()
            if _is_template_value(biz_date):
                biz_date = ""
            if not biz_date:
                inp = item.get("input")
                if inp is not None and not _is_template_value(inp):
                    biz_date = str(inp).strip()
            if biz_date and biz_date in by_date:
                state = item.get("state") or {}
                by_date[biz_date].update(
                    {
                        "run_id": run_id,
                        "life_cycle": str(state.get("life_cycle_state") or by_date[biz_date]["life_cycle"]),
                        "result_state": str(state.get("result_state") or by_date[biz_date]["result_state"]),
                    }
                )

    # Fallback: derive child runs from agent1-validation active/recent runs
    if validation_job_id is not None:
        try:
            latest_by_date: Dict[str, Dict[str, Any]] = {}
            runs = _list_validation_runs_since(int(validation_job_id), parent_start_ms)
            for run in runs:
                params = _extract_run_params(run)
                run_fqn = str(params.get("fqn") or "").strip().lower()
                run_date = str(params.get("business_date") or "").strip()
                run_started_ms = _safe_int(run.get("start_time"), default=0)
                if run_fqn != fqn.strip().lower() or run_date not in by_date:
                    continue
                if parent_start_ms and run_started_ms and run_started_ms < int(parent_start_ms):
                    continue
                prev = latest_by_date.get(run_date)
                prev_started_ms = _safe_int((prev or {}).get("start_time"), default=0)
                if prev and run_started_ms <= prev_started_ms:
                    continue
                latest_by_date[run_date] = run

            for run_date, run in latest_by_date.items():
                state = run.get("state") or {}
                by_date[run_date].update(
                    {
                        "run_id": run.get("run_id"),
                        "life_cycle": str(state.get("life_cycle_state") or by_date[run_date]["life_cycle"]),
                        "result_state": str(state.get("result_state") or by_date[run_date]["result_state"]),
                    }
                )
        except Exception as exc:
            logger.exception("Failed to resolve range child runs from jobs/runs/list for validation job_id=%s", validation_job_id)
            notes.append(_short_error(exc, limit=160))

    out: List[Dict[str, Any]] = []
    for dt in expected_dates:
        row = by_date[dt]
        stage = ""
        if row.get("run_id"):
            try:
                child_payload = _fetch_child_run_payload(host, token, int(row["run_id"]))
                row_state = child_payload.get("state") or {}
                row["life_cycle"] = str(row_state.get("life_cycle_state") or row["life_cycle"])
                row["result_state"] = str(row_state.get("result_state") or row["result_state"])
                stage = _range_child_stage(child_payload)
            except Exception as exc:
                logger.exception("Failed to load child run payload for range date=%s run_id=%s", dt, row.get("run_id"))
                notes.append(_short_error(exc, limit=160))
                stage = ""
        row["stage"] = stage
        out.append(row)
    unique_notes = []
    for note in notes:
        if note and note not in unique_notes:
            unique_notes.append(note)
    return out, "; ".join(unique_notes)


def _load_parent_run_child_rows(parent_job_run_id: int, fqn: str) -> List[Dict[str, Any]]:
    df = execute_query(
        f"""
        WITH ranked AS (
            SELECT
                validation_run_id,
                fully_qualified_name,
                business_date,
                overall_status,
                ai_enrichment_status,
                job_id,
                job_run_id,
                parent_job_id,
                parent_job_run_id,
                created_timestamp,
                ROW_NUMBER() OVER (
                    PARTITION BY business_date
                    ORDER BY created_timestamp DESC
                ) AS rn
            FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
              AND parent_job_run_id = :parent_job_run_id
        )
        SELECT
          validation_run_id,
          fully_qualified_name,
          business_date,
          overall_status,
          ai_enrichment_status,
          job_id,
          job_run_id,
          parent_job_id,
          parent_job_run_id,
          created_timestamp
        FROM ranked
        WHERE rn = 1
        ORDER BY business_date
        """,
        {"fqn": fqn, "parent_job_run_id": int(parent_job_run_id)},
    )
    return [row.to_dict() for _, row in df.iterrows()]


@callback(
    Output("val-schema-alert", "children"),
    Input("refresh-val-runs-btn", "n_clicks"),
    prevent_initial_call=False,
)
def render_schema_alert(_n_clicks):
    message = _schema_blocking_message(["uc1_validation_run_b", "uc1_validation_results_b"])
    if not message:
        return ""
    return dbc.Alert(message, color="warning", className="mb-3")


@callback(
    Output("val-run-table", "options"),
    Input("refresh-val-runs-btn", "n_clicks"),
    prevent_initial_call=False,
)
def load_run_table_options(_n_clicks):
    if _schema_blocking_message(["uc1_table_registry_b", "uc1_validation_run_b"]):
        return []
    try:
        return _load_active_table_options()
    except Exception as exc:
        logger.error("Failed to load active table options: %s", exc)
        return []


@callback(
    Output("val-run-start-btn", "disabled"),
    Output("val-run-start-btn", "children"),
    Output("val-run-range-summary", "children"),
    Output("val-single-date-wrap", "style"),
    Output("val-range-date-wrap", "style"),
    Input("val-run-table", "value"),
    Input("val-run-mode", "value"),
    Input("val-run-date", "date"),
    Input("val-run-date-range", "start_date"),
    Input("val-run-date-range", "end_date"),
    Input("val-skip-validated", "value"),
    Input("refresh-val-runs-btn", "n_clicks"),
)
def toggle_run_button(
    selected_table,
    mode,
    selected_date,
    range_start,
    range_end,
    skip_validated,
    _refresh_clicks,
):
    single_style = {"display": "block"}
    range_style = {"display": "none"}
    mode = str(mode or "single").lower()
    if mode == "range":
        single_style = {"display": "none"}
        range_style = {"display": "block"}

    if not selected_table:
        return True, "▶ Run Validation", "Select an active table.", single_style, range_style
    if not _is_active_table(str(selected_table)):
        return True, "▶ Run Validation", "Selected table is not active.", single_style, range_style

    if mode == "single":
        if not selected_date:
            return True, "▶ Run Validation", "Pick a business date.", single_style, range_style
        try:
            validated_dt = validate_run_business_date(str(selected_date), today=_yesterday_ist() + timedelta(days=1))
        except Exception as exc:
            return True, "▶ Run Validation", _short_error(exc), single_style, range_style
        return False, "▶ Run Validation", f"1 date · about 3 minutes ({validated_dt.isoformat()})", single_style, range_style

    dates, err = _build_date_range(str(range_start or ""), str(range_end or ""))
    if err:
        return True, "▶ Run Validation", err, single_style, range_style
    chosen = [d.isoformat() for d in dates]
    if bool(skip_validated):
        existing = _existing_success_dates_for_table(str(selected_table))
        chosen = [d for d in chosen if d not in existing]
        if not chosen:
            return True, "▶ Run Validation for 0 dates", "All dates already validated.", single_style, range_style
    count = len(chosen)
    return False, f"▶ Run Validation for {count} dates", f"{count} dates · about {count * 3} minutes", single_style, range_style


@callback(
    Output("val-run-date", "max_date_allowed"),
    Output("val-run-date-range", "max_date_allowed"),
    Input("refresh-val-runs-btn", "n_clicks"),
    prevent_initial_call=False,
)
def refresh_run_date_limits(_n_clicks):
    # The page layout is built once at app start; recompute the latest
    # selectable date on every page load so it does not go stale overnight.
    latest = _yesterday_ist().isoformat()
    return latest, latest


@callback(
    Output("val-run-table-fqn", "children"),
    Input("val-run-table", "value"),
)
def show_selected_table_fqn(selected_table):
    if not selected_table:
        return "Tip: pick a table and date, then click Run Validation."
    return f"Selected source table: {selected_table}"


def _start_validation_run(
    fqn: str,
    mode: str,
    business_date_value: str,
    range_start: str,
    range_end: str,
    skip_validated: bool,
) -> Dict[str, Any]:
    fqn = (fqn or "").strip()
    if not fqn:
        return {"alert": {"kind": "danger", "message": "Select a table before running validation."}}
    if not _is_active_table(fqn):
        return {"alert": {"kind": "danger", "message": "Selected table is not active."}}

    mode = str(mode or "single").lower()
    business_date_iso = ""
    range_dates: List[str] = []
    skipped_count = 0
    if mode == "single":
        try:
            business_date_dt = validate_run_business_date(business_date_value, today=_yesterday_ist() + timedelta(days=1))
        except Exception as exc:
            return {"alert": {"kind": "danger", "message": _short_error(exc)}}
        business_date_iso = business_date_dt.isoformat()
    else:
        dates, err = _build_date_range(str(range_start or ""), str(range_end or ""))
        if err:
            return {"alert": {"kind": "danger", "message": err}}
        range_dates = [d.isoformat() for d in dates]
        if bool(skip_validated):
            existing = _existing_success_dates_for_table(fqn)
            kept = [d for d in range_dates if d not in existing]
            skipped_count = len(range_dates) - len(kept)
            range_dates = kept
            if not range_dates:
                return {"alert": {"kind": "info", "message": "All dates already validated."}}
        business_date_iso = range_dates[0]

    host = _normalize_host(os.environ.get("DATABRICKS_HOST", ""))
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if not host or not token:
        return {
            "alert": {
                "kind": "danger",
                "message": "DATABRICKS_HOST or DATABRICKS_TOKEN is missing.",
            }
        }

    table_df = execute_query(
        f"""
        SELECT *
        FROM {TABLE_REGISTRY}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
        ORDER BY registered_timestamp DESC
        LIMIT 1
        """,
        {"fqn": fqn},
    )
    if table_df.empty:
        return {"alert": {"kind": "danger", "message": "Table is not registered in the table registry."}}
    # One validation job covers every table: a single date or a range is just a parameter.
    try:
        validation_job_id, validation_source, _, _ = _resolve_validation_jobs(host, token)
    except Exception as exc:
        return {"alert": {"kind": "danger", "message": f"Could not find the validation job: {_short_error(exc)}"}}
    if validation_job_id is None:
        return {"alert": {"kind": "danger", "message": f"Could not find the validation job. {validation_source}"}}

    try:
        duplicate_manual = _has_manual_run_for_table(
            host=host,
            token=token,
            job_ids=[int(validation_job_id)],
            fqn=fqn,
        )
    except Exception as exc:
        return {
            "alert": {
                "kind": "danger",
                "message": f"Could not inspect active runs: {_short_error(exc)}",
            }
        }

    if duplicate_manual:
        return {
            "alert": {
                "kind": "warning",
                "message": "A manual validation for this table is already running.",
            },
        }

    if mode == "range":
        try:
            busy = _has_active_app_run_for_table(host=host, token=token, job_ids=[int(validation_job_id)], fqn=fqn)
        except Exception as exc:
            return {"alert": {"kind": "danger", "message": f"Could not inspect active runs: {_short_error(exc)}"}}
        if busy:
            return {"alert": {"kind": "warning", "message": "A validation started from the app for this table is still running."}}

    # The job validates one business date per run, so a range is one run per date. The job queues
    # runs beyond its concurrency limit instead of dropping them.
    dates_to_run = range_dates if mode == "range" else [business_date_iso]
    selected_job_id = int(validation_job_id)
    source = validation_source or f"validation_job_id={validation_job_id}"
    run_ids: List[int] = []
    start_error = ""
    for run_date in dates_to_run:
        payload = {
            "job_id": selected_job_id,
            "job_parameters": {
                "catalog": CATALOG,
                "schema": SCHEMA,
                "fqn": fqn,
                "business_date": run_date,
                "run_type": "RANGE" if mode == "range" else "MANUAL",
                "trigger_source": "APP",
            },
        }
        try:
            resp = requests.post(
                f"{host}/api/2.1/jobs/run-now",
                headers=_headers(token),
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            run_ids.append(int((resp.json() or {}).get("run_id")))
        except Exception as exc:
            start_error = f"{run_date}: {_short_error(exc)}"
            break
    if not run_ids:
        return {"alert": {"kind": "danger", "message": f"Could not start validation run: {start_error}"}}
    started_dates = dates_to_run[: len(run_ids)]

    if mode == "range":
        message = f"Validation started for {len(run_ids)} of {len(dates_to_run)} dates for {fqn}."
        if skipped_count:
            message += f" {skipped_count} already validated date(s) skipped."
        if start_error:
            message += f" Could not start {start_error}."
    else:
        message = f"Validation started (run {run_ids[0]}) for {fqn} on {business_date_iso}."
    return {
        "job_id": selected_job_id,
        "run_id": run_ids[0],
        "run_ids": run_ids,
        "fqn": fqn,
        "business_date": business_date_iso,
        "mode": mode,
        "dates": started_dates if mode == "range" else [],
        "range_start": range_start if mode == "range" else business_date_iso,
        "range_end": range_end if mode == "range" else business_date_iso,
        "host": host,
        "started_at_ms": int(datetime.now().timestamp() * 1000),
        "source": source,
        "alert": {"kind": "warning" if start_error else "info", "message": message},
    }


@callback(
    Output("val-run-tracker-store", "data"),
    Input("val-run-start-btn", "n_clicks"),
    State("val-run-table", "value"),
    State("val-run-mode", "value"),
    State("val-run-date", "date"),
    State("val-run-date-range", "start_date"),
    State("val-run-date-range", "end_date"),
    State("val-skip-validated", "value"),
    prevent_initial_call=True,
)
def start_validation(_start_clicks, selected_table, mode, selected_date, range_start, range_end, skip_validated):
    return _start_validation_run(
        fqn=str(selected_table or ""),
        mode=str(mode or "single"),
        business_date_value=str(selected_date or ""),
        range_start=str(range_start or ""),
        range_end=str(range_end or ""),
        skip_validated=bool(skip_validated),
    )


@callback(
    Output("val-run-tracker-store", "data", allow_duplicate=True),
    Input("retry-validation-run-btn", "n_clicks"),
    State("val-run-tracker-store", "data"),
    prevent_initial_call=True,
)
def retry_validation(_retry_clicks, store_data):
    if not store_data:
        return {"alert": {"kind": "danger", "message": "No previous run context available for retry."}}
    return _start_validation_run(
        fqn=str(store_data.get("fqn") or ""),
        mode=str(store_data.get("mode") or "single"),
        business_date_value=str(store_data.get("business_date") or ""),
        range_start=str(store_data.get("range_start") or ""),
        range_end=str(store_data.get("range_end") or ""),
        skip_validated=False,
    )


@callback(
    Output("val-run-tracker-store", "data", allow_duplicate=True),
    Input("retry-ai-summary-btn", "n_clicks"),
    State("a1-alert-store", "data"),
    prevent_initial_call=True,
)
def retry_ai_summary(_retry_clicks, run_store):
    if not _retry_clicks:
        raise dash.exceptions.PreventUpdate
    validation_run_id = str((run_store or {}).get("validation_run_id") or "").strip()
    if not validation_run_id:
        return {"alert": {"kind": "danger", "message": "No run selected for AI retry."}}
    host = _normalize_host(os.environ.get("DATABRICKS_HOST", ""))
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if not host or not token:
        return {"alert": {"kind": "danger", "message": "DATABRICKS_HOST or DATABRICKS_TOKEN is missing."}}
    try:
        validation_job_id, validation_source, _, _ = _resolve_validation_jobs(host, token)
    except Exception as exc:
        return {"alert": {"kind": "danger", "message": f"Could not resolve validation jobs: {_short_error(exc)}"}}
    if validation_job_id is None:
        return {"alert": {"kind": "danger", "message": validation_source}}
    payload = {
        "job_id": int(validation_job_id),
        "job_parameters": {
            "catalog": CATALOG,
            "schema": SCHEMA,
            "validation_run_id": validation_run_id,
            "trigger_source": "MANUAL_AI_RETRY",
            "run_type": "MANUAL",
        },
    }
    try:
        resp = requests.post(
            f"{host}/api/2.1/jobs/run-now",
            headers=_headers(token),
            json=payload,
            timeout=30,
        )
        resp.raise_for_status()
        run_id = _safe_int((resp.json() or {}).get("run_id"), default=0)
    except Exception as exc:
        return {"alert": {"kind": "danger", "message": f"Could not start AI retry: {_short_error(exc)}"}}

    return {
        "job_id": int(validation_job_id),
        "run_id": run_id,
        "fqn": str((run_store or {}).get("fully_qualified_name") or ""),
        "business_date": str((run_store or {}).get("business_date") or ""),
        "mode": "single",
        "host": host,
        "started_at_ms": int(datetime.now().timestamp() * 1000),
        "source": validation_source,
        "alert": {
            "kind": "info",
            "message": f"AI summary retry started (run {run_id}) for validation run {validation_run_id}.",
        },
    }


@callback(
    Output("val-cancel-range-modal", "is_open"),
    Input("val-cancel-range-run-btn", "n_clicks"),
    State("val-run-tracker-store", "data"),
    prevent_initial_call=True,
)
def cancel_range_run(_n_clicks, store_data):
    if not _n_clicks or ctx.triggered_id != "val-cancel-range-run-btn":
        raise dash.exceptions.PreventUpdate
    if not store_data or str(store_data.get("mode") or "").lower() != "range":
        raise dash.exceptions.PreventUpdate
    return True


@callback(
    Output("val-run-tracker-store", "data", allow_duplicate=True),
    Output("val-cancel-range-modal", "is_open", allow_duplicate=True),
    Input("val-cancel-range-confirm-btn", "n_clicks"),
    Input("val-cancel-range-close-btn", "n_clicks"),
    State("val-run-tracker-store", "data"),
    prevent_initial_call=True,
)
def confirm_cancel_range_run(_confirm_clicks, _close_clicks, store_data):
    if ctx.triggered_id == "val-cancel-range-close-btn":
        return dash.no_update, False
    if not store_data or str(store_data.get("mode") or "").lower() != "range":
        raise dash.exceptions.PreventUpdate
    run_ids = [int(r) for r in (store_data.get("run_ids") or [store_data.get("run_id")]) if r]
    host = _normalize_host(str(store_data.get("host") or os.environ.get("DATABRICKS_HOST", "")))
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if not run_ids or not host or not token:
        updated = dict(store_data)
        updated["alert"] = {"kind": "danger", "message": "Could not cancel range run (missing run context)."}
        return updated, False
    cancelled, errors = 0, []
    for run_id in run_ids:
        try:
            resp = requests.post(
                f"{host}/api/2.1/jobs/runs/cancel",
                headers=_headers(token),
                json={"run_id": int(run_id)},
                timeout=30,
            )
            resp.raise_for_status()
            cancelled += 1
        except Exception as exc:
            errors.append(_short_error(exc, limit=120))
    updated = dict(store_data)
    if cancelled:
        message = f"Cancellation requested for {cancelled} of {len(run_ids)} runs."
        updated["alert"] = {"kind": "info" if not errors else "warning", "message": message}
    else:
        updated["alert"] = {"kind": "danger", "message": f"Could not cancel range run: {errors[0] if errors else 'unknown error'}"}
    return updated, False


@callback(
    Output("val-run-tracker-card", "children"),
    Output("val-run-poll-interval", "disabled"),
    Output("val-results-alert", "children"),
    Output("val-cancel-range-run-btn", "style"),
    Input("val-run-tracker-store", "data"),
    Input("val-run-poll-interval", "n_intervals"),
    prevent_initial_call=False,
)
def render_run_tracker(store_data, _n_intervals):
    if not store_data:
        return _default_tracker_content(), True, None, {"display": "none"}

    alert_components: List[Any] = []
    if store_data.get("alert"):
        kind = str(store_data["alert"].get("kind") or "info")
        color = {"danger": "danger", "warning": "warning", "success": "success", "info": "info"}.get(kind, "info")
        alert_components.append(
            dbc.Alert(str(store_data["alert"].get("message") or ""), color=color, dismissable=True, className="mb-3")
        )
    if not store_data.get("run_id"):
        return _default_tracker_content(), True, (alert_components or None), {"display": "none"}

    host = _normalize_host(str(store_data.get("host") or os.environ.get("DATABRICKS_HOST", "")))
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if not host or not token:
        alert_components.append(dbc.Alert("DATABRICKS_HOST or DATABRICKS_TOKEN is missing.", color="danger", className="mb-0"))
        return _default_tracker_content(), True, alert_components, {"display": "none"}

    run_id = int(store_data["run_id"])
    job_id = int(store_data.get("job_id") or 0)

    try:
        run_resp = requests.get(
            f"{host}/api/2.1/jobs/runs/get",
            headers=_headers(token),
            params={"run_id": run_id, "include_history": "false"},
            timeout=30,
        )
        run_resp.raise_for_status()
        run_payload = run_resp.json() or {}
    except Exception as exc:
        alert_components.append(
            dbc.Alert(f"Could not fetch run status: {_short_error(exc)}", color="danger", className="mb-0")
        )
        return _default_tracker_content(), True, alert_components, {"display": "none"}

    run_state = run_payload.get("state") or {}
    life_cycle_state = (run_state.get("life_cycle_state") or "").upper()
    result_state = (run_state.get("result_state") or "").upper()
    state_message = str(run_state.get("state_message") or "")
    overall_status = "RUNNING"
    if life_cycle_state in {"PENDING", "QUEUED"}:
        overall_status = "QUEUED"
    elif life_cycle_state == "TERMINATED":
        overall_status = "SUCCEEDED" if result_state == "SUCCESS" else "FAILED"
    elif life_cycle_state in {"INTERNAL_ERROR", "SKIPPED"}:
        overall_status = "FAILED"

    start_ms = run_payload.get("start_time") or store_data.get("started_at_ms")
    end_ms = run_payload.get("end_time")
    elapsed = _fmt_duration(_duration_seconds(start_ms, end_ms))
    terminal = life_cycle_state in {"TERMINATED", "INTERNAL_ERROR", "SKIPPED"}

    task_keys = {str((task or {}).get("task_key") or "") for task in (run_payload.get("tasks") or [])}
    if "plan_dates" in task_keys or "validate_dates" in task_keys:
        plan_task = None
        for task in (run_payload.get("tasks") or []):
            if str(task.get("task_key") or "") == "plan_dates":
                plan_task = task
                break
        if plan_task:
            p_state = plan_task.get("state") or {}
            p_life = str(p_state.get("life_cycle_state") or "").upper()
            p_result = str(p_state.get("result_state") or "").upper()
            if p_life in {"TERMINATED", "INTERNAL_ERROR"} and p_result in {"FAILED", "TIMEDOUT", "CANCELED"}:
                task_error = str(p_state.get("state_message") or "").strip()
                task_run_id = _safe_int(plan_task.get("run_id"), default=0)
                if task_run_id > 0:
                    try:
                        out_resp = requests.get(
                            f"{host}/api/2.1/jobs/runs/get-output",
                            headers=_headers(token),
                            params={"run_id": task_run_id},
                            timeout=30,
                        )
                        out_resp.raise_for_status()
                        out_payload = out_resp.json() or {}
                        if not task_error:
                            task_error = str(out_payload.get("error") or "").strip()
                        if not task_error:
                            notebook_text = str(((out_payload.get("notebook_output") or {}).get("result")) or "").strip()
                            if notebook_text:
                                task_error = notebook_text
                    except Exception:
                        logger.exception("Could not load plan_dates output for run_id=%s", task_run_id)
                first_line = (task_error.splitlines()[0].strip() if task_error else "Unknown planning error")
                content = html.Div(
                    [
                        dbc.Alert(f"Planning failed: {first_line}", color="danger", className="mb-2"),
                        dbc.Button(
                            "View job run",
                            href=f"{host}/jobs/{job_id}/runs/{run_id}",
                            target="_blank",
                            color="link",
                            size="sm",
                            className="p-0",
                        ),
                    ]
                )
                return content, True, alert_components, {"display": "none"}

        expected_dates = [str(d) for d in (store_data.get("dates") or []) if str(d).strip()]
        if not expected_dates and str(store_data.get("business_date") or "").strip():
            expected_dates = [str(store_data.get("business_date")).strip()]
        child_rows = _load_parent_run_child_rows(run_id, str(store_data.get("fqn") or ""))
        row_by_date = {str(r.get("business_date") or "")[:10]: r for r in child_rows}
        if not expected_dates:
            expected_dates = [d for d in row_by_date.keys() if d]

        list_rows = []
        pass_count = warn_count = critical_count = failed_count = running_count = 0
        for dt in expected_dates:
            child = row_by_date.get(dt)
            status = str((child or {}).get("overall_status") or "").upper()
            if not status:
                status = "RUNNING" if not terminal else "UNKNOWN"

            if status == "PASS":
                badge = dbc.Badge("PASS", color="success")
                pass_count += 1
            elif status == "WARNING":
                badge = dbc.Badge("WARNING", color="warning")
                warn_count += 1
            elif status == "CRITICAL":
                badge = dbc.Badge("CRITICAL", color="danger")
                critical_count += 1
            elif status in {"ERROR", "FAILED"}:
                badge = dbc.Badge("FAILED", color="danger")
                failed_count += 1
            elif status == "RUNNING":
                badge = dbc.Badge("Running", color="primary")
                running_count += 1
            else:
                badge = dbc.Badge("Not available", color="secondary")

            worker_job_id = _safe_int((child or {}).get("job_id"), default=0)
            worker_run_id = _safe_int((child or {}).get("job_run_id"), default=0)
            run_link = (
                dbc.Button(
                    "Open worker run",
                    href=f"{host}/jobs/{worker_job_id}/runs/{worker_run_id}",
                    target="_blank",
                    color="link",
                    size="sm",
                    className="p-0",
                )
                if worker_job_id > 0 and worker_run_id > 0
                else html.Small("Not available")
            )
            list_rows.append(
                dbc.ListGroupItem(
                    dbc.Row(
                        [
                            dbc.Col(html.Small(dt), md=3),
                            dbc.Col(badge, md=3),
                            dbc.Col(run_link, md=4),
                            dbc.Col(
                                dbc.Button(
                                    "Open results",
                                    id={"type": "open-results-by-run", "run_id": str((child or {}).get("validation_run_id") or "")},
                                    color="link",
                                    size="sm",
                                    className="p-0",
                                    disabled=not bool((child or {}).get("validation_run_id")),
                                ),
                                md=2,
                                className="text-end",
                            ),
                        ],
                        className="g-2 align-items-center",
                    )
                )
            )

        summary = (
            f"PASS {pass_count}, WARNING {warn_count}, CRITICAL {critical_count}, "
            f"FAILED {failed_count}, RUNNING {running_count}"
        )
        content = html.Div(
            [
                html.Div(
                    [
                        html.Small(f"Parent run {run_id} · elapsed {elapsed}", className="text-muted"),
                        html.Div(
                            dbc.Button(
                                "View job run",
                                href=f"{host}/jobs/{job_id}/runs/{run_id}",
                                target="_blank",
                                color="link",
                                size="sm",
                                className="p-0",
                            )
                        ),
                    ],
                    className="d-flex justify-content-between align-items-center mb-2",
                ),
                dbc.Alert(summary, color="info" if running_count == 0 else "primary", className="mb-2"),
                dbc.ListGroup(list_rows, flush=True) if list_rows else html.Small("Planning dates…", className="text-muted"),
            ]
        )
        cancel_style = {"display": "inline-block" if (str(store_data.get("mode") or "").lower() == "range" and not terminal) else "none"}
        return content, terminal, alert_components, cancel_style

    if str(store_data.get("mode") or "single").lower() == "range":
        expected_dates = [str(d) for d in (store_data.get("dates") or []) if str(d).strip()]
        if not expected_dates:
            rs = str(store_data.get("range_start") or "")
            re = str(store_data.get("range_end") or "")
            dates, _err = _build_date_range(rs, re)
            expected_dates = [d.isoformat() for d in dates]
        validation_job_id = None
        try:
            validation_job_id, _, _, _ = _resolve_validation_jobs(host, token)
        except Exception:
            logger.exception("Failed to resolve validation job IDs for range tracker run_id=%s", run_id)
            validation_job_id = None
        iterations, per_date_status_error = _extract_range_iterations(
            host=host,
            token=token,
            parent_payload=run_payload,
            expected_dates=expected_dates,
            validation_job_id=validation_job_id,
            fqn=str(store_data.get("fqn") or ""),
        )
        tracker_notes: List[str] = []
        if per_date_status_error:
            tracker_notes.append(per_date_status_error)
        if store_data.get("run_ids"):
            # A range is one independent run per date: finished only when every date's run is.
            finished = [
                map_task_state(it.get("life_cycle", ""), it.get("result_state", "")) in {"done", "failed", "skipped"}
                for it in iterations
            ]
            terminal = bool(finished) and all(finished)
            overall_status = "SUCCEEDED" if terminal and all(
                str(it.get("result_state") or "").upper() == "SUCCESS" for it in iterations
            ) else ("FAILED" if terminal else "RUNNING")

        done_count = sum(1 for it in iterations if map_task_state(it.get("life_cycle", ""), it.get("result_state", "")) in {"done", "failed", "skipped"})
        total_count = len(expected_dates)
        progress_value = int((done_count / total_count) * 100) if total_count > 0 else 0
        start_label = datetime.fromtimestamp((start_ms or 0) / 1000).strftime("%H:%M") if start_ms else "—"

        status_by_date: Dict[str, str] = {}
        if terminal:
            parent_started_at = None
            if start_ms:
                parent_started_at = datetime.utcfromtimestamp(int(start_ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")
            for dt in expected_dates:
                try:
                    row_df = execute_query(
                        f"""
                        SELECT overall_status
                        FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
                        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                          AND business_date = :business_date
                          AND (:parent_start IS NULL OR created_timestamp >= :parent_start)
                        ORDER BY created_timestamp DESC
                        LIMIT 1
                        """,
                        {"fqn": store_data.get("fqn"), "business_date": dt, "parent_start": parent_started_at},
                    )
                    if row_df is not None and not row_df.empty:
                        status_by_date[dt] = str(row_df.iloc[0].get("overall_status") or "").upper()
                except Exception as exc:
                    logger.exception("Failed to query per-date validation result for %s on %s", store_data.get("fqn"), dt)
                    tracker_notes.append(_short_error(exc, limit=160))

        rows = []
        success_dates = warn_dates = critical_dates = failed_dates = 0
        for it in iterations:
            dt = it.get("date")
            final_status = str(status_by_date.get(str(dt), "")).upper()
            if terminal:
                if final_status in {"PASS", "WARNING", "CRITICAL"}:
                    it["life_cycle"] = "TERMINATED"
                    it["result_state"] = "SUCCESS"
                    it["no_result"] = False
                elif final_status:
                    it["life_cycle"] = "TERMINATED"
                    it["result_state"] = "FAILED"
                    it["no_result"] = False
                else:
                    it["no_result"] = True

            state = map_task_state(it.get("life_cycle", ""), it.get("result_state", ""))
            run_link = None
            if it.get("run_id") and validation_job_id:
                run_link = dbc.Button(
                    "Open",
                    href=f"{host}/jobs/{validation_job_id}/runs/{it.get('run_id')}",
                    target="_blank",
                    color="link",
                    size="sm",
                    className="p-0",
                )
            rows.append(
                dbc.ListGroupItem(
                    dbc.Row(
                        [
                            dbc.Col(html.Small(dt), md=4),
                            dbc.Col(
                                dbc.Badge("No result", color="secondary")
                                if terminal and it.get("no_result")
                                else _state_chip(it.get("life_cycle", ""), it.get("result_state", ""), it.get("stage", "")),
                                md=4,
                            ),
                            dbc.Col(run_link or html.Small("—"), md=4, className="text-end"),
                        ],
                        className="g-2 align-items-center",
                    )
                )
            )
            if terminal:
                if final_status == "PASS":
                    success_dates += 1
                elif final_status == "WARNING":
                    warn_dates += 1
                elif final_status == "CRITICAL":
                    critical_dates += 1
                elif final_status:
                    failed_dates += 1
            else:
                if state == "done" and it.get("run_id"):
                    try:
                        row_df = execute_query(
                            f"""
                            SELECT overall_status
                            FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
                            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                              AND business_date = :business_date
                            ORDER BY created_timestamp DESC
                            LIMIT 1
                            """,
                            {"fqn": store_data.get("fqn"), "business_date": dt},
                        )
                        if not row_df.empty:
                            os_val = str(row_df.iloc[0].get("overall_status") or "").upper()
                            if os_val == "PASS":
                                success_dates += 1
                            elif os_val == "WARNING":
                                warn_dates += 1
                            elif os_val == "CRITICAL":
                                critical_dates += 1
                            else:
                                failed_dates += 1
                    except Exception as exc:
                        logger.exception("Failed to query in-progress per-date validation result for %s on %s", store_data.get("fqn"), dt)
                        tracker_notes.append(_short_error(exc, limit=160))
                elif state == "failed":
                    failed_dates += 1

        shown_done_count = total_count if terminal else done_count
        title = f"Validating {store_data.get('fqn')} · {shown_done_count} of {total_count} dates · started {start_label}"
        header = html.H6(title, className="mb-2")
        cancel_style = {"display": "inline-block" if not terminal else "none"}
        note_text = ""
        if tracker_notes:
            dedup = []
            for n in tracker_notes:
                if n and n not in dedup:
                    dedup.append(n)
            if dedup:
                note_text = "; ".join(dedup)
        note_component = (
            html.Small(
                f"Could not read per-date status: {note_text}",
                style={"color": "#6c757d", "display": "block", "marginBottom": "6px"},
            )
            if note_text
            else None
        )

        if terminal:
            summary = dbc.Alert(
                f"Completed: PASS {success_dates}, WARNING {warn_dates}, CRITICAL {critical_dates}, FAILED {failed_dates}",
                color="info" if overall_status == "SUCCEEDED" else "warning",
                className="mb-2",
            )
            body = [header]
            if note_component is not None:
                body.append(note_component)
            body.extend([summary, dbc.ListGroup(rows, flush=True)])
            return html.Div(body), True, alert_components, cancel_style

        body = [header]
        if note_component is not None:
            body.append(note_component)
        body.extend([dbc.Progress(value=progress_value, color="info", style={"height": "4px"}, className="my-2"), dbc.ListGroup(rows, flush=True)])
        return html.Div(body), False, alert_components, cancel_style

    stage_data = {
        key: {"state": "waiting", "duration": "—", "detail": ""}
        for key in STAGE_ORDER
    }
    validation_counts = {"passed": 0, "warned": 0, "failed": 0, "total": 0}
    ai_preview = ""
    failed_stage = ""
    failed_message = state_message[:300] if state_message else ""

    tasks = run_payload.get("tasks") or []
    for task in tasks:
        task_key = task.get("task_key")
        if task_key not in STAGE_ORDER:
            continue

        t_state = task.get("state") or {}
        step_state = map_task_state(
            str(t_state.get("life_cycle_state") or ""),
            str(t_state.get("result_state") or ""),
        )
        stage_data[task_key]["state"] = step_state
        stage_data[task_key]["duration"] = _fmt_duration(
            _duration_seconds(task.get("start_time"), task.get("end_time"))
        )
        stage_data[task_key]["detail"] = str(t_state.get("state_message") or "")[:140]

        task_run_id = task.get("run_id")
        if step_state in {"done", "failed", "skipped"} and task_run_id:
            try:
                out_resp = requests.get(
                    f"{host}/api/2.1/jobs/runs/get-output",
                    headers=_headers(token),
                    params={"run_id": int(task_run_id)},
                    timeout=30,
                )
                out_resp.raise_for_status()
                out_payload = out_resp.json() or {}
                notebook_output = out_payload.get("notebook_output") or {}
                parsed = _parse_notebook_output(str(notebook_output.get("result") or ""))
                if task_key == "ensure_baseline":
                    action = str(parsed.get("action") or "").lower()
                    baseline_date = str(parsed.get("baseline_date") or "")
                    ws = str(parsed.get("window_start") or "")
                    we = str(parsed.get("window_end") or "")
                    if action == "skipped":
                        stage_data[task_key]["detail"] = f"Baseline already available: {baseline_date}"
                    elif action == "computed":
                        stage_data[task_key]["detail"] = f"Computed baseline for {baseline_date}"
                    if ws and we:
                        stage_data[task_key]["detail"] += f" ({ws} – {we})"
                elif task_key == "validate":
                    validation_counts = {
                        "passed": _safe_int(parsed.get("passed")),
                        "warned": _safe_int(parsed.get("warned")),
                        "failed": _safe_int(parsed.get("failed")),
                        "total": _safe_int(parsed.get("total")),
                    }
                    stage_data[task_key]["detail"] = (
                        f"Passed {validation_counts['passed']}, Warned {validation_counts['warned']}, "
                        f"Failed {validation_counts['failed']}, Total {validation_counts['total']}"
                    )
                elif task_key == "ai_summary":
                    ai_preview = str(parsed.get("summary_preview") or "")[:300]
                    ai_status = str(parsed.get("ai_status") or "")
                    stage_data[task_key]["detail"] = ai_preview or ai_status or stage_data[task_key]["detail"]
            except Exception as exc:
                stage_data[task_key]["detail"] = f"Could not load task output: {_short_error(exc, 120)}"

        if step_state == "failed" and not failed_stage:
            failed_stage = STAGE_KEY_TO_LABEL.get(task_key, task_key)
            failed_message = str((task.get("state") or {}).get("state_message") or failed_message)[:300]

    completed_stages = sum(1 for key in STAGE_ORDER if stage_data[key]["state"] in {"done", "skipped", "failed"})
    progress_value = int((completed_stages / 3) * 100)

    header = dbc.Row(
        [
            dbc.Col(
                [
                    html.H6(
                        [
                            store_data.get("fqn", "—"),
                            html.Span(f" | {store_data.get('business_date', '—')}", className="text-muted ms-2"),
                            _status_pill(overall_status),
                        ],
                        className="mb-1",
                    ),
                    html.Small(f"Elapsed: {elapsed}", className="text-muted"),
                ],
                md=8,
            ),
            dbc.Col(
                dbc.Button(
                    "View job run",
                    href=f"{host}/jobs/{job_id}/runs/{run_id}",
                    target="_blank",
                    color="link",
                    className="p-0",
                ),
                md=4,
                className="text-end",
            ),
        ],
        className="g-2 align-items-center",
    )

    if terminal and overall_status == "SUCCEEDED":
        alert_components.append(
            dbc.Toast(
                f"Validation finished in {elapsed}.",
                id="val-run-complete-toast",
                header="Validation complete",
                icon="success",
                duration=4000,
                is_open=True,
                dismissable=True,
            )
        )
        success_body = html.Div(
            [
                header,
                html.Hr(),
                dbc.Row(
                    [
                        dbc.Col(dbc.Badge(f"Passed: {validation_counts['passed']}", color="success", className="w-100 p-2")),
                        dbc.Col(dbc.Badge(f"Warnings: {validation_counts['warned']}", color="warning", className="w-100 p-2")),
                        dbc.Col(dbc.Badge(f"Failed: {validation_counts['failed']}", color="danger", className="w-100 p-2")),
                        dbc.Col(dbc.Badge(f"Total: {validation_counts['total']}", color="secondary", className="w-100 p-2")),
                    ],
                    className="g-2 mb-3",
                ),
                html.P(ai_preview or "AI summary preview not available.", className="mb-3"),
                dbc.Button(
                    "View results",
                    id={"type": "view-validation-results-btn", "index": 0},
                    color="primary",
                    n_clicks=0,
                ),
            ]
        )
        return success_body, True, alert_components, {"display": "none"}

    if terminal and overall_status == "FAILED":
        failure_body = html.Div(
            [
                header,
                html.Hr(),
                dbc.Alert(
                    [
                        html.Div(f"Failed stage: {failed_stage or 'Unknown'}", className="fw-semibold"),
                        html.Div((failed_message or "Validation workflow failed.")[:300]),
                    ],
                    color="danger",
                    className="mb-3",
                ),
                dbc.Button("Retry", id="retry-validation-run-btn", color="warning", n_clicks=0),
            ]
        )
        return failure_body, True, alert_components, {"display": "none"}

    stepper = dbc.Row(
        [
            dbc.Col(
                dbc.Card(
                    dbc.CardBody(
                        [
                            html.Div(STAGE_KEY_TO_LABEL[key], className="fw-semibold mb-1"),
                            html.Div(_task_icon(stage_data[key]["state"]), className="mb-1"),
                            html.Small(stage_data[key]["duration"], className="text-muted d-block"),
                            html.Small(stage_data[key]["detail"] or "—", className="text-muted"),
                        ]
                    ),
                    className="h-100",
                ),
                md=4,
            )
            for key in STAGE_ORDER
        ],
        className="g-2 mt-1",
    )

    content = html.Div(
        [
            header,
            dbc.Progress(value=progress_value, color="info", style={"height": "4px"}, className="my-3"),
            stepper,
        ]
    )
    return content, False, alert_components, {"display": "none"}


@callback(
    Output("val-table-filter", "value"),
    Output("val-date-filter", "date"),
    # Keep this callback wired only to always-present or pattern-matched components.
    # When opening results from the tracker, we intentionally clear the hidden run filter
    # so the history filters continue to work normally afterward.
    Output("val-results-run-id-filter", "data", allow_duplicate=True),
    Input({"type": "view-validation-results-btn", "index": ALL}, "n_clicks"),
    State("val-run-tracker-store", "data"),
    prevent_initial_call=True,
)
def apply_filters_from_tracker(_n_clicks, store_data):
    clicks = [int(c or 0) for c in (_n_clicks or []) if c is not None]
    if not clicks or max(clicks) <= 0:
        raise dash.exceptions.PreventUpdate
    if not store_data:
        return dash.no_update, dash.no_update, dash.no_update
    fqn = str(store_data.get("fqn") or "")
    business_date = str(store_data.get("business_date") or "")
    table_name = fqn.split(".")[-1] if fqn else None
    return table_name, business_date, ""


@callback(
    Output("val-daily-auto-note", "children"),
    Input("refresh-val-runs-btn", "n_clicks"),
    Input("val-schedule-refresh", "n_intervals"),
    Input("val-run-table", "value"),
    prevent_initial_call=False,
)
def load_daily_schedule_label(_n_clicks, _n_intervals, selected_table):
    return _selected_table_schedule_text(selected_table)


@callback(
    Output("val-table-filter", "options"),
    Input("refresh-val-runs-btn", "n_clicks"),
    prevent_initial_call=False,
)
def load_validation_table_filter_options(_n_clicks):
    try:
        return _history_table_filter_options()
    except Exception as exc:
        logger.error("Failed to load validation table filter options: %s", exc)
        return []


@callback(
    Output("val-recent-table-filter", "value"),
    Input("val-run-table", "value"),
    prevent_initial_call=False,
)
def sync_recent_table_filter(selected_table):
    return str(selected_table).strip() if selected_table else "ALL"


@callback(
    Output("val-recent-runs-page", "data"),
    Input("val-recent-prev-btn", "n_clicks"),
    Input("val-recent-next-btn", "n_clicks"),
    Input("val-recent-refresh-btn", "n_clicks"),
    Input("val-recent-table-filter", "value"),
    Input("val-recent-run-type-filter", "value"),
    Input("val-recent-status-filter", "value"),
    State("val-recent-runs-page", "data"),
    prevent_initial_call=True,
)
def update_recent_runs_page(_prev_clicks, _next_clicks, _refresh_clicks, *_args):
    current_page = _safe_int(_args[-1], default=0)
    triggered = ctx.triggered_id
    if triggered == "val-recent-prev-btn":
        return max(0, current_page - 1)
    if triggered == "val-recent-next-btn":
        return current_page + 1
    return 0


@callback(
    Output("val-recent-runs-content", "children"),
    Output("val-recent-table-filter", "options"),
    Output("val-recent-prev-btn", "disabled"),
    Output("val-recent-next-btn", "disabled"),
    Output("val-recent-page-label", "children"),
    Output("val-recent-runs-poll", "disabled"),
    Input("val-recent-runs-page", "data"),
    Input("val-recent-refresh-btn", "n_clicks"),
    Input("val-recent-runs-poll", "n_intervals"),
    Input("val-recent-table-filter", "value"),
    Input("val-recent-run-type-filter", "value"),
    Input("val-recent-status-filter", "value"),
    prevent_initial_call=False,
)
def load_recent_runs_card(page_data, _refresh_clicks, _poll_ticks, table_filter, run_type, status):
    page = max(0, _safe_int(page_data, default=0))
    page_size = RECENT_RUNS_PAGE_SIZE
    try:
        rows_df, total_count = _load_recent_runs_page(
            table_fqn=str(table_filter or "ALL"),
            run_type=str(run_type or "ALL"),
            status=str(status or "ALL"),
            date_from="",
            date_to="",
            page=page,
            page_size=page_size,
        )
        table_options = _recent_runs_table_options()
    except Exception as exc:
        return (
            dbc.Alert(f"Could not load recent runs: {_short_error(exc)}", color="warning"),
            [{"label": "All tables", "value": "ALL"}],
            True,
            True,
            "Page 1",
            True,
        )

    start_index = page * page_size
    shown_rows = len(rows_df.index)
    has_running = False
    if shown_rows == 0:
        selected_table = str(table_filter or "ALL").strip()
        if selected_table and selected_table.upper() != "ALL":
            content = dbc.Alert(_recent_runs_empty_message_for_table(selected_table), color="light", className="mb-0")
        else:
            content = dbc.Alert("No runs found for the selected filters.", color="light", className="mb-0")
    else:
        body_rows = []
        for _, row in rows_df.iterrows():
            status_value = str(row.get("overall_status") or "").upper()
            run_type_value = str(row.get("run_type") or "").upper()
            has_running = has_running or status_value in {"RUNNING", "PENDING", "QUEUED"}
            run_id = str(row.get("validation_run_id") or "")
            open_job_id = _safe_int(row.get("open_job_id"), default=0)
            open_job_run_id = _safe_int(row.get("open_job_run_id"), default=0)
            job_link = (
                dbc.Button(
                    "Open job run",
                    href=f"/jobs/{open_job_id}/runs/{open_job_run_id}",
                    target="_blank",
                    color="link",
                    size="sm",
                    className="p-0",
                )
                if open_job_id > 0 and open_job_run_id > 0
                else html.Small("Not available", className="text-muted")
            )
            open_results = dbc.Button(
                "Open results",
                id={"type": "recent-open-results", "run_id": run_id},
                color="link",
                size="sm",
                className="p-0",
                disabled=not bool(run_id),
            )
            duration_seconds = _safe_int(row.get("validation_duration_seconds"), default=0)
            duration_text = _fmt_duration(duration_seconds if duration_seconds > 0 else None)
            skipped_reason = str(row.get("skipped_reason") or "").strip()
            reason_cell = skipped_reason if status_value == "SKIPPED" and skipped_reason else "—"
            body_rows.append(
                html.Tr(
                    [
                        html.Td(str(row.get("table_name") or "—")),
                        html.Td(str(row.get("business_date") or "—")),
                        html.Td(_status_badge(status_value)),
                        html.Td(_run_type_badge(run_type_value)),
                        html.Td(reason_cell),
                        html.Td(_format_started_ist(row.get("created_timestamp"))),
                        html.Td(duration_text),
                        html.Td(job_link),
                        html.Td(open_results),
                    ]
                )
            )
        content = dbc.Table(
            [
                html.Thead(
                    html.Tr(
                        [
                            html.Th("Table"),
                            html.Th("Business date"),
                            html.Th("Status"),
                            html.Th("Run type"),
                            html.Th("Reason"),
                            html.Th("Started (India time)"),
                            html.Th("Duration"),
                            html.Th("Open job run"),
                            html.Th("Open results"),
                        ]
                    )
                ),
                html.Tbody(body_rows),
            ],
            bordered=False,
            hover=True,
            responsive=True,
            striped=True,
            className="mb-2",
        )

    page_label = (
        f"Showing {start_index + 1}-{start_index + shown_rows} of {total_count}"
        if total_count and shown_rows
        else "Showing 0 of 0"
    )
    prev_disabled = page <= 0
    next_disabled = (start_index + shown_rows) >= total_count
    poll_disabled = not has_running
    return content, table_options, prev_disabled, next_disabled, page_label, poll_disabled


@callback(
    Output("val-results-run-id-filter", "data", allow_duplicate=True),
    Input({"type": "recent-open-results", "run_id": ALL}, "n_clicks"),
    Input({"type": "open-results-by-run", "run_id": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def select_run_from_open_results(_recent_clicks, _tracker_clicks):
    triggered = ctx.triggered_id
    if not isinstance(triggered, dict):
        raise dash.exceptions.PreventUpdate
    run_id = str(triggered.get("run_id") or "").strip()
    if not run_id:
        raise dash.exceptions.PreventUpdate
    return run_id


@callback(
    Output("val-results-run-id-filter", "data"),
    Input("refresh-val-runs-btn", "n_clicks"),
    Input("val-status-filter", "value"),
    Input("val-table-filter", "value"),
    Input("val-date-filter", "date"),
    Input("val-run-filter-clear-btn", "n_clicks"),
    prevent_initial_call=True,
)
def clear_run_id_filter(_refresh_clicks, _status_filter, _table_filter, _date_filter, _clear_clicks):
    return ""


@callback(
    Output("val-run-filter-note", "children"),
    Output("val-run-filter-clear-btn", "style"),
    Input("val-results-run-id-filter", "data"),
    prevent_initial_call=False,
)
def render_run_filter_note(run_id_filter):
    run_id = str(run_id_filter or "").strip()
    if not run_id:
        return "", {"display": "none"}
    try:
        row_df = execute_query(
            f"""
            SELECT
                fully_qualified_name,
                business_date
            FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
            WHERE validation_run_id = :run_id
            ORDER BY created_timestamp DESC
            LIMIT 1
            """,
            {"run_id": run_id},
        )
        if row_df is not None and not row_df.empty:
            row = row_df.iloc[0]
            fqn = str(row.get("fully_qualified_name") or "").strip()
            table_name = fqn.split(".")[-1] if fqn else "Unknown table"
            business_date = str(row.get("business_date") or "").strip()[:10] or "Unknown date"
            return f"Showing one run ({table_name} · {business_date})", {"display": "inline-block"}
    except Exception:
        logger.exception("Could not render run filter note for run_id=%s", run_id)
    return "Showing one run", {"display": "inline-block"}


@callback(
    Output("val-runs-table", "rowData"),
    Output("val-runs-empty-note", "children"),
    Input("refresh-val-runs-btn", "n_clicks"),
    Input("val-run-poll-interval", "n_intervals"),
    Input("val-status-filter", "value"),
    Input("val-table-filter", "value"),
    Input("val-date-filter", "date"),
    Input("val-results-run-id-filter", "data"),
    Input("val-show-earlier-runs", "value"),
    prevent_initial_call=False,
)
def load_validation_runs(_n_clicks, _poll_tick, status_filter, table_filter, date_filter, run_id_filter, show_earlier_runs):
    if _schema_blocking_message(["uc1_validation_run_b"]):
        return [], "Database update needed before loading validation runs."
    try:
        try:
            df = execute_query(get_validation_run_summary(include_superseded=bool(show_earlier_runs)))
        except Exception as exc:
            err = str(exc).lower()
            if "run_type" not in err and "status_reason" not in err and "is_superseded" not in err:
                raise
            logger.warning("run summary columns missing; using compatibility query.")
            df = execute_query(
                f"""
                SELECT
                    validation_run_id,
                    business_date,
                    SUBSTRING_INDEX(fully_qualified_name, '.', -1) AS table_name,
                    fully_qualified_name,
                    COALESCE(trigger_source, 'MANUAL') AS run_type,
                    overall_status,
                    total_checks_run,
                    total_checks_passed,
                    total_checks_warned,
                    total_checks_critical,
                    total_checks_errored,
                    ai_enrichment_status,
                    CAST(NULL AS STRING) AS status_reason,
                    CAST(false AS BOOLEAN) AS is_superseded,
                    CASE WHEN alert_sent = true THEN 'YES' ELSE 'NO' END AS alert_fired,
                    ROUND(validation_duration_seconds, 2) AS duration_sec,
                    created_timestamp
                FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
                ORDER BY business_date DESC, fully_qualified_name
                """
            )
        if df.empty:
            return [], "No validation runs yet for the selected filters."

        if run_id_filter and str(run_id_filter).strip():
            df = df[df["validation_run_id"].astype(str) == str(run_id_filter).strip()]
        else:
            if status_filter and status_filter != "ALL":
                df = df[df["overall_status"] == status_filter]
            if table_filter:
                table_filter_str = str(table_filter).strip()
                if "." in table_filter_str:
                    df = df[
                        df["fully_qualified_name"].astype(str).str.strip().str.lower()
                        == table_filter_str.lower()
                    ]
                else:
                    df = df[df["table_name"] == table_filter]
            if date_filter and str(date_filter).strip():
                target_date = str(date_filter).strip()[:10]
                df = df[df["business_date"].astype(str).str[:10] == target_date]

        rows = []
        for _, row in df.iterrows():
            is_superseded = bool(row.get("is_superseded", False))
            overall_status = "Replaced by a later run" if is_superseded else str(row.get("overall_status", ""))
            rows.append(
                {
                    "validation_run_id": str(row.get("validation_run_id", "")),
                    "business_date": str(row.get("business_date", "")),
                    "table_name": str(row.get("table_name", "")),
                    "fully_qualified_name": str(row.get("fully_qualified_name", "")),
                    "run_type": str(row.get("run_type", "")),
                    "overall_status": overall_status,
                    "total_checks_run": _safe_int(row.get("total_checks_run")),
                    "total_checks_passed": _safe_int(row.get("total_checks_passed")),
                    "total_checks_warned": _safe_int(row.get("total_checks_warned")),
                    "total_checks_critical": _safe_int(row.get("total_checks_critical")),
                    "total_checks_errored": _safe_int(row.get("total_checks_errored")),
                    "total_checks_info": max(
                        0,
                        _safe_int(row.get("total_checks_run"))
                        - _safe_int(row.get("total_checks_passed"))
                        - _safe_int(row.get("total_checks_warned"))
                        - _safe_int(row.get("total_checks_critical"))
                        - _safe_int(row.get("total_checks_errored")),
                    ),
                    "status_reason": str(row.get("status_reason", "") or ""),
                    "ai_enrichment_status": str(row.get("ai_enrichment_status", "")),
                    "alert_fired": str(row.get("alert_fired", "NO")),
                }
            )
        empty_note = "No validation runs yet for the selected filters." if not rows else ""
        return rows, empty_note
    except Exception as exc:
        logger.error("Failed to load validation runs: %s", exc)
        return [], ""


@callback(
    Output("val-last-daily-run", "children"),
    Input("refresh-val-runs-btn", "n_clicks"),
    Input("val-run-poll-interval", "n_intervals"),
    prevent_initial_call=False,
)
def load_last_daily_run(_n_clicks, _n_intervals):
    if _schema_blocking_message(["uc1_validation_run_b", "uc1_table_registry_b"]):
        return dbc.Alert("Database update needed before loading last scheduled runs.", color="warning")
    try:
        active_tables = execute_query(
            f"""
            WITH latest_registry AS (
                SELECT
                    fully_qualified_name,
                    table_name,
                    validation_lag_days,
                    schedule_enabled,
                    schedule_frequency,
                    schedule_days,
                    schedule_time,
                    schedule_timezone,
                    schedule_notify_on,
                    schedule_start_hour,
                    ROW_NUMBER() OVER (
                        PARTITION BY LOWER(TRIM(fully_qualified_name))
                        ORDER BY registered_timestamp DESC
                    ) AS rn
                FROM {TABLE_REGISTRY}
                WHERE COALESCE(is_active, true) = true
            )
            SELECT
                fully_qualified_name,
                table_name,
                validation_lag_days,
                schedule_enabled,
                schedule_frequency,
                schedule_days,
                schedule_time,
                schedule_timezone,
                schedule_notify_on,
                schedule_start_hour
            FROM latest_registry
            WHERE rn = 1
            ORDER BY fully_qualified_name
            """
        )
        scheduled_runs = execute_query(
            f"""
            WITH ranked AS (
                SELECT
                    fully_qualified_name,
                    business_date,
                    overall_status,
                    created_timestamp,
                    COALESCE(parent_job_id, job_id) AS open_job_id,
                    COALESCE(parent_job_run_id, job_run_id) AS open_job_run_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY LOWER(TRIM(fully_qualified_name))
                        ORDER BY created_timestamp DESC
                    ) AS rn
                FROM {CATALOG}.{SCHEMA}.uc1_validation_run_b
                WHERE UPPER(
                    COALESCE(
                        NULLIF(TRIM(run_type), ''),
                        CASE WHEN UPPER(COALESCE(trigger_source, '')) IN ('SCHEDULE', 'SCHEDULED') THEN 'SCHEDULED' ELSE '' END
                    )
                ) = 'SCHEDULED'
            )
            SELECT
                fully_qualified_name,
                business_date,
                overall_status,
                created_timestamp,
                open_job_id,
                open_job_run_id
            FROM ranked
            WHERE rn = 1
            """
        )
    except Exception as exc:
        logger.error("Failed to load last scheduled runs summary: %s", exc)
        return dbc.Alert(f"Could not load last scheduled runs: {_short_error(exc)}", color="warning", className="mb-0")

    if active_tables is None or active_tables.empty:
        return dbc.Alert("No active tables found.", color="info", className="mb-0")

    by_fqn = {}
    if scheduled_runs is not None and not scheduled_runs.empty:
        scheduled_iter = scheduled_runs.iterrows()
    else:
        scheduled_iter = []
    for _, row in scheduled_iter:
        by_fqn[str(row.get("fully_qualified_name") or "").strip().lower()] = row.to_dict()

    now_ist = datetime.now(IST_ZONE)
    rows = []
    for _, row in active_tables.iterrows():
        fqn = str(row.get("fully_qualified_name") or "").strip()
        table_name = str(row.get("table_name") or fqn.split(".")[-1] or "—")
        latest = by_fqn.get(fqn.lower())
        if latest:
            status = str(latest.get("overall_status") or "").upper()
            started = _format_started_ist(latest.get("created_timestamp"))
            business_date = str(latest.get("business_date") or "—")
            open_job_id = _safe_int(latest.get("open_job_id"), default=0)
            open_job_run_id = _safe_int(latest.get("open_job_run_id"), default=0)
            job_link = (
                dbc.Button(
                    "Open job run",
                    href=f"/jobs/{open_job_id}/runs/{open_job_run_id}",
                    target="_blank",
                    color="link",
                    size="sm",
                    className="p-0",
                )
                if open_job_id > 0 and open_job_run_id > 0
                else html.Small("Not available", className="text-muted")
            )
            rows.append(
                dbc.ListGroupItem(
                    dbc.Row(
                        [
                            dbc.Col(html.Small(table_name), md=3),
                            dbc.Col(html.Small(business_date), md=2),
                            dbc.Col(_status_badge(status), md=2),
                            dbc.Col(html.Small(started), md=3),
                            dbc.Col(job_link, md=2, className="text-end"),
                        ],
                        className="g-2 align-items-center",
                    )
                )
            )
            continue

        schedule_cfg = normalize_schedule(
            {
                "validation_lag_days": row.get("validation_lag_days"),
                "schedule_enabled": row.get("schedule_enabled"),
                "schedule_frequency": row.get("schedule_frequency"),
                "schedule_days": row.get("schedule_days"),
                "schedule_time": row.get("schedule_time"),
                "schedule_timezone": row.get("schedule_timezone"),
                "schedule_notify_on": row.get("schedule_notify_on"),
                "schedule_start_hour": row.get("schedule_start_hour"),
            }
        )
        next_runs = schedule_next_runs(now_ist, schedule_cfg, count=1)
        next_text = next_runs[0].strftime("%Y-%m-%d %H:%M") if next_runs else "not scheduled"
        rows.append(
            dbc.ListGroupItem(
                dbc.Row(
                    [
                        dbc.Col(html.Small(table_name), md=3),
                        dbc.Col(html.Small("—"), md=2),
                        dbc.Col(dbc.Badge("Waiting", color="secondary"), md=2),
                        dbc.Col(html.Small(f"Waiting for first scheduled run - next: {next_text}"), md=5),
                    ],
                    className="g-2 align-items-center",
                )
            )
        )

    return dbc.ListGroup(rows, flush=True)


@callback(
    Output("check-detail-header", "children"),
    Output("check-detail-container", "children"),
    Output("ai-analysis-panel", "children"),
    Output("a1-preview-btn", "style"),
    Output("a1-alert-store", "data"),
    Input("val-runs-table", "selectedRows"),
    prevent_initial_call=True,
)
def load_check_details(selected_rows):
    hidden = {"display": "none"}
    visible = {"display": "inline-block"}

    if not selected_rows:
        return (
            "Check Results Detail",
            html.P("Select a run above.", className="text-muted"),
            html.P("AI analysis appears here.", className="text-muted"),
            hidden,
            None,
        )

    row = selected_rows[0]
    run_id = row.get("validation_run_id", "")
    table = row.get("table_name", "")
    business_date = row.get("business_date", "")
    status = row.get("overall_status", "")
    alerted = row.get("alert_fired", "NO")
    emoji = STATUS_EMOJI.get(status, "⚪")
    header = f"Check Results — {table} on {business_date}  {emoji} {status}"

    if not run_id:
        return header, error_alert("No run ID."), html.Div(), hidden, None

    try:
        schema_notice = None
        include_baseline_columns = True
        missing_columns = []
        try:
            snapshot = get_schema_snapshot()
            missing_columns = list((snapshot.get("missing") or {}).get("uc1_validation_results_b") or [])
        except Exception as exc:
            logger.warning("Schema snapshot unavailable in check details view: %s", _short_error(exc))
        baseline_ref_cols = {"baseline_date", "baseline_window_start", "baseline_window_end"}
        if any(col in baseline_ref_cols for col in missing_columns):
            include_baseline_columns = False
            hints = MIGRATION_HINTS.get("uc1_validation_results_b", {})
            files = sorted({hints.get(col, "") for col in missing_columns if hints.get(col)})
            migration_ref = ", ".join(files) if files else "agent1/admin/ddl_scripts.ipynb"
            schema_notice = dbc.Alert(
                f"Database update needed: run {migration_ref}",
                color="warning",
                className="mb-2",
            )

        df = execute_query(*_validation_results_query_for_run(run_id, include_baseline_columns=include_baseline_columns))
        if df.empty:
            return header, info_alert("No check results found."), html.Div(), hidden, None

        parsed_rows = []
        business_date_key = str(row.get("business_date") or "")[:10]
        fallback_anchor = _anchor_for_business_date(business_date_key) or ""
        baseline_lookup_keys: List[Tuple[str, str, str]] = []
        for _, r in df.iterrows():
            check_detail_raw = r.get("check_detail")
            detail_obj: Dict[str, Any] = {}
            try:
                detail_obj = json.loads(str(check_detail_raw or "{}"))
            except Exception:
                detail_obj = {}
            check_type = canonical_check_name(r.get("check_type"))
            row_baseline_date_key = str(r.get("baseline_date") or "").strip()[:10]
            detail_baseline_date_key = str(detail_obj.get("baseline_date") or "").strip()[:10] if isinstance(detail_obj, dict) else ""
            baseline_date_key = row_baseline_date_key or detail_baseline_date_key or fallback_anchor
            column_key = _normalize_baseline_column_name(r.get("column_name"))
            if check_type and check_type not in BASELINE_FREE_CHECKS:
                baseline_lookup_keys.append((column_key, check_type, baseline_date_key))
            parsed_rows.append(
                {
                    "row": r,
                    "detail_obj": detail_obj,
                    "check_type": check_type,
                    "baseline_date_key": baseline_date_key,
                    "row_baseline_window_start": r.get("baseline_window_start"),
                    "row_baseline_window_end": r.get("baseline_window_end"),
                    "detail_baseline_mode": detail_obj.get("baseline_mode") if isinstance(detail_obj, dict) else None,
                    "column_key": column_key,
                }
            )

        baseline_period_map = _load_baseline_period_map(
            str(row.get("fully_qualified_name") or ""),
            business_date_key,
            baseline_lookup_keys,
        )

        table_rows = []
        for parsed in parsed_rows:
            r = parsed["row"]
            detail_obj = parsed["detail_obj"]
            check_type = parsed["check_type"]
            obs_raw = r.get("observed_value")
            base_raw = r.get("baseline_value")
            signed_dev = compute_signed_deviation(obs_raw, base_raw, check_type)
            check_status = str(r.get("check_status", ""))
            column_name = _display_column_name(r.get("column_name"))
            check_type_label = _check_type_label(check_type)
            if check_type == "CROSS_COLUMN_CONSISTENCY":
                rule_label = str(detail_obj.get("rule_label") or "").strip() if isinstance(detail_obj, dict) else ""
                if rule_label:
                    check_type_label = f"Cross column rule: {rule_label}"
                if column_name.startswith("__rule__:"):
                    column_name = "table-level"

            baseline_period = "Not used" if check_type in BASELINE_FREE_CHECKS else "Not recorded"
            if check_type not in BASELINE_FREE_CHECKS:
                row_period = _baseline_period_text(
                    parsed.get("row_baseline_window_start"),
                    parsed.get("row_baseline_window_end"),
                    parsed.get("detail_baseline_mode"),
                )
                if row_period != "Not recorded":
                    baseline_period = row_period
                else:
                    baseline_key = (
                        parsed["column_key"],
                        check_type,
                        parsed["baseline_date_key"],
                    )
                    baseline_meta = baseline_period_map.get(baseline_key)
                    if baseline_meta:
                        baseline_period = _baseline_period_text(
                            baseline_meta.get("baseline_window_start"),
                            baseline_meta.get("baseline_window_end"),
                            baseline_meta.get("baseline_mode"),
                        )

            table_rows.append(
                {
                    "check_type": check_type_label,
                    "check_level": str(r.get("check_level", "")),
                    "column_name": column_name,
                    "check_status": check_status,
                    "observed_value": fmt_number(obs_raw),
                    "baseline_value": fmt_number(base_raw),
                    "baseline_period": baseline_period,
                    "deviation_pct": _append_unit_text(fmt_deviation(signed_dev, check_type), _check_type_unit(check_type)),
                    "warn_threshold": _fmt_value_with_unit(r.get("threshold_warning"), _check_type_unit(check_type)),
                    "crit_threshold": _fmt_value_with_unit(r.get("threshold_critical"), _check_type_unit(check_type)),
                    "detail_summary": summarize_check_detail(check_type, check_status, detail_obj),
                }
            )

        detail_table = dag.AgGrid(
            **ag_grid_props(
                grid_id="val-check-detail-grid",
                row_data=table_rows,
                col_defs=[
                    {"field": "check_type", "headerName": "Check Type", "flex": 1, "minWidth": 200},
                    {"field": "check_level", "headerName": "Level", "minWidth": 150},
                    {"field": "column_name", "headerName": "Column", "flex": 1, "minWidth": 220},
                    {
                        "field": "check_status",
                        "headerName": "Status",
                        "minWidth": 150,
                        "cellStyle": {"function": AG_STATUS_CELL_STYLE_JS},
                    },
                    {"field": "observed_value", "headerName": "Observed", "width": 110},
                    {"field": "baseline_value", "headerName": "Baseline", "width": 110},
                    {"field": "baseline_period", "headerName": "Baseline period", "minWidth": 230},
                    {"field": "deviation_pct", "headerName": "Deviation", "width": 130},
                    {"field": "warn_threshold", "headerName": "Warning", "width": 110},
                    {"field": "crit_threshold", "headerName": "Critical", "width": 110},
                    {
                        "field": "detail_summary",
                        "headerName": "Details",
                        "flex": 2,
                        "minWidth": 320,
                        "wrapText": True,
                        "autoHeight": True,
                        "tooltipField": "detail_summary",
                    },
                ],
                page_size=20,
                status_col="check_status",
            )
        )

        ai_rows = df[df["ai_summary"].notna() & (df["ai_summary"] != "")]
        ai_status = _load_ai_status(run_id) or str(row.get("ai_enrichment_status", "") or "").upper()
        if ai_status == "COMPLETED":
            if ai_rows.empty:
                ai_panel = dbc.Alert("AI summary is completed, but no enriched check rows were found.", color="warning")
            else:
                first = ai_rows.iloc[0]
                ai_summary = str(first.get("ai_summary", ""))
                ai_action = str(first.get("ai_recommended_action", ""))
                ai_category = str(first.get("ai_failure_category", ""))
                ai_confidence = first.get("ai_confidence_score")
                try:
                    conf_pct = f"{float(ai_confidence):.0%}"
                except (TypeError, ValueError):
                    conf_pct = "N/A"

                ai_panel = dbc.Container(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        dbc.Badge(
                                            ai_category or "N/A",
                                            color=STATUS_COLOR.get(status, "secondary"),
                                            className="me-2 mb-2 fs-6",
                                        ),
                                        dbc.Badge(
                                            f"Confidence: {conf_pct}",
                                            color="secondary",
                                            className="mb-2 fs-6",
                                        ),
                                    ]
                                )
                            ]
                        ),
                        dbc.Row(
                            [
                                dbc.Col(
                                    [
                                        html.H6("AI Summary", className="text-info mt-2"),
                                        html.P(ai_summary, className="border-start border-info ps-3"),
                                    ],
                                    md=6,
                                ),
                                dbc.Col(
                                    [
                                        html.H6("Recommended Action", className="text-success mt-2"),
                                        html.P(ai_action or "No specific action.", className="border-start border-success ps-3"),
                                    ],
                                    md=6,
                                ),
                            ]
                        ),
                    ],
                    fluid=True,
                )
        elif ai_status == "FAILED":
            first_error = _load_ai_failure_message(run_id)
            ai_panel = html.Div(
                [
                    dbc.Alert(f"AI summary failed: {first_error}", color="danger", className="mb-2"),
                    dbc.Button("Retry AI summary", id="retry-ai-summary-btn", color="warning", size="sm", n_clicks=0),
                ]
            )
        elif ai_status in {"PENDING", "RUNNING"}:
            ai_panel = dbc.Alert("AI summary is being generated…", color="info")
        else:
            ai_panel = dbc.Alert(
                "No AI enrichment for this run. AI triggers when 2+ checks fail with 1+ CRITICAL.",
                color="info",
            )

        store_data = {
            "validation_run_id": run_id,
            "table_name": table,
            "fully_qualified_name": row.get("fully_qualified_name", ""),
            "business_date": business_date,
            "overall_status": status,
            "total_checks_run": row.get("total_checks_run", 0),
            "total_checks_passed": row.get("total_checks_passed", 0),
            "total_checks_warned": row.get("total_checks_warned", 0),
            "total_checks_critical": row.get("total_checks_critical", 0),
            "ai_enrichment_status": row.get("ai_enrichment_status", ""),
        }
        btn_style = visible if alerted == "YES" else hidden
        detail_content = html.Div([schema_notice, detail_table]) if schema_notice is not None else detail_table
        return header, detail_content, ai_panel, btn_style, store_data
    except Exception as exc:
        logger.error("Failed to load check details: %s", exc)
        return header, error_alert(str(exc)), html.Div(), hidden, None


@callback(
    Output("a1-alert-modal", "is_open"),
    Output("a1-alert-modal-title", "children"),
    Output("a1-alert-modal-body", "children"),
    Input("a1-preview-btn", "n_clicks"),
    Input("a1-alert-modal-close-btn", "n_clicks"),
    State("a1-alert-store", "data"),
    State("a1-alert-modal", "is_open"),
    prevent_initial_call=True,
)
def toggle_a1_modal(_open_clicks, _close_clicks, store_data, _is_open):
    triggered = ctx.triggered_id
    if triggered == "a1-alert-modal-close-btn":
        return False, "", []
    if triggered == "a1-preview-btn" and store_data:
        run_id = store_data.get("validation_run_id", "")
        status = store_data.get("overall_status", "")
        table = store_data.get("table_name", "")
        business_date = store_data.get("business_date", "")
        emoji = STATUS_EMOJI.get(status, "⚪")

        failed_checks = []
        ai_summary = ai_action = ai_category = None
        ai_confidence = None
        try:
            df = execute_query(*get_validation_results_for_run(
                run_id, store_data.get("fully_qualified_name")
            ))
            if not df.empty:
                for _, r in df.iterrows():
                    if r.get("check_status") in ("CRITICAL", "WARNING"):
                        check_type = canonical_check_name(r.get("check_type"))
                        failed_checks.append(
                            {
                                "check_type": _check_type_label(check_type),
                                "column_name": _display_column_name(r.get("column_name")),
                                "check_status": str(r.get("check_status", "")),
                                "observed_value": r.get("observed_value"),
                                "deviation_pct": r.get("deviation_pct"),
                                "threshold_warning": r.get("threshold_warning"),
                                "threshold_critical": r.get("threshold_critical"),
                            }
                        )
                ai_rows = df[df["ai_summary"].notna() & (df["ai_summary"] != "")]
                if not ai_rows.empty:
                    first = ai_rows.iloc[0]
                    ai_summary = str(first.get("ai_summary", ""))
                    ai_action = str(first.get("ai_recommended_action", ""))
                    ai_category = str(first.get("ai_failure_category", ""))
                    ai_confidence = first.get("ai_confidence_score")
        except Exception as exc:
            logger.error("A1 modal load error: %s", exc)

        title = f"{emoji} {status}: {table} — {business_date}"
        body = build_alert_card_body(
            agent_name="Validation Agent — Raw Ingestion Validation",
            table_name=table,
            fqn=store_data.get("fully_qualified_name", ""),
            business_date=business_date,
            status=status,
            checks_run=int(store_data.get("total_checks_run", 0)),
            checks_passed=int(store_data.get("total_checks_passed", 0)),
            checks_warned=int(store_data.get("total_checks_warned", 0)),
            checks_critical=int(store_data.get("total_checks_critical", 0)),
            failed_checks=failed_checks,
            ai_summary=ai_summary,
            ai_action=ai_action,
            ai_category=ai_category,
            ai_confidence=float(ai_confidence) if ai_confidence else None,
            run_id=run_id,
        )
        return True, title, body
    return False, "", []
