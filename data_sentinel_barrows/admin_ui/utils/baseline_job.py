from __future__ import annotations

import os
from typing import Optional, Tuple

import requests

DEFAULT_BASELINE_JOB_NAME = "agent1-baseline-computation"
DEFAULT_VALIDATION_JOB_NAME = "agent1-validation"
DEFAULT_VALIDATION_RANGE_JOB_NAME = "agent1-validation-range"


def resolve_job_id(
    host: str,
    token: str,
    env_id_var: str,
    env_name_var: str,
    default_name: str,
) -> Tuple[Optional[int], str]:
    job_id_raw = (os.environ.get(env_id_var) or "").strip()
    if job_id_raw:
        if not job_id_raw.isdigit():
            return None, f"{env_id_var} must be a numeric Databricks job ID."
        return int(job_id_raw), env_id_var

    job_name = (os.environ.get(env_name_var) or default_name).strip()
    if not job_name:
        return None, f"{env_id_var} is not configured and {env_name_var} is empty."

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    matched_job_ids = []
    offset = 0
    page_size = 100

    while True:
        resp = requests.get(
            f"{host}/api/2.1/jobs/list",
            headers=headers,
            params={"limit": page_size, "offset": offset, "name": job_name},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        jobs = payload.get("jobs") or []

        for job in jobs:
            settings = job.get("settings") or {}
            if str(settings.get("name") or "").strip() != job_name:
                continue
            job_id = job.get("job_id")
            if job_id is None:
                continue
            if isinstance(job_id, int):
                matched_job_ids.append(job_id)
            elif str(job_id).isdigit():
                matched_job_ids.append(int(job_id))

        if not payload.get("has_more"):
            break

        offset += len(jobs) if jobs else page_size
        if offset >= 1000:
            break

    unique_job_ids = sorted(set(matched_job_ids))
    if not unique_job_ids:
        return None, (
            f"Job not found: no Databricks job named '{job_name}'. "
            f"Create it and set {env_id_var} or {env_name_var}."
        )
    if len(unique_job_ids) > 1:
        return None, (
            f"Multiple Databricks jobs named '{job_name}' were found "
            f"({', '.join(str(x) for x in unique_job_ids)}). Set {env_id_var} explicitly."
        )
    return unique_job_ids[0], f"{env_name_var}={job_name}"


def resolve_baseline_job_id(host: str, token: str) -> Tuple[Optional[int], str]:
    baseline_job_name = (
        os.environ.get("BASELINE_JOB_NAME") or DEFAULT_BASELINE_JOB_NAME
    ).strip() or DEFAULT_BASELINE_JOB_NAME
    job_id, source = resolve_job_id(
        host=host,
        token=token,
        env_id_var="BASELINE_JOB_ID",
        env_name_var="BASELINE_JOB_NAME",
        default_name=DEFAULT_BASELINE_JOB_NAME,
    )
    if job_id is None and "Job not found:" in source:
        return None, (
            f"Baseline job not found: no Databricks job named '{baseline_job_name}'. "
            "Create it from jobs/agent1_baseline_job.json or set BASELINE_JOB_ID."
        )
    return job_id, source
