#!/usr/bin/env python3
from __future__ import annotations

import argparse
import configparser
import json
import os
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

import requests


def _load_auth(profile: str) -> Tuple[str, str]:
    host = (os.environ.get("DATABRICKS_HOST") or "").strip()
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if host and token:
        return host.rstrip("/"), token

    cfg = Path.home() / ".databrickscfg"
    if not cfg.exists():
        raise RuntimeError("Missing Databricks auth: set DATABRICKS_HOST/TOKEN or create ~/.databrickscfg.")

    parser = configparser.ConfigParser()
    parser.read(cfg)
    if profile not in parser:
        raise RuntimeError(f"Databricks profile '{profile}' not found in {cfg}.")

    section = parser[profile]
    host = str(section.get("host", "")).strip().rstrip("/")
    token = str(section.get("token", "")).strip()
    if not host or not token:
        raise RuntimeError(f"Profile '{profile}' must contain host and token.")
    return host, token


def _headers(token: str) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def _load_json(path: Path) -> Dict:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a top-level JSON object.")
    return payload


def _extract_catalog_values(settings: Dict) -> Iterable[str]:
    params = settings.get("parameters") or []
    param_defaults = {}
    for param in params:
        if not isinstance(param, dict):
            continue
        name = str(param.get("name") or "").strip()
        if name:
            param_defaults[name] = str(param.get("default") or "").strip()

    def resolve_catalog(raw_value: object) -> str:
        text = str(raw_value or "").strip()
        if not text:
            return ""
        if text == "{{job.parameters.catalog}}":
            return str(param_defaults.get("catalog") or "").strip()
        return text

    if "catalog" in param_defaults:
        yield param_defaults["catalog"]

    for task in settings.get("tasks") or []:
        if not isinstance(task, dict):
            continue
        notebook_task = task.get("notebook_task") or {}
        base_parameters = notebook_task.get("base_parameters") or {}
        if "catalog" in base_parameters:
            yield resolve_catalog(base_parameters.get("catalog"))

        run_job_task = task.get("run_job_task") or {}
        job_parameters = run_job_task.get("job_parameters") or {}
        if "catalog" in job_parameters:
            yield resolve_catalog(job_parameters.get("catalog"))


def _resolve_placeholders(settings: Dict, host: str, token: str, notebook_root: str, notify_email: str) -> Dict:
    """
    Fills the placeholders of a job file, so no personal folder, e-mail or job id is committed:
      {{NOTEBOOK_ROOT}}   folder that holds agent1/, agent2/, ... (env NOTEBOOK_ROOT or --notebook-root)
      {{NOTIFY_EMAIL}}    failure e-mail (env NOTIFY_EMAIL or --notify-email); without it the e-mail block is removed
      "@job-name"         as a run_job_task job_id: the id of the existing job with that name (apply that job first)
    """
    root = (notebook_root or "").rstrip("/")

    def walk(node):
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        if isinstance(node, str):
            if "{{NOTEBOOK_ROOT}}" in node:
                if not root:
                    raise RuntimeError("Set NOTEBOOK_ROOT (or --notebook-root): the job files use {{NOTEBOOK_ROOT}}.")
                node = node.replace("{{NOTEBOOK_ROOT}}", root)
            if node.startswith("@"):
                job_id = _find_job_by_name(host, token, node[1:])
                if job_id is None:
                    raise RuntimeError(f"Job '{node[1:]}' does not exist yet: apply it first.")
                return job_id
        return node

    resolved = walk(settings)
    emails = (resolved.get("email_notifications") or {})
    if emails:
        if notify_email:
            for key, value in emails.items():
                if isinstance(value, list):
                    emails[key] = [notify_email if v == "{{NOTIFY_EMAIL}}" else v for v in value]
        else:
            resolved.pop("email_notifications", None)
    return resolved


def _validate_non_prd_catalog(settings: Dict, path: Path) -> None:
    for catalog in _extract_catalog_values(settings):
        if str(catalog or "").lower().endswith("_prd"):
            raise ValueError(f"{path} is not allowed: task catalog resolves to production catalog '{catalog}'.")


def _find_job_by_name(host: str, token: str, name: str) -> Optional[int]:
    offset = 0
    matches = []
    while True:
        resp = requests.get(
            f"{host}/api/2.1/jobs/list",
            headers=_headers(token),
            params={"name": name, "limit": 100, "offset": offset},
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        jobs = payload.get("jobs") or []
        for job in jobs:
            settings = job.get("settings") or {}
            if str(settings.get("name") or "").strip() != name:
                continue
            job_id = job.get("job_id")
            if isinstance(job_id, int):
                matches.append(job_id)
            elif str(job_id).isdigit():
                matches.append(int(job_id))
        if not payload.get("has_more"):
            break
        offset += len(jobs) if jobs else 100

    unique = sorted(set(matches))
    if len(unique) > 1:
        raise RuntimeError(f"Multiple jobs found with name '{name}': {unique}")
    return unique[0] if unique else None


def _describe_schedule(settings: Dict) -> str:
    schedule = settings.get("schedule") or {}
    cron = str(schedule.get("quartz_cron_expression") or "").strip() or "N/A"
    tz = str(schedule.get("timezone_id") or "").strip() or "N/A"
    pause = str(schedule.get("pause_status") or "").strip() or "N/A"
    return f"cron={cron}, timezone={tz}, pause_status={pause}"


def apply_job_file(host: str, token: str, path: Path, notebook_root: str = "", notify_email: str = "") -> Tuple[int, str]:
    settings = _resolve_placeholders(_load_json(path), host, token, notebook_root, notify_email)
    name = str(settings.get("name") or "").strip()
    if not name:
        raise ValueError(f"{path} must include a non-empty job name.")
    _validate_non_prd_catalog(settings, path)

    existing_job_id = _find_job_by_name(host, token, name)
    if existing_job_id is None:
        resp = requests.post(
            f"{host}/api/2.1/jobs/create",
            headers=_headers(token),
            json=settings,
            timeout=30,
        )
        resp.raise_for_status()
        job_id = int((resp.json() or {}).get("job_id"))
        action = "create"
    else:
        resp = requests.post(
            f"{host}/api/2.1/jobs/reset",
            headers=_headers(token),
            json={"job_id": int(existing_job_id), "new_settings": settings},
            timeout=30,
        )
        resp.raise_for_status()
        job_id = int(existing_job_id)
        action = "reset"

    get_resp = requests.get(
        f"{host}/api/2.1/jobs/get",
        headers=_headers(token),
        params={"job_id": int(job_id)},
        timeout=30,
    )
    get_resp.raise_for_status()
    final_settings = ((get_resp.json() or {}).get("settings") or {})
    return job_id, f"{action}; {_describe_schedule(final_settings)}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or reset Databricks jobs from JSON files.")
    parser.add_argument("job_files", nargs="+", help="Path(s) to job JSON files.")
    parser.add_argument(
        "--profile",
        default=(os.environ.get("DATABRICKS_CONFIG_PROFILE") or "dbxws-gbx0-dev"),
        help="Databricks profile in ~/.databrickscfg (used when DATABRICKS_HOST/TOKEN are not set).",
    )
    parser.add_argument("--notebook-root", default=(os.environ.get("NOTEBOOK_ROOT") or ""),
                        help="Workspace folder that holds agent1/, agent2/, ... (fills {{NOTEBOOK_ROOT}}).")
    parser.add_argument("--notify-email", default=(os.environ.get("NOTIFY_EMAIL") or ""),
                        help="Failure e-mail (fills {{NOTIFY_EMAIL}}); without it no e-mail is set.")
    args = parser.parse_args()

    host, token = _load_auth(str(args.profile))
    for raw in args.job_files:
        path = Path(raw).resolve()
        if not path.exists():
            raise FileNotFoundError(path)
        job_id, info = apply_job_file(host, token, path, args.notebook_root, args.notify_email)
        print(f"{path.name}: job_id={job_id}; {info}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

