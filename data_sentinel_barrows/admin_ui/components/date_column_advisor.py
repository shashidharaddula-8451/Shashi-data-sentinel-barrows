"""Read-only, bounded date profiling for Step 1 of onboarding."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import math
from numbers import Real
import os
import re
import threading
import time
from typing import Callable, Optional
import uuid
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from config.settings import TARGET_CATALOG, TARGET_SCHEMA
from db.connection import execute_write, get_connection, validate_identifier

logger = logging.getLogger(__name__)
NO_DATE = "__NONE__"
DEFAULT_TIMEZONE = "Asia/Kolkata"
CACHE_TABLE = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_date_column_profile_b"
CACHE_SECONDS = 7 * 86400
# Bump whenever the advice content or wording changes: cached advice (memory and the
# uc1_date_column_profile_b table) from other versions is ignored and re-profiled.
_ADVICE_VERSION = 4
_LLM_ENDPOINT_NAME = "databricks-gpt-oss-20b"
_LLM_TIMEOUT_SECONDS = 2.5
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="date-advice")
_LOCK = threading.RLock()
_CACHE: dict = {}
_JOBS: dict = {}
_GENERATIONS: dict = {}


def quote_column(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def normalize_type(dtype: str) -> str:
    return dtype.upper().split("(")[0].strip()


def native(dtype: str) -> bool:
    return dtype == "DATE" or dtype.startswith("TIMESTAMP")


def end_marker(name: str, names) -> bool:
    low = name.lower()
    return (
        low in {"__end_at", "__ds_end_at", "valid_to", "effective_to", "end_date"}
        or low.startswith(("expiry", "expires_"))
        or low.endswith(("_end_at", "valid_to", "effective_to"))
        or (low.endswith("_to") and low[:-3] + "_from" in {n.lower() for n in names})
    )


def date_name(name: str) -> bool:
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
    return bool(re.search(
        r"(^|_)(date|dt|day|time|ts|timestamp|start|end|created|updated|modified|"
        r"ingest|ingested|load|loaded|birth|dob|expiry|expires|valid|effective|"
        r"termination|until)(_|$)", words
    ))


def _is_scd2_table(columns: dict[str, str]) -> bool:
    lowered = {str(n).lower() for n in columns}
    return "__start_at" in lowered and "__end_at" in lowered


def _is_business_date_candidate(candidate: dict) -> bool:
    name = str(candidate.get("name") or "")
    dtype = str(candidate.get("dtype") or "")
    mode = str(candidate.get("parse_mode") or "")
    low = name.lower()
    return (
        dtype == "DATE"
        or mode == "iso_date"
        or low == "date"
        or low.endswith(("_date", "_dt"))
    )


def _json_safe(value):
    if value is None:
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Real):
        return int(value) if int(value) == value else float(value)
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    return value


@dataclass
class Metadata:
    columns: dict[str, str]
    partitions: list[str] = field(default_factory=list)
    clustering: list[str] = field(default_factory=list)
    size: Optional[int] = None
    rows: Optional[int] = None
    is_view: bool = False
    source: str = ""
    format: str = ""

    @property
    def end_column(self) -> Optional[str]:
        return next((n for n in self.columns if n.lower() == "__end_at"), None)


def candidates_for(meta: Metadata, saved: Optional[str] = None) -> list[dict]:
    candidates = []
    preferred = set(meta.partitions + meta.clustering)
    for name, raw_type in meta.columns.items():
        dtype = normalize_type(raw_type)
        if native(dtype) or (
            dtype in {"STRING", "INT", "INTEGER", "BIGINT", "LONG"}
            and (name in preferred or date_name(name))
        ):
            candidates.append({
                "name": name, "dtype": dtype, "tag": dtype,
                "partition": name in meta.partitions,
                "clustering": name in meta.clustering,
                "excluded": "replaced-row end marker" if end_marker(name, meta.columns) else "",
            })
    # Limit the work, not the dropdown: preserve its original schema order.
    eligible = [c for c in candidates if not c["excluded"]]
    chosen = sorted(eligible, key=lambda c: (
        not (c["partition"] or c["clustering"]), not native(c["dtype"])
    ))[:15]
    selected = {c["name"] for c in chosen}
    for c in candidates:
        c["profiled"] = c["name"] in selected
    if saved and saved != NO_DATE and saved not in {c["name"] for c in candidates}:
        dtype = normalize_type(meta.columns.get(saved, "STRING"))
        candidates.append({"name": saved, "dtype": dtype, "tag": dtype, "profiled": False})
    return candidates


def metadata_pick(candidates: list[dict], has_end: bool) -> str:
    pool = [c for c in candidates if c.get("profiled") and not c.get("excluded")]
    for predicate in (
        lambda c: c.get("partition") or c.get("clustering"),
        lambda c: has_end and c["name"].lower() == "__start_at",
        lambda c: c["dtype"] == "DATE" and (
            "date" in c["name"].lower() or c["name"].lower().endswith("_dt")
        ),
        lambda c: c["dtype"].startswith("TIMESTAMP") and (
            c["name"].lower().endswith(("_at", "_ts")) or "time" in c["name"].lower()
        ),
        lambda c: True,
    ):
        match = next((c["name"] for c in pool if predicate(c)), None)
        if match:
            return match
    return NO_DATE


def _parse_sample(value, mode: str):
    if isinstance(value, Real) and math.isfinite(value) and value == int(value):
        value = int(value)
    text = str(value).strip()
    if mode == "yyyymmdd":
        if not re.fullmatch(r"\d{8}", text):
            raise ValueError("Not a compact date")
        return datetime.strptime(text, "%Y%m%d")
    if mode in {"epoch_seconds", "epoch_millis"}:
        digits = 10 if mode == "epoch_seconds" else 13
        if not re.fullmatch(rf"-?\d{{{digits}}}", text):
            raise ValueError("Not an epoch timestamp")
        return datetime.fromtimestamp(int(text) / (1000 if digits == 13 else 1), timezone.utc)
    if mode == "iso_date":
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            raise ValueError("Not an ISO date")
        return date.fromisoformat(text)
    if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", text):
        raise ValueError("Not an ISO timestamp")
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def detect_format(values) -> Optional[str]:
    values = [v for v in values if v is not None and not pd.isna(v)]
    if not values:
        return None
    for mode in ("iso_date", "iso_timestamp", "yyyymmdd", "epoch_seconds", "epoch_millis"):
        parsed = 0
        for value in values:
            try:
                _parse_sample(value, mode)
                parsed += 1
            except (ValueError, OverflowError, OSError):
                continue
        if parsed / len(values) >= 0.9:
            return mode
    return None


def date_expression(candidate: dict) -> str:
    col = quote_column(candidate["name"])
    if native(candidate["dtype"]):
        return f"TRY_CAST({col} AS DATE)"
    text = f"TRIM(CAST({col} AS STRING))"
    return (
        "COALESCE("
        f"TRY_CAST({col} AS DATE), "
        f"CAST(TRY_CAST({col} AS TIMESTAMP) AS DATE), "
        f"CAST(TRY_TO_TIMESTAMP({text}, 'yyyyMMdd') AS DATE)"
        ")"
    )


def sample_percent(meta: Metadata) -> float:
    if (meta.size is not None and meta.size <= 2 * 1024**3) or (
        meta.rows is not None and meta.rows <= 20_000_000
    ):
        return 100.0
    rows = meta.rows or (meta.size / 200 if meta.size else None)
    return min(10.0, max(0.1, 100 * 5_000_000 / rows)) if rows else 10.0


@dataclass
class ReadPlan:
    source: str
    where: str
    percent: float
    partition_pruned: bool


def read_plan(fqn: str, meta: Metadata, candidates: list[dict], today: date,
              percent: Optional[float] = None, snapshot: Optional[str] = None) -> ReadPlan:
    del snapshot
    source = validate_identifier(meta.source or fqn)
    partition = next((c for c in candidates if c.get("partition") and not c.get("excluded")), None)
    predicates = [f"{quote_column(meta.end_column)} IS NULL"] if meta.end_column else []
    if partition:
        start = today - timedelta(days=60)
        col = quote_column(partition["name"])
        mode = partition.get("parse_mode")
        if native(partition["dtype"]):
            bound = f"DATE '{start.isoformat()}'"
        elif mode == "yyyymmdd":
            bound = literal(start.strftime("%Y%m%d")) if partition["dtype"] == "STRING" else start.strftime("%Y%m%d")
        elif mode == "iso_date":
            bound = literal(start.isoformat())
        else:
            # Unsupported raw partition encodings cannot be safely pruned.
            partition = None
        if partition:
            predicates.append(f"{col} >= {bound}")
    p = 100.0 if meta.is_view else (
        percent if percent is not None else 100.0 if partition else sample_percent(meta)
    )
    if p < 100:
        source += f" TABLESAMPLE ({p:.6f} PERCENT) REPEATABLE (1729)"
    return ReadPlan(source, " AND ".join(predicates) or "TRUE", p, bool(partition))


def aggregate_sql(plan: ReadPlan, candidates: list[dict], today: date) -> str:
    start = (today - timedelta(days=60)).isoformat()
    end = today.isoformat()
    parsed = ", ".join(f"{date_expression(c)} AS d{i}" for i, c in enumerate(candidates))
    stack = ", ".join(f"{literal(c['name'])}, d{i}" for i, c in enumerate(candidates))
    recent = f"day >= DATE '{start}' AND day < DATE '{end}'"
    return f"""
        WITH parsed AS (
            SELECT {parsed} FROM {plan.source} WHERE {plan.where}
        ), long_dates AS (
            SELECT candidate, day FROM parsed
            LATERAL VIEW STACK({len(candidates)}, {stack}) dates AS candidate, day
        ), daily AS (
            SELECT candidate, day, COUNT(*) AS row_count
            FROM long_dates GROUP BY candidate, day
        ), calendar_counts AS (
            SELECT *,
                SUM(row_count) OVER (PARTITION BY candidate, DAYOFWEEK(day)) AS weekday_rows,
                SUM(row_count) OVER (PARTITION BY candidate, DAYOFMONTH(day)) AS monthday_rows
            FROM daily
        )
        SELECT candidate,
            COUNT_IF({recent}) AS days_with_rows,
            COALESCE(PERCENTILE(CASE WHEN {recent} THEN row_count END, 0.5), 0)
                * {100 / plan.percent} AS rows_per_day,
            100.0 * SUM(CASE WHEN day IS NULL THEN row_count ELSE 0 END) / SUM(row_count) AS null_pct,
            100.0 * SUM(CASE WHEN day > DATE '{end}' THEN row_count ELSE 0 END) / SUM(row_count) AS future_pct,
            COUNT(day) AS distinct_days_all,
            100.0 * MAX(CASE WHEN day IS NOT NULL THEN weekday_rows ELSE 0 END) / SUM(row_count) AS weekday_pct,
            MAX_BY(DAYOFWEEK(day), CASE WHEN day IS NOT NULL THEN weekday_rows ELSE -1 END) AS weekday,
            100.0 * MAX(CASE WHEN day IS NOT NULL THEN monthday_rows ELSE 0 END) / SUM(row_count) AS monthday_pct,
            MAX_BY(DAYOFMONTH(day), CASE WHEN day IS NOT NULL THEN monthday_rows ELSE -1 END) AS monthday,
            MIN(day) AS min_date, MAX(day) AS max_date
        FROM calendar_counts GROUP BY candidate
    """


def exclusion(candidate: dict, stats: dict) -> str:
    reasons = [candidate["excluded"]] if candidate.get("excluded") else []
    if stats.get("null_pct", 0) > 90:
        reasons.append("not a date column")
    elif stats.get("null_pct", 0) > 50:
        reasons.append(f"{stats['null_pct']:.1f}% empty or not parseable")
    low = candidate["name"].lower()
    non_activity = (
        low.startswith(("birth", "expir", "termination", "contract_end"))
        or low in {"dob", "valid_to", "effective_to"} or low.endswith("_until")
    )
    if non_activity and stats.get("days_with_rows", 0) < 20:
        reasons.append("not an activity date")
    return "; ".join(reasons)


# A partition / clustering date column wins when it has rows on at least this share of the
# days that the best-covered column has (and passes the usability test).
PARTITION_PREFERENCE_RATIO = 0.8


TIE_BREAKERS = (
    "Ties are broken by: the table's partition or clustering column, then a real DATE type "
    "over a timestamp or text, then fewer empty values, then __START_AT."
)


def is_usable(stats: dict) -> bool:
    """Enough data to split a table into days: 5+ days (weekly/monthly: any) and few future dates."""
    if _stat(stats, "future_pct") > HARD_FUTURE_PCT:
        return False
    days = int(_stat(stats, "days_with_rows"))
    return days >= HARD_MIN_DAYS or (days > 0 and (stats.get("grain") or grain(stats)) in {"WEEKLY", "MONTHLY"})


def rank_candidates(candidates: list[dict], profiles: dict) -> list[str]:
    pool = [c for c in candidates if c["name"] in profiles and not exclusion(c, profiles[c["name"]])]
    pool.sort(key=lambda c: (
        -profiles[c["name"]]["days_with_rows"], -profiles[c["name"]]["rows_per_day"], c["name"].lower()
    ))
    ranked = []
    # Anchor each tie group to its best coverage/volume, avoiding non-transitive comparators.
    while pool:
        best = profiles[pool[0]["name"]]
        tied = [c for c in pool if (
            abs(profiles[c["name"]]["days_with_rows"] - best["days_with_rows"]) <= 1
            and abs(profiles[c["name"]]["rows_per_day"] - best["rows_per_day"])
            <= 0.1 * max(best["rows_per_day"], profiles[c["name"]]["rows_per_day"])
        )]
        tied.sort(key=lambda c: (
            not (c.get("partition") or c.get("clustering")),
            0 if c["dtype"] == "DATE" else 1 if native(c["dtype"]) else 2,
            profiles[c["name"]]["null_pct"], c["name"].lower() != "__start_at", c["name"].lower(), c["name"]
        ))
        ranked.extend(c["name"] for c in tied)
        names = {c["name"] for c in tied}
        pool = [c for c in pool if c["name"] not in names]
    # The table's own partition / clustering date column is the proper date axis: put the best
    # one first when it is usable and covers nearly as many days as the best-covered column.
    best_days = max((profiles[n]["days_with_rows"] for n in ranked), default=0)
    by_name = {c["name"]: c for c in candidates}
    for name in ranked:
        cand = by_name[name]
        if (cand.get("partition") or cand.get("clustering")) and is_usable(profiles[name]) \
                and profiles[name]["days_with_rows"] >= PARTITION_PREFERENCE_RATIO * best_days:
            ranked.remove(name)
            ranked.insert(0, name)
            break
    return ranked


def grain(stats: dict) -> str:
    if stats.get("weekday_pct", 0) >= 90:
        return "WEEKLY"
    if stats.get("monthday_pct", 0) >= 90:
        return "MONTHLY"
    return "IRREGULAR" if stats["days_with_rows"] < 20 else "DAILY"


def periodic_warning(stats: dict) -> str:
    if stats.get("grain") == "WEEKLY":
        weekday = int(stats["weekday"])
        frequency = "weekly on " + ("Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays")[weekday - 1]
    elif stats.get("grain") == "MONTHLY":
        day = int(stats["monthday"])
        suffix = "th" if 10 <= day % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
        frequency = f"monthly on the {day}{suffix}"
    else:
        return ""
    return f"This table gets data {frequency}; a daily schedule will find no new data on most days."


def make_advice(candidates: list[dict], profiles: dict, meta: Metadata, plan: ReadPlan,
                equal_pct: Optional[float] = None) -> dict:
    ranked = rank_candidates(candidates, profiles)
    columns = {}
    for c in candidates:
        stats = dict(profiles.get(c["name"], {}))
        why = exclusion(c, stats)
        if stats:
            stats["grain"] = grain(stats)
        columns[c["name"]] = {**stats, "excluded": why, "why": why, "verdict": "NOT_RECOMMENDED" if why else "ACCEPTABLE"}
    usable = [n for n in ranked if is_usable(columns[n])]
    pick = usable[0] if usable else NO_DATE
    if equal_pct is not None and equal_pct >= 99 and len(ranked) >= 2:
        columns[ranked[1]]["why"] = f"same values as {ranked[0]}"
        columns[ranked[1]]["same_as"] = ranked[0]
    reason = "No usable date column has rows on at least five of the last 60 days. Use table-level checks only."
    if pick != NO_DATE:
        c = next(c for c in candidates if c["name"] == pick)
        days = int(_stat(columns[pick], "days_with_rows"))
        if c.get("partition"):
            reason = f"it is the table's partition column and has rows on {days} of the last 60 days"
        elif c.get("clustering"):
            reason = f"it is the table's clustering column and has rows on {days} of the last 60 days"
        elif meta.end_column and c["name"].lower() == "__start_at":
            reason = (f"__START_AT is when each row version became current (the SCD2 sequence value); "
                      f"it has rows on {days} of the last 60 days")
        else:
            reason = f"it has rows on {days} of the last 60 days, the most days with data"
        columns[pick]["why"] = reason
        columns[pick]["verdict"] = "RECOMMENDED"
    return mark_recommended({
        "recommended_column": pick, "columns": columns, "reason": reason,
        "profile": {"is_scd2": bool(meta.end_column), "profiles": {"ALL": profiles}},
        "sample_percent": plan.percent, "partition_pruned": plan.partition_pruned,
        "query_source": "full" if plan.percent == 100 else f"sample {plan.percent:g}%",
        "source": "rules",
        "confidence": "MEDIUM",
        "checking": False, "pending": False, "candidates": candidates,
        "warning": periodic_warning(columns.get(pick, {})),
    })


def tied_columns(advice: dict) -> list[str]:
    """Other columns that tie with the recommended one: usable, and level on the numbers
    (within 1 day with rows and 10% of rows per day). They are recommended equally."""
    rec = advice.get("recommended_column")
    columns = advice.get("columns") or {}
    top = columns.get(rec) or {}
    if not rec or rec == NO_DATE or "days_with_rows" not in top:
        return []
    d0, r0 = _stat(top, "days_with_rows"), _stat(top, "rows_per_day")
    tied = []
    for name, stats in columns.items():
        if name == rec or "days_with_rows" not in stats or stats.get("excluded") or not is_usable(stats):
            continue
        d, r = _stat(stats, "days_with_rows"), _stat(stats, "rows_per_day")
        if abs(d - d0) <= 1 and abs(r - r0) <= 0.1 * max(r, r0):
            tied.append(name)
    return tied


def mark_recommended(advice: dict) -> dict:
    """Record the recommended column and every column tied with it."""
    advice["recommended_also"] = tied_columns(advice)
    chosen = {advice.get("recommended_column"), *advice["recommended_also"]}
    for name, stats in (advice.get("columns") or {}).items():
        if name in chosen:
            stats["verdict"] = "RECOMMENDED"
        elif stats.get("verdict") == "RECOMMENDED":  # the pick changed (e.g. AI step)
            stats["verdict"] = "NOT_RECOMMENDED" if stats.get("excluded") else "ACCEPTABLE"
    return advice


def dropdown_options(advice: dict) -> list[dict]:
    result = []
    for c in advice.get("candidates", []):
        name = c["name"]
        details = advice.get("columns", {}).get(name, {})
        reason = details.get("excluded") or c.get("excluded")
        future_pct = details.get("future_pct")
        label = f"{name}  ({c['tag']})"
        if reason:
            label += f"  \u2022 {reason}"
        elif isinstance(future_pct, Real) and float(future_pct) > 5:
            label += f"  \u2022 {float(future_pct):.1f}% future dates"
        elif details.get("same_as") and name not in (advice.get("recommended_also") or []):
            label += f"  \u2022 same numbers as {details['same_as']}"
        elif not c.get("profiled"):
            label += "  \u2022 not checked"
        if name == advice.get("recommended_column") or name in (advice.get("recommended_also") or []):
            label += "  \u2022 recommended"
        disabled = name.lower() == "__end_at"
        result.append({"label": label, "value": name, **({"disabled": True} if disabled else {})})
    result.append({
        "label": "\u2014 No date column (use full table)" + (
            "  \u2022 recommended" if advice.get("recommended_column") == NO_DATE else ""
        ),
        "value": NO_DATE,
    })
    return result


def explanation(advice: dict, selected: Optional[str] = None) -> str:
    if advice.get("checking"):
        return "Checking date columns…"
    name = selected or advice.get("recommended_column", NO_DATE)
    stats = advice.get("columns", {}).get(name, {})
    if name == NO_DATE or "days_with_rows" not in stats:
        return advice.get("reason", "No date column. Use table-level checks only.")
    text = (
        f"{name}: rows on {stats['days_with_rows']} of 60 days, "
        f"about {stats['rows_per_day']:,.0f} rows per day, {stats['null_pct']:.1f}% empty."
        f"\n{stats.get('why') or 'days with data'}"
    )
    warning = periodic_warning(stats)
    if warning:
        text += "\n" + warning
    if advice.get("profile", {}).get("is_scd2"):
        selected_name = str(selected or "")
        cand = next((c for c in advice.get("candidates", []) if c.get("name") == selected_name), None)
        if selected_name and cand and selected_name != advice.get("recommended_column") and _is_business_date_candidate(cand):
            text += ("\nBusiness date – this table keeps history, so only current rows count for a business date "
                     "(rows replaced by a newer version are not counted), and data for a day can keep arriving "
                     "for several days.")
    if advice.get("partition_pruned"):
        text += "\nMetrics, including distinct days and empty or future values, cover only the selected recent partitions."
    if advice.get("error"):
        text += "\n" + advice["error"]
    return text


# A column that is not the top pick is only called "Not recommended" for these hard
# problems (more than 50% empty is already caught by exclusion()).
HARD_FUTURE_PCT = 10.0
HARD_MIN_DAYS = 5


def _stat(stats: dict, key: str) -> float:
    try:
        return float(stats.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0


def _rows(n: float) -> str:
    n = int(round(n))
    return f"{n:,} row" if n == 1 else f"{n:,} rows"


def _stats_line(name: str, stats: dict) -> str:
    return (
        f"{name}: rows on {int(_stat(stats, 'days_with_rows'))} of the last 60 days, "
        f"about {_rows(_stat(stats, 'rows_per_day'))} per day, "
        f"{_stat(stats, 'null_pct'):.1f}% empty, {_stat(stats, 'future_pct'):.1f}% future dates."
    )


def hard_problems(stats: dict) -> list[str]:
    """Reasons a profiled column is clearly unsuitable as the date column."""
    problems = [str(stats["excluded"])] if stats.get("excluded") else []
    future = _stat(stats, "future_pct")
    if future > HARD_FUTURE_PCT:
        problems.append(f"{future:.1f}% of its dates are in the future (limit {HARD_FUTURE_PCT:g}%)")
    days = int(_stat(stats, "days_with_rows"))
    if days < HARD_MIN_DAYS and stats.get("grain") not in {"WEEKLY", "MONTHLY"}:
        problems.append(f"rows on only {days} of the last 60 days (at least {HARD_MIN_DAYS} needed)")
    return problems


def selected_column_detail(advice: dict, selected: str) -> dict:
    """Facts and reasons for a column the user picked that is not the top pick."""
    columns = advice.get("columns") or {}
    rec = str(advice.get("recommended_column") or NO_DATE)
    stats = columns.get(selected) or {}
    top = columns.get(rec) or {}
    profiled = "days_with_rows" in stats
    top_profiled = rec != NO_DATE and "days_with_rows" in top

    if profiled:
        problems = hard_problems(stats)
    else:
        problems = [str(stats["excluded"])] if stats.get("excluded") else []
    if str(stats.get("verdict") or "").upper() == "NOT_RECOMMENDED" and not problems:
        problems = [str(stats.get("why") or "it was ranked as unsuitable for this table")]

    facts = (
        _stats_line(selected, stats) if profiled
        else f"{selected}: no row counts were measured for this column, so it cannot be compared."
    )
    top_line = (
        _stats_line(f"Top pick {rec}", top) if top_profiled
        else "No date column is recommended for this table." if rec == NO_DATE
        else f"Top pick: {rec}."
    )

    comparison = ""
    if rec != NO_DATE and selected != rec and profiled and top_profiled:
        d, dt = int(_stat(stats, "days_with_rows")), int(_stat(top, "days_with_rows"))
        r, rt = _stat(stats, "rows_per_day"), _stat(top, "rows_per_day")
        cands = {c.get("name"): c for c in advice.get("candidates", [])}
        top_kind = "partition" if cands.get(rec, {}).get("partition") else (
            "clustering" if cands.get(rec, {}).get("clustering") else "")
        sel_is_key = bool(cands.get(selected, {}).get("partition") or cands.get(selected, {}).get("clustering"))
        if stats.get("same_as") == rec:
            tie_text = (
                f"{selected} has the same numbers as {rec} (days with rows, rows per day, "
                f"empty and future dates), so the numbers cannot tell them apart. "
            )
        elif abs(d - dt) <= 1 and abs(r - rt) <= 0.1 * max(r, rt):
            tie_text = (
                f"{selected} and {rec} are level on the numbers ({d} vs {dt} days, "
                f"about {r:,.0f} vs {rt:,.0f} rows per day). "
            )
        else:
            tie_text = ""
        if top_kind and not sel_is_key:
            comparison = tie_text + (
                f"{rec} ranks first because it is the table's {top_kind} column and has rows on enough of the "
                f"last 60 days ({dt} vs {d}), so the table's own {top_kind} column is preferred."
            )
        elif tie_text:
            comparison = tie_text + f"{rec} ranks first on the tie-breakers. {TIE_BREAKERS}"
        elif d < dt:
            comparison = f"{rec} ranks first because it has rows on more of the last 60 days ({dt} vs {d})."
        elif r < rt:
            comparison = f"{rec} ranks first because it has more rows per day ({rt:,.0f} vs {r:,.0f})."
        else:
            comparison = f"{rec} ranks first on the tie-breakers. {TIE_BREAKERS}"

    return {
        "status": "Not recommended" if problems else "Acceptable",
        "facts": facts,
        "problems": problems,
        "top_line": top_line,
        "comparison": comparison,
        "note": periodic_warning(stats) if profiled else "",
    }


def query_with_timeout(conn, sql: str, timeout: float, params=None) -> pd.DataFrame:
    expired = threading.Event()
    with conn.cursor() as cursor:
        def cancel():
            expired.set()
            try:
                cursor.cancel()
            except Exception:
                logger.exception("Could not cancel timed-out date advice statement")
        timer = threading.Timer(timeout, cancel)
        timer.daemon = True
        timer.start()
        try:
            cursor.execute(sql, params) if params else cursor.execute(sql)
            rows = cursor.fetchall()
            if expired.is_set():
                raise TimeoutError("Date profiling statement exceeded its time limit")
            return pd.DataFrame.from_records(rows, columns=[d[0] for d in cursor.description])
        except Exception as exc:
            if expired.is_set():
                raise TimeoutError("Date profiling statement exceeded its time limit") from exc
            raise
        finally:
            timer.cancel()
            timer.join()


def _split_fqn(fqn: str) -> tuple[str, str, str]:
    parts = str(fqn or "").split(".")
    if len(parts) != 3:
        raise ValueError(f"Expected fully qualified table name catalog.schema.table, got: {fqn!r}")
    return parts[0], parts[1], parts[2]


def _load_columns_from_describe_table(conn, fqn: str, timeout: float) -> dict[str, str]:
    df = query_with_timeout(conn, f"DESCRIBE TABLE {validate_identifier(fqn)}", timeout)
    columns = {}
    for row in df.itertuples(index=False, name=None):
        name = str(row[0] or "").strip()
        if not name or name.startswith("#"):
            break
        if name in {"_metadata", "_object_metadata"}:
            continue
        dtype = str(row[1] if len(row) > 1 else "").strip()
        columns[name] = dtype or "STRING"
    return columns


def _metadata_only_advice(candidates: list[dict], meta: Metadata, plan: ReadPlan,
                          reason: str, error: str = "") -> dict:
    pick = metadata_pick(candidates, bool(meta.end_column))
    columns = {}
    for cand in candidates:
        why = cand.get("excluded") or ""
        columns[cand["name"]] = {
            "excluded": why,
            "why": why,
            "verdict": "NOT_RECOMMENDED" if why else "ACCEPTABLE",
        }
    if pick != NO_DATE and pick in columns:
        columns[pick]["verdict"] = "RECOMMENDED"
        if not columns[pick]["why"]:
            columns[pick]["why"] = "metadata pick"
    return {
        "recommended_column": pick,
        "recommended_also": [],
        "columns": columns,
        "reason": reason,
        "profile": {"is_scd2": bool(meta.end_column), "profiles": {"ALL": {}}},
        "sample_percent": plan.percent,
        "partition_pruned": plan.partition_pruned,
        "source": "rules",
        "confidence": "MEDIUM",
        "confidence_line": "Medium confidence: data check did not complete.",
        "data_checked": False,
        "checking": False,
        "pending": False,
        "candidates": candidates,
        "warning": "",
        **({"error": error} if error else {}),
    }


def load_metadata(conn, fqn: str, resolve_view: bool = True) -> Metadata:
    catalog, schema, table = _split_fqn(fqn)
    columns = _load_columns_from_describe_table(conn, fqn, 10.0)
    meta = Metadata(columns=columns, source=fqn, is_view=False)
    view_definition = ""
    table_type = ""
    detail_row = {}
    detail_view = False
    try:
        detail = query_with_timeout(conn, f"DESCRIBE DETAIL {validate_identifier(fqn)}", 10.0)
        if not detail.empty:
            detail_row = dict(detail.iloc[0].to_dict())
            meta.partitions = list(detail_row.get("partitionColumns")) if detail_row.get("partitionColumns") is not None else []
            meta.clustering = list(detail_row.get("clusteringColumns")) if detail_row.get("clusteringColumns") is not None else []
            for key, attr in (("sizeInBytes", "size"), ("numRows", "rows")):
                value = detail_row.get(key)
                if value is not None and not pd.isna(value):
                    setattr(meta, attr, int(value))
            meta.format = str(detail_row.get("format", "")).lower()
            detected_type = str(detail_row.get("type") or detail_row.get("tableType") or "").upper()
            detail_view = "VIEW" in detected_type
    except Exception as exc:
        logger.warning("Could not read DESCRIBE DETAIL metadata for %s: %s", fqn, exc)

    if detail_view:
        try:
            tables_sql = f"""
                SELECT table_type
                FROM {validate_identifier(catalog)}.information_schema.tables
                WHERE table_schema = :table_schema AND table_name = :table_name
                LIMIT 1
            """
            info = query_with_timeout(conn, tables_sql, 10.0, {"table_schema": schema, "table_name": table})
            if not info.empty:
                table_type = str(info.iloc[0].get("table_type") or "").upper()
                meta.is_view = table_type == "VIEW"
            if table_type in {"VIEW", "MATERIALIZED_VIEW"}:
                views_sql = f"""
                    SELECT view_definition
                    FROM {validate_identifier(catalog)}.information_schema.views
                    WHERE table_schema = :table_schema AND table_name = :table_name
                    LIMIT 1
                """
                view_rows = query_with_timeout(conn, views_sql, 10.0, {"table_schema": schema, "table_name": table})
                if not view_rows.empty:
                    view_definition = str(view_rows.iloc[0].get("view_definition") or "")
        except Exception as exc:
            logger.warning("Could not read information schema metadata for %s: %s", fqn, exc)
            meta.is_view = False

    if detail_view and (meta.is_view or table_type == "MATERIALIZED_VIEW"):
        # Only a transparent SELECT * view preserves row semantics and column names.
        match = re.fullmatch(r"\s*SELECT\s+\*\s+FROM\s+([A-Za-z_]\w*\.[A-Za-z_]\w*\.[A-Za-z_]\w*)\s*;?\s*",
                             view_definition, re.I)
        if resolve_view and match and match[1] != fqn:
            base = load_metadata(conn, match[1], resolve_view=False)
            if not base.is_view and base.columns == columns:
                return base
        if table_type == "MATERIALIZED_VIEW":
            meta.is_view = False
        else:
            return meta
    return meta


def _cache_read(conn, fqn: str, tz: str) -> Optional[dict]:
    df = query_with_timeout(conn, f"""
        SELECT profiled_at, profile_json FROM {validate_identifier(CACHE_TABLE)}
        WHERE fully_qualified_name = :fqn
        ORDER BY profiled_at DESC LIMIT 1
    """, 2.5, {"fqn": fqn})
    if df.empty:
        return None
    row = df.iloc[0]
    stamp = pd.Timestamp(row["profiled_at"])
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize(tz)
    if (datetime.now(timezone.utc) - stamp.to_pydatetime()).total_seconds() >= CACHE_SECONDS:
        return None
    advice = json.loads(row["profile_json"])
    if advice.get("timezone") != tz or advice.get("version") != _ADVICE_VERSION:
        return None
    with _LOCK:
        _CACHE[(fqn, tz)] = (stamp.timestamp(), advice)
    return advice


def _cache_write(conn, fqn: str, advice: dict, duration_ms: int):
    payload = _json_safe(advice)
    execute_write(f"""
        INSERT INTO {validate_identifier(CACHE_TABLE)}
        (fully_qualified_name, profiled_at, sample_percent, recommended_column, profile_json, duration_ms)
        VALUES (:fqn, current_timestamp(), :percent, :pick, :profile, :duration)
    """, {
        "fqn": fqn, "percent": advice["sample_percent"], "pick": advice["recommended_column"],
        "profile": json.dumps(payload, allow_nan=False), "duration": duration_ms,
    }, conn=conn)


def _extract_llm_text(payload: dict) -> str:
    if "predictions" in payload and payload["predictions"]:
        first = payload["predictions"][0]
        if isinstance(first, dict):
            return str(first.get("content") or first.get("output") or "")
        return str(first)
    if "choices" in payload and payload["choices"]:
        return str((payload["choices"][0] or {}).get("message", {}).get("content") or "")
    return ""


def _extract_json_object(text: str) -> dict:
    if not text:
        return {}
    text = text.strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else {}
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


def _llm_reasoning(fqn: str, candidate_rows: list[dict], timeout_seconds: float) -> dict:
    host = (os.environ.get("DATABRICKS_HOST") or "").rstrip("/")
    token = str(os.environ.get("DATABRICKS_TOKEN") or "").strip()
    if not host or not token:
        raise RuntimeError("Missing DATABRICKS_HOST or DATABRICKS_TOKEN")

    system_prompt = (
        "You choose the date column used to split a table into days for data-quality checks. "
        "Prefer the table's partition or clustering column (is_partition_key / is_clustering_key) when it has rows on "
        "nearly as many of the last 60 days as the best column. Otherwise prefer the column with rows on the most of the "
        "last 60 days, then the most rows per day. "
        "Never choose an end marker (__END_AT), a column with mostly future dates, or one that is mostly empty. "
        "For SCD2 tables __START_AT is the time each row version became current (not the landing time). "
        "Use only the numbers provided. "
        "Return JSON: {recommended_column, reason}. "
        "The reason is at most 2 plain-English sentences for a business user, quoting the numbers."
    )
    payload = {"table": fqn, "candidates": _json_safe(candidate_rows)}
    user_prompt = f"Candidate stats: {json.dumps(payload, allow_nan=False)}"

    resp = requests.post(
        f"{host}/serving-endpoints/{_LLM_ENDPOINT_NAME}/invocations",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={
            "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            "temperature": 0,
            "max_tokens": 300,
        },
        timeout=max(1.5, float(timeout_seconds)),
    )
    resp.raise_for_status()
    text = _extract_llm_text(resp.json() or {}).replace("```json", "").replace("```", "").strip()
    parsed = _extract_json_object(text)
    return {
        "recommended_column": str(parsed.get("recommended_column") or "").strip(),
        "reason": str(parsed.get("reason") or "").strip(),
    }


def _approx_equal_profile(a: dict, b: dict) -> bool:
    keys = ("days_with_rows", "rows_per_day", "null_pct", "future_pct", "distinct_days_all")
    for key in keys:
        va = float(a.get(key) or 0)
        vb = float(b.get(key) or 0)
        if abs(va - vb) > (0.01 * max(1.0, abs(va), abs(vb))):
            return False
    return str(a.get("min_date") or "") == str(b.get("min_date") or "") and str(a.get("max_date") or "") == str(b.get("max_date") or "")


def _reason_mentions_stats(reason: str, stats: dict) -> bool:
    nums = re.findall(r"\d+(?:\.\d+)?", str(reason or ""))
    if not nums:
        return False
    stat_values = {
        str(int(float(stats.get("days_with_rows") or 0))),
        str(int(round(float(stats.get("rows_per_day") or 0)))),
        f"{float(stats.get('null_pct') or 0):.0f}",
        f"{float(stats.get('null_pct') or 0):.1f}",
        f"{float(stats.get('future_pct') or 0):.0f}",
        f"{float(stats.get('future_pct') or 0):.1f}",
    }
    return any(n in stat_values for n in nums)


def kind_note_for(advice: dict, name: str) -> str:
    """What makes this column special (partition / clustering / SCD2 version start), or ''."""
    cand = next((c for c in advice.get("candidates", []) if c.get("name") == name), {})
    if cand.get("partition"):
        return f"{name} is the table's partition column."
    if cand.get("clustering"):
        return f"{name} is the table's clustering column."
    if advice.get("profile", {}).get("is_scd2") and name.lower() == "__start_at":
        return f"{name} is when each row version became current (the SCD2 sequence value)."
    return ""


def reason_for(advice: dict, name: str) -> str:
    """The fixed 'why' text for one column, using only that column's own numbers."""
    stats = (advice.get("columns") or {}).get(name) or {}
    note = kind_note_for(advice, name)
    return _template_reason(name, stats, [], note + " " if note else "")


def _pick_kind_note(pick: str, candidates: list[dict], meta: Metadata) -> str:
    cand = next((c for c in candidates if c["name"] == pick), {})
    if cand.get("partition"):
        return f"{pick} is the table's partition column. "
    if cand.get("clustering"):
        return f"{pick} is the table's clustering column. "
    if meta.end_column and pick.lower() == "__start_at":
        return f"{pick} is when each row version became current (the SCD2 sequence value). "
    return ""


def _template_reason(pick: str, stats: dict, equals_columns: list[str], note: str = "") -> str:
    # The days figure is already in the confidence line shown next to this reason.
    text = note + (
        f"{pick} has about {_rows(float(stats.get('rows_per_day') or 0))} per day, "
        f"{float(stats.get('null_pct') or 0):.1f}% empty."
    )
    if equals_columns:
        verb = "ties" if len(equals_columns) == 1 else "tie"
        text += f" {', '.join(equals_columns)} {verb} with it on the numbers, so it is recommended equally."
    return text


def _compute_confidence(stats: dict, data_checked: bool, ai_rules_agree: bool) -> tuple[str, str]:
    days = int(stats.get("days_with_rows") or 0)
    null_pct = float(stats.get("null_pct") or 0)
    if days < 20 or null_pct > 10:
        return "LOW", f"Low confidence: rows on {days} of the last 60 days, {null_pct:.1f}% empty."
    if data_checked and days >= 54 and null_pct <= 1 and ai_rules_agree:
        return "HIGH", f"High confidence: rows on {days} of the last 60 days, {null_pct:.1f}% empty, AI and rules agree."
    if days < 54:
        return "MEDIUM", f"Medium confidence: rows on only {days} of the last 60 days."
    if null_pct > 1:
        return "MEDIUM", f"Medium confidence: {null_pct:.1f}% values are empty or not parseable."
    if not ai_rules_agree:
        return "MEDIUM", "Medium confidence: AI and rules disagree."
    return "MEDIUM", f"Medium confidence: rows on {days} of the last 60 days, {null_pct:.1f}% empty."


def _profile(conn, fqn: str, meta: Metadata, candidates: list[dict], tz: str,
             hard_deadline: float) -> dict:
    today = datetime.now(ZoneInfo(tz)).date()
    parsed = [dict(c) for c in candidates if c.get("profiled") and c["name"].lower() != "__end_at"]
    plan = read_plan(fqn, meta, parsed, today)
    if not parsed:
        advice = make_advice(candidates, {}, meta, plan)
        advice["source"] = "rules"
        advice["data_checked"] = True
        advice["confidence"] = "LOW"
        advice["confidence_line"] = "Low confidence: no usable profiled date columns."
        return advice

    attempts = [plan.percent, max(0.1, plan.percent / 2.0)]
    df = None
    last_exc = None
    for attempt_index, pct in enumerate(attempts):
        this_plan = read_plan(fqn, meta, parsed, today, percent=pct)
        agg_started = time.perf_counter()
        try:
            df = query_with_timeout(conn, aggregate_sql(this_plan, parsed, today), 2.0)
            plan = this_plan
            logger.info("date-advice %s: aggregate attempt=%d percent=%.3f elapsed_ms=%.1f",
                        fqn, attempt_index + 1, pct, (time.perf_counter() - agg_started) * 1000)
            break
        except Exception as exc:
            last_exc = exc
            logger.warning("date-advice %s: aggregate attempt=%d percent=%.3f failed: %s",
                           fqn, attempt_index + 1, pct, exc)
    if df is None:
        raise TimeoutError("Date profiling timed out after retry") from last_exc

    profiles = {}
    for row in df.to_dict("records"):
        name = row.pop("candidate")
        profiles[name] = _json_safe({k: None if pd.isna(v) else v for k, v in row.items()})
        profiles[name]["grain"] = grain(profiles[name])
    advice = make_advice(candidates, profiles, meta, plan)
    rule_pick = advice["recommended_column"]
    start_name = next((c["name"] for c in candidates if c["name"].lower() == "__start_at"), None)
    equals_columns: list[str] = []
    if start_name and start_name in profiles:
        for cand in candidates:
            name = cand["name"]
            if name == start_name or name not in profiles:
                continue
            if _approx_equal_profile(profiles[start_name], profiles[name]):
                profiles[name]["same_as"] = start_name
                equals_columns.append(name)

    llm_used = False
    ai_rules_agree = True
    llm_reason = ""
    try:
        llm_started = time.perf_counter()
        llm_rows = []
        for c in candidates:
            stats = profiles.get(c["name"], {})
            llm_rows.append({
                "name": c["name"],
                "type": c["dtype"],
                "days_with_rows": int(stats.get("days_with_rows") or 0),
                "rows_per_day": float(stats.get("rows_per_day") or 0),
                "null_pct": float(stats.get("null_pct") or 0),
                "future_pct": float(stats.get("future_pct") or 0),
                "first_date": stats.get("min_date"),
                "last_date": stats.get("max_date"),
                "is_scd2_start": bool(start_name and c["name"] == start_name and bool(meta.end_column)),
                "is_partition_key": bool(c.get("partition")),
                "is_clustering_key": bool(c.get("clustering")),
                "is_business_date": _is_business_date_candidate(c),
                "equals_column": stats.get("same_as"),
                "enabled": c["name"].lower() != "__end_at" and not exclusion(c, stats),
            })
        remaining = max(1.5, hard_deadline - time.perf_counter())
        llm = _llm_reasoning(fqn, llm_rows, remaining)
        logger.info("date-advice %s: llm %.1f ms", fqn, (time.perf_counter() - llm_started) * 1000)
        llm_pick = llm.get("recommended_column")
        llm_reason = str(llm.get("reason") or "").strip()
        allowed = {
            c["name"]
            for c in candidates
            if c["name"].lower() != "__end_at" and not exclusion(c, profiles.get(c["name"], {}))
        }
        rule_cand = next((c for c in candidates if c["name"] == rule_pick), {})
        rule_is_key = bool(rule_cand.get("partition") or rule_cand.get("clustering"))
        usable_now = {n for n in allowed if is_usable(profiles.get(n, {}))}
        if llm_pick and llm_pick in usable_now and (llm_pick == rule_pick or not rule_is_key):
            advice["recommended_column"] = llm_pick
            llm_used = True
        elif llm_pick:
            ai_rules_agree = False
            logger.info("LLM disagreed for %s: llm_pick=%s rule_pick=%s", fqn, llm_pick, rule_pick)
    except Exception as exc:
        logger.warning("Date LLM reasoning unavailable for %s: %s", fqn, exc)
        llm_used = False
        ai_rules_agree = (advice["recommended_column"] == rule_pick)

    ai_rules_agree = ai_rules_agree and (advice["recommended_column"] == rule_pick)
    pick_stats = profiles.get(advice["recommended_column"], {})
    mark_recommended(advice)
    # The reason is always built from the measured numbers. AI-written text is not shown: it
    # made claims the data does not support (for example calling __START_AT the landing time).
    advice["reason"] = _template_reason(
        advice["recommended_column"], pick_stats, [],
        _pick_kind_note(advice["recommended_column"], candidates, meta),
    )
    confidence, confidence_line = _compute_confidence(pick_stats, True, ai_rules_agree)
    advice["confidence"] = confidence
    advice["confidence_line"] = confidence_line
    advice["source"] = "AI" if llm_used else "rules"
    advice["data_checked"] = True
    return advice


def _log(fqn: str, started: float, advice: dict):
    logger.info("date-advice %s: %d ms, source=%s, pick=%s, candidates=%d",
                fqn, (time.perf_counter() - started) * 1000, advice.get("source"),
                advice["recommended_column"], sum(bool(c.get("profiled")) for c in advice.get("candidates", [])))


def request_advice(fqn: str, table_meta: Optional[dict] = None, force: bool = False,
                   enrich: Optional[Callable] = None) -> dict:
    validate_identifier(fqn)
    table_meta = table_meta or {}
    tz = table_meta.get("schedule_timezone") or DEFAULT_TIMEZONE
    ZoneInfo(tz)
    started = time.perf_counter()
    modify = table_meta.get("mode") == "modify"
    saved = table_meta.get("date_column", NO_DATE)
    key = (fqn, tz)
    request_id = uuid.uuid4().hex
    with _LOCK:
        cached = _CACHE.get(key)
        if not force and cached and time.time() - cached[0] < CACHE_SECONDS and (cached[1] or {}).get("version") == _ADVICE_VERSION:
            result = deepcopy(cached[1])
            result.update(source="cache", request_id=request_id, fqn=fqn, pending=False, checking=False, modify=modify, saved_column=saved)
            _log(fqn, started, result)
            return result
    if not force:
        try:
            with get_connection(session_configuration={"TIMEZONE": tz}) as conn:
                cached_db = _cache_read(conn, fqn, tz)
            if cached_db:
                cached_db = deepcopy(cached_db)
                cached_db.update(source="cache", request_id=request_id, fqn=fqn, pending=False, checking=False, modify=modify, saved_column=saved)
                with _LOCK:
                    _CACHE[key] = (time.time(), deepcopy(cached_db))
                _log(fqn, started, cached_db)
                return cached_db
        except Exception:
            logger.exception("Persistent date advice cache unavailable for %s", fqn)

    deadline = started + 3.0
    with _LOCK:
        for job_id, job in list(_JOBS.items()):
            if time.time() - job["created"] > 3600:
                _JOBS.pop(job_id)
        initial = {
            "fqn": fqn, "request_id": request_id, "timezone": tz, "version": _ADVICE_VERSION,
            "recommended_column": saved if modify else None, "source": "rules",
            "reason": "Checking date columns…", "checking": True, "pending": True,
            "modify": modify, "saved_column": saved, "recheck": force, "candidates": [],
        }
        _JOBS[request_id] = {"created": time.time(), "advice": initial}
        _GENERATIONS[key] = request_id

    def worker():
        final = None
        try:
            with get_connection(session_configuration={"TIMEZONE": tz}) as conn:
                if modify and not force:
                    meta = Metadata(dict(table_meta.get("top_level_schema") or {}))
                    candidates = candidates_for(meta, saved)
                    final = {
                        "candidates": candidates, "recommended_column": saved, "checking": False,
                        "reason": "Using the saved date column. Choose Check again to check the data.",
                        "pending": False, "source": "rules", "confidence": "MEDIUM",
                        "confidence_line": "Medium confidence: using the saved column in modify mode.",
                        "data_checked": False,
                    }
                else:
                    try:
                        meta = load_metadata(conn, fqn)
                    except Exception as meta_exc:
                        logger.warning("Date metadata load failed for %s: %s", fqn, meta_exc)
                        fallback_columns = _load_columns_from_describe_table(conn, fqn, 10.0)
                        meta = Metadata(columns=fallback_columns, source=fqn, is_view=False)
                        fallback_candidates = candidates_for(meta)
                        fallback_pick = metadata_pick(fallback_candidates, bool(meta.end_column))
                        final = {
                            "candidates": fallback_candidates,
                            "recommended_column": fallback_pick,
                            "checking": False,
                            "pending": False,
                            "source": "rules",
                            "confidence": "MEDIUM",
                            "confidence_line": "Medium confidence: fallback based on available column metadata.",
                            "reason": "Could not check the data. Using column metadata only.",
                            "error": "Date profiling failed. Choose Check again to retry.",
                            "data_checked": False,
                        }
                    if final is None:
                        candidates = candidates_for(meta)
                        advice = _profile(conn, fqn, meta, candidates, tz, hard_deadline=deadline)
                        advice.update(timezone=tz, version=_ADVICE_VERSION, pending=False, checking=False)
                        final = advice
                        if enrich is not None and final["recommended_column"] != NO_DATE:
                            try:
                                key_advice = enrich(fqn, meta, candidates, final)
                                final["key_advice"] = key_advice
                            except Exception:
                                logger.exception("Background key advice failed for %s", fqn)
                                final["key_advice"] = {"recommended_key": [], "message": "Key recommendation unavailable."}
                        if final.get("data_checked") and not final.get("error"):
                            with _LOCK:
                                if _GENERATIONS.get(key) == request_id:
                                    _CACHE[key] = (time.time(), deepcopy(final))
                            try:
                                _cache_write(conn, fqn, final, int((time.perf_counter() - started) * 1000))
                            except Exception:
                                logger.exception("Could not persist date profile for %s", fqn)
        except Exception:
            logger.exception("Date recommendation failed for %s", fqn)
            try:
                with get_connection() as fallback_conn:
                    fallback_columns = _load_columns_from_describe_table(fallback_conn, fqn, 10.0)
                fallback_meta = Metadata(columns=fallback_columns, source=fqn, is_view=False)
                fallback_candidates = candidates_for(fallback_meta)
                final = {
                    "candidates": fallback_candidates,
                    "recommended_column": metadata_pick(fallback_candidates, bool(fallback_meta.end_column)),
                    "checking": False,
                    "pending": False,
                    "reason": "Could not check the data. Using column metadata only.",
                    "error": "Date profiling failed. Choose Check again to retry.",
                    "source": "rules",
                    "confidence": "LOW",
                    "confidence_line": "Low confidence: data check failed and fallback metadata was used.",
                    "data_checked": False,
                }
            except Exception:
                logger.exception("Date recommendation fallback column load failed for %s", fqn)
                final = {
                    "checking": False,
                    "pending": False,
                    "reason": "Could not check the data. Using column metadata only.",
                    "error": "Date profiling failed. Choose Check again to retry.",
                    "recommended_column": NO_DATE,
                    "source": "rules",
                    "confidence": "LOW",
                    "confidence_line": "Low confidence: date recommendation failed.",
                    "data_checked": False,
                    "candidates": [],
                }
        finally:
            with _LOCK:
                job = _JOBS.get(request_id)
                if job and final:
                    base = job["advice"]
                    job["advice"] = {**base, **_json_safe(final), "pending": False, "checking": False}
                    _log(fqn, started, job["advice"])

    _POOL.submit(worker)
    return initial


def poll_advice(request_id: str) -> dict:
    with _LOCK:
        job = _JOBS.get(request_id)
        if job is None:
            return {"pending": False, "checking": False, "error": "The background check expired. Choose Check again to retry."}
        return deepcopy(job["advice"])
