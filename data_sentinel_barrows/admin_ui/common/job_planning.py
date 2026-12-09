from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

SKIPPED_RUN_INSERT_SQL = """
INSERT INTO {catalog}.{schema}.uc1_validation_run_b (
  validation_run_id,
  fully_qualified_name,
  business_date,
  ingestion_timestamp,
  triggered_by,
  pipeline_run_id,
  validation_start_timestamp,
  validation_end_timestamp,
  validation_duration_seconds,
  overall_status,
  total_checks_run,
  total_checks_passed,
  total_checks_warned,
  total_checks_critical,
  total_checks_errored,
  ai_enrichment_status,
  ai_enrichment_timestamp,
  alert_sent,
  alert_sent_timestamp,
  alert_channel,
  created_timestamp,
  created_by,
  run_type,
  trigger_source,
  status_reason,
  job_id,
  job_run_id,
  parent_job_id,
  parent_job_run_id
)
SELECT
  uuid(),
  :fqn,
  to_date(:business_date),
  current_timestamp(),
  :triggered_by,
  NULL,
  current_timestamp(),
  current_timestamp(),
  0,
  'SKIPPED',
  0,
  0,
  0,
  0,
  0,
  NULL,
  NULL,
  FALSE,
  NULL,
  NULL,
  current_timestamp(),
  'agent1_daily_validation_ensure_baselines',
  :run_type,
  :trigger_source,
  :status_reason,
  CAST(:job_id AS BIGINT),
  CAST(:job_run_id AS BIGINT),
  CAST(:parent_job_id AS BIGINT),
  CAST(:parent_job_run_id AS BIGINT)
"""


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value) if value is not None else default
    except Exception:
        return default


def plan_dates_for_table(
    *,
    today_local: date,
    validation_lag_days: int,
    existing_dates: Iterable[date],
    business_date: str = "",
    start_date: str = "",
    end_date: str = "",
    skip_validated: bool = True,
) -> Tuple[List[date], List[Dict[str, str]]]:
    if business_date:
        return [date.fromisoformat(str(business_date)[:10])], []

    if start_date and end_date:
        start_dt = date.fromisoformat(str(start_date)[:10])
        end_dt = date.fromisoformat(str(end_date)[:10])
        if start_dt > end_dt:
            raise ValueError("start_date must be on or before end_date.")
        if (end_dt - start_dt).days + 1 > 62:
            raise ValueError("Manual date range cannot exceed 62 days.")
        dates = [start_dt + timedelta(days=i) for i in range((end_dt - start_dt).days + 1)]
    else:
        lag = max(0, _safe_int(validation_lag_days, 1))
        target = today_local - timedelta(days=lag)
        dates = [target]

    existing = set()
    for existing_dt in (existing_dates or []):
        if isinstance(existing_dt, date):
            existing.add(existing_dt)
        else:
            existing.add(date.fromisoformat(str(existing_dt)[:10]))

    planned: List[date] = []
    skipped: List[Dict[str, str]] = []
    for dt in dates:
        if skip_validated and dt in existing:
            skipped.append({"date": dt.isoformat(), "reason": "already validated"})
            continue
        planned.append(dt)

    planned_sorted = sorted(planned)
    skipped_sorted = sorted(skipped, key=lambda item: item["date"])
    return planned_sorted, skipped_sorted


def build_skipped_run_row(
    skipped_dates: List[Dict[str, str]],
    *,
    business_date: str = "",
    today_local: Optional[date] = None,
) -> Dict[str, str]:
    target_dates = sorted(
        str(item.get("date") or "")
        for item in (skipped_dates or [])
        if str(item.get("date") or "")
    )
    fallback = str(business_date or "").strip()[:10] or (today_local or date.today()).isoformat()
    business_day = target_dates[-1] if target_dates else fallback
    status_reason = f"Skipped: {business_day} already validated"
    return {
        "business_date": business_day,
        "triggered_by": "",
        "status_reason": status_reason,
    }
