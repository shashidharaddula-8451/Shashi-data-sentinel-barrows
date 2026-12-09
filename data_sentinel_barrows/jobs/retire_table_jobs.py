#!/usr/bin/env python3
"""List (and optionally delete) the per-table validation jobs that the single
``agent1-validation`` job replaces.

These are the jobs the app used to create for every onboarded table
(``data-sentinel-validate-<table>``). They are recognised by their tags
``data_sentinel=true`` and ``type=table_validation``.

Dry run by default: nothing is deleted unless ``--delete`` is passed.

    python jobs/retire_table_jobs.py --profile dbxws-gbx0-dev           # list only
    python jobs/retire_table_jobs.py --profile dbxws-gbx0-dev --delete  # delete them

Run order for the switch-over: deploy the app, apply jobs/agent1_validation_job.json
(see jobs/README.md), then delete the per-table jobs so each table is validated once.
"""
from __future__ import annotations

import argparse
from typing import Any, Dict, Iterable, List

import requests

from apply_jobs import _headers, _load_auth


def is_table_validation_job(job: Dict[str, Any]) -> bool:
    tags = ((job.get("settings") or {}).get("tags")) or {}
    return str(tags.get("data_sentinel", "")).lower() == "true" and tags.get("type") == "table_validation"


def table_validation_jobs(jobs: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [job for job in jobs if is_table_validation_job(job)]


def list_jobs(host: str, token: str) -> List[Dict[str, Any]]:
    jobs: List[Dict[str, Any]] = []
    page_token = ""
    while True:
        params = {"limit": 25, "expand_tasks": "false"}
        if page_token:
            params["page_token"] = page_token
        resp = requests.get(f"{host}/api/2.1/jobs/list", headers=_headers(token), params=params, timeout=60)
        resp.raise_for_status()
        payload = resp.json() or {}
        jobs.extend(payload.get("jobs") or [])
        page_token = payload.get("next_page_token") or ""
        if not page_token:
            return jobs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="DEFAULT", help="~/.databrickscfg profile (needs host and token)")
    parser.add_argument("--delete", action="store_true", help="delete the listed jobs (default: list only)")
    args = parser.parse_args()

    host, token = _load_auth(args.profile)
    targets = table_validation_jobs(list_jobs(host, token))
    if not targets:
        print("No per-table validation jobs found.")
        return 0
    for job in targets:
        settings = job.get("settings") or {}
        print(f"{job['job_id']}\t{settings.get('name')}\t{(settings.get('tags') or {}).get('fqn', '')}")
    if not args.delete:
        print(f"\n{len(targets)} job(s) found. Re-run with --delete to remove them.")
        return 0
    for job in targets:
        resp = requests.post(f"{host}/api/2.1/jobs/delete", headers=_headers(token), json={"job_id": job["job_id"]}, timeout=60)
        resp.raise_for_status()
        print(f"deleted {job['job_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
