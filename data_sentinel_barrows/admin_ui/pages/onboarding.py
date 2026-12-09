# pages/onboarding.py

import dash
from dash import dcc, html, Input, Output, State, callback, ALL, ctx
import dash_bootstrap_components as dbc
import re
import os
import sys
import json
import time
import requests
import pandas as pd
import math
from pathlib import Path
from db.connection import execute_query, execute_write, validate_identifier, get_connection
from config.settings import (
    TARGET_CATALOG, TARGET_SCHEMA,
    ID_NAME_REGEX,
)
from components.alerts import error_alert, warning_alert
from components import date_column_advisor as date_advisor
from components.nested_columns import is_nested_path, nested_sql_source, normalize_path, path_root
from utils.baseline_job import resolve_baseline_job_id
from utils.config_change_log import (
    build_changes_summary_list,
    build_config_snapshot,
    write_config_change_log,
)
from db.schema_check import MIGRATION_HINTS, get_schema_snapshot
from utils.baseline_anchor import (
    anchor_for,
    auto_takeover_date,
    format_human_date,
    validate_custom_baseline_window,
    window_for,
)
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import logging
import uuid
from urllib.parse import parse_qs, quote

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from common.check_catalog import (
    BASELINE_FREE_CHECKS,
    CHECK_UNITS,
    IMPLEMENTED_COLUMN_CHECKS,
    IMPLEMENTED_TABLE_CHECKS,
    LABELS as CHECK_LABELS,
    TABLE_CHECK_ORDER,
    canonical_check_name,
    default_thresholds,
    eligible_column_checks,
    is_system_column,
    threshold_unit as catalog_threshold_unit,
)
from common.cross_column_rules import (
    OPERATORS as CROSS_RULE_OPERATORS,
    make_rule_key as make_cross_rule_key,
    operator_label_from_sql as cross_operator_label_from_sql,
    operator_sql_from_label as cross_operator_sql_from_label,
    suggest_rules as suggest_cross_rules,
    validate_rule as validate_cross_rule,
)
from common.schedule import (
    describe as describe_schedule,
    FIXED_SCHEDULE,
    IST_ZONE as SCHEDULE_IST_ZONE,
    next_runs as schedule_next_runs,
    normalize as normalize_schedule,
)

logger = logging.getLogger(__name__)

_LLM_ENDPOINT_NAME = "databricks-gpt-oss-20b"
_DATE_ADVICE_TTL_SECONDS = 3600
_DATE_COL_ADVICE_CACHE = {}
_KEY_ADVICE_CACHE = {}
_ADVICE_CACHE_VERSION = 7
_BASELINE_JOB_ID_CACHE = {}
_BASELINE_JOB_SOURCE_CACHE = {}
_COLUMN_PROFILE_CACHE = {}
_COLUMN_PROFILE_TTL_SECONDS = 1800
_COLUMN_PROFILE_CACHE_VERSION = 2


def _schema_update_message(required_tables) -> str:
    snapshot = get_schema_snapshot()
    missing = snapshot.get("missing") or {}
    needed = []
    for table in (required_tables or []):
        for col in missing.get(table, []):
            needed.append(MIGRATION_HINTS.get(table, {}).get(col, "agent1/admin/ddl_scripts.ipynb"))
    if not needed:
        return ""
    migrations = ", ".join(sorted(set(needed)))
    return f"Database update needed: run {migrations}"

dash.register_page(
    __name__,
    path  = "/onboarding",
    name  = "Table Onboarding Wizard"
)

# ── Constants ──────────────────────────────────────────────────────────────

PREFIX        = f"{TARGET_CATALOG}.{TARGET_SCHEMA}."

PAGE_BG       = "#ffffff"
CARD_BG       = "#ffffff"
CARD_SHADOW   = "0 1px 2px rgba(15,23,42,0.04), 0 14px 34px -18px rgba(15,23,42,0.20)"
TEXT_PRIMARY  = "#374151"
TEXT_MUTED    = "#6b7280"
TEXT_HEADING  = "#111827"
BORDER_COLOR  = "#e5e7eb"
STEP_ACTIVE   = "#542082"
STEP_COMPLETE = "#047857"
STEP_INACTIVE = "#6b7280"
WIZARD_WIDTH  = {"maxWidth": "900px", "margin": "0 auto"}

CARD_STYLE = {
    "backgroundColor": CARD_BG,
    "border"         : f"1px solid {BORDER_COLOR}",
    "borderRadius"   : "16px",
    "boxShadow"      : CARD_SHADOW,
    "padding"        : "28px 32px",
    "marginBottom"   : "24px",
}

LABEL_STYLE = {
    "color"       : TEXT_PRIMARY,
    "fontWeight"  : "600",
    "fontSize"    : "14px",
    "marginBottom": "6px",
}

MUTED_STYLE = {
    "color"   : TEXT_MUTED,
    "fontSize": "12px",
}

STEPS = [
    {"num": 1, "label": "Table Details"},
    {"num": 2, "label": "Column Config"},
    {"num": 3, "label": "Table Checks"},
    {"num": 4, "label": "Baseline Window"},
    {"num": 5, "label": "Schedule"},
    {"num": 6, "label": "Review & Confirm"},
]

# Types that are considered complex / JSON / nested
COMPLEX_TYPES = {"MAP", "STRUCT", "ARRAY", "VARIANT", "OBJECT"}

# Sentinel value for tables with no date column
_NO_DATE_COL_VALUE  = "__NONE__"
_NO_DATE_COL_OPTION = {
    "label": "— No date column (use full table)",
    "value": _NO_DATE_COL_VALUE,
}

_TABLE_CHECK_META = {
    "VOLUME_ANOMALY": {
        "description": "Detects unexpected row count changes vs baseline",
        "default_on": True,
        "warn": 20,
        "crit": 50,
    },
    "SCHEMA_CONFORMANCE": {
        "description": "Detects unexpected column additions or removals",
        "default_on": True,
        "warn": None,
        "crit": None,
    },
    "DUPLICATE_CHECK": {
        "description": "Detects duplicate rows above threshold",
        "default_on": False,
        "warn": 1,
        "crit": 5,
    },
    "PARTITION_FRESHNESS": {
        "description": "Detects stale partitions beyond expected frequency",
        "default_on": False,
        "warn": 1,
        "crit": 2,
    },
    "MALFORMED_RECORDS": {
        "description": "Detects records that failed schema parsing",
        "default_on": True,
        "warn": 1,
        "crit": 5,
    },
}


def _table_check_types_for_meta(table_meta: dict = None) -> list:
    top_level_schema = dict((table_meta or {}).get("top_level_schema") or {})
    schema_keys_lower = {str(k).strip().lower() for k in top_level_schema.keys()}
    has_rescued_data = "_rescued_data" in schema_keys_lower
    checks = []
    for check_name in TABLE_CHECK_ORDER:
        if check_name not in IMPLEMENTED_TABLE_CHECKS:
            continue
        if check_name == "MALFORMED_RECORDS" and not has_rescued_data:
            continue
        meta = _TABLE_CHECK_META.get(check_name) or {}
        checks.append(
            {
                "id": check_name,
                "label": CHECK_LABELS.get(check_name, check_name.replace("_", " ").title()),
                "description": meta.get("description", ""),
                "default_on": bool(meta.get("default_on", False)),
                "warn": meta.get("warn"),
                "crit": meta.get("crit"),
            }
        )
    return checks

# ── Helpers ────────────────────────────────────────────────────────────────

def is_complex_dtype(dtype: str) -> bool:
    """Return True if the data type is complex / JSON / nested."""
    norm = (dtype or "").upper().split("<")[0].split("(")[0].strip()
    return norm in COMPLEX_TYPES





def _normalize_databricks_host(host: str) -> str:
    host_norm = (host or "").strip()
    if not host_norm:
        return ""
    if not host_norm.startswith(("https://", "http://")):
        host_norm = f"https://{host_norm}"
    return host_norm.rstrip("/")


def _resolve_cached_baseline_job_id(
    host: str,
    token: str,
    force_refresh: bool = False,
):
    if not force_refresh and host in _BASELINE_JOB_ID_CACHE:
        return _BASELINE_JOB_ID_CACHE[host], _BASELINE_JOB_SOURCE_CACHE.get(host, "cache")
    job_id, source = resolve_baseline_job_id(host, token)
    if job_id is None:
        _BASELINE_JOB_ID_CACHE.pop(host, None)
        _BASELINE_JOB_SOURCE_CACHE.pop(host, None)
        return None, source
    _BASELINE_JOB_ID_CACHE[host] = int(job_id)
    _BASELINE_JOB_SOURCE_CACHE[host] = source
    return int(job_id), source


def _rule_name_segment(path: str) -> str:
    """
    Use last lineage segment for name-based rules.
    For array element roots like tickets.items, evaluate 'tickets'.
    """
    parts = [p for p in normalize_path(path or "").split(".") if p]
    if not parts:
        return ""
    seg = parts[-1]
    if seg == "items" and len(parts) > 1:
        return parts[-2]
    return seg


def get_default_checks_for_dtype(
    dtype: str,
    column_name: str = None,
    profile: dict = None,
    selected_date_col: str = None,
) -> list:
    """Return default-selected checks for a column path and dtype."""
    allowed, defaults, _note = eligible_column_checks(
        path=str(column_name or ""),
        dtype=dtype,
        is_in_array=".items" in str(column_name or ""),
        profile=profile,
        selected_date_col=selected_date_col,
    )
    return [c for c in defaults if c in allowed]


def get_available_checks_for_dtype(
    dtype: str,
    column_name: str = None,
    profile: dict = None,
    selected_date_col: str = None,
) -> list:
    """Return rule-allowed checks for a column path and dtype."""
    allowed, _defaults, _note = eligible_column_checks(
        path=str(column_name or ""),
        dtype=dtype,
        is_in_array=".items" in str(column_name or ""),
        profile=profile,
        selected_date_col=selected_date_col,
    )
    return list(allowed)


def _column_default_thresholds(
    dtype: str,
    column_name: str,
    profile: dict = None,
    selected_date_col: str = None,
) -> tuple:
    defaults = get_default_checks_for_dtype(
        dtype=dtype,
        column_name=column_name,
        profile=profile,
        selected_date_col=selected_date_col,
    )
    primary = canonical_check_name(defaults[0]) if defaults else ""
    return default_thresholds(primary)


def _threshold_step_for_checks(checks: list) -> float:
    normalized = {canonical_check_name(c) for c in (checks or [])}
    return 0.01 if "DISTRIBUTION_DRIFT" in normalized else 1


def _column_profile_cache_key(fqn: str, date_col: str) -> str:
    return (
        f"v{_COLUMN_PROFILE_CACHE_VERSION}|"
        f"{str(fqn or '').strip().lower()}|{str(date_col or '').strip().lower()}"
    )


def _get_cached_column_profile(fqn: str, date_col: str):
    key = _column_profile_cache_key(fqn, date_col)
    row = _COLUMN_PROFILE_CACHE.get(key)
    if not row:
        return None
    if (time.time() - float(row.get("ts", 0))) > _COLUMN_PROFILE_TTL_SECONDS:
        _COLUMN_PROFILE_CACHE.pop(key, None)
        return None
    return row.get("data")


def _set_cached_column_profile(fqn: str, date_col: str, data: dict):
    key = _column_profile_cache_key(fqn, date_col)
    _COLUMN_PROFILE_CACHE[key] = {"ts": time.time(), "data": data}


def _leaf_segment(path: str) -> str:
    parts = [p for p in normalize_path(path or "").split(".") if p]
    if not parts:
        return ""
    return parts[-1]


def _is_id_like_column(path: str) -> bool:
    leaf = _leaf_segment(path)
    if not leaf:
        return False
    return re.search(ID_NAME_REGEX, leaf) is not None


def _is_free_text_like_name(path: str) -> bool:
    leaf = _leaf_segment(path)
    if not leaf:
        return False
    return re.search(
        r"(name|title|description|comment|url|image|avatar|screenshot|preview|video|email|firstName|lastName)",
        leaf,
        flags=re.IGNORECASE,
    ) is not None


def _is_percent_like_name(path: str) -> bool:
    leaf = str(_leaf_segment(path) or "").strip()
    low = leaf.lower()
    return low.endswith("percent") or low.endswith("pct") or low in {"sov", "uptime"}


def _dtype_is_integer(dtype: str) -> bool:
    return _dtype_norm(dtype) in {"TINYINT", "SMALLINT", "INT", "INTEGER", "BIGINT", "LONG", "SHORT", "BYTE"}


def _dtype_is_numeric(dtype: str) -> bool:
    return _dtype_is_integer(dtype) or _dtype_norm(dtype) in {"FLOAT", "DOUBLE", "DECIMAL", "REAL"}


def _profile_few_values(profile: dict) -> bool:
    if not isinstance(profile, dict):
        return False
    approx_distinct = _safe_int(profile.get("approx_distinct"))
    values = _normalize_domain_values(profile.get("distinct_values") or [])
    return bool(values) and (approx_distinct is not None and 1 <= approx_distinct <= 50)


def _profile_has_numeric(profile: dict) -> bool:
    if not isinstance(profile, dict):
        return False
    return _safe_float(profile.get("min_value")) is not None and _safe_float(profile.get("max_value")) is not None


def _round_up_to_significant_digits(value: float, digits: int = 2):
    v = _safe_float(value)
    if v is None:
        return None
    if v == 0:
        return 0.0
    exponent = math.floor(math.log10(abs(v)))
    factor = 10 ** (digits - 1 - exponent)
    return float(math.ceil(v * factor) / factor)


def _auto_numeric_range_params(cname: str, profile: dict) -> dict:
    observed_min = _safe_float((profile or {}).get("min_value"))
    observed_max = _safe_float((profile or {}).get("max_value"))
    if observed_min is None or observed_max is None:
        return {}
    if _is_percent_like_name(cname) and observed_max > 1 and observed_max <= 100:
        return {"min_value": 0.0, "max_value": 100.0}
    if _is_percent_like_name(cname) and observed_max <= 1:
        return {"min_value": 0.0, "max_value": 1.0}
    min_value = 0.0 if observed_min >= 0 else float(math.floor(observed_min))
    max_value = _round_up_to_significant_digits(observed_max * 1.2, digits=2)
    return {"min_value": min_value, "max_value": max_value}


def _auto_domain_params(profile: dict) -> dict:
    if not _profile_few_values(profile):
        return {}
    values = _normalize_domain_values((profile or {}).get("distinct_values") or [])[:50]
    return {"valid_values": values} if values else {}


_FORMAT_REGEX_LIBRARY = {
    "URL": r"^https?://[^\s]+$",
    "EMAIL": r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    "UUID": r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}$",
}

_DATE_FORMAT_REGEX_LIBRARY = {
    "ISO_DATE": r"^\d{4}-\d{2}-\d{2}$",
    "ISO_TIMESTAMP": r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z)?$",
}


def _column_leaf(path: str) -> str:
    parts = [p for p in normalize_path(path or "").split(".") if p]
    return parts[-1] if parts else ""


def _fetch_distinct_sample_values(
    fqn: str,
    date_col: str,
    top_level_schema: dict,
    column_name: str,
    limit: int = 1000,
) -> list:
    if not fqn or not column_name:
        return []
    try:
        where_parts = _step2_scope_where_parts(
            fqn=fqn,
            date_col=date_col,
            top_level_schema=top_level_schema or {},
            require_date=False,
        )
    except Exception:
        where_parts = []
    where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
    cte = f"""
        WITH scoped AS (
            SELECT *
            FROM {fqn}
            {where_clause}
        )
    """
    root = path_root(column_name)
    root_dtype = (top_level_schema or {}).get(root)
    from_clause, value_expr = nested_sql_source("scoped", column_name, root_dtype)
    sql = f"""
        {cte}
        SELECT DISTINCT CAST({value_expr} AS STRING) AS sample_value
        FROM {from_clause}
        WHERE {value_expr} IS NOT NULL
          AND TRIM(CAST({value_expr} AS STRING)) <> ''
        LIMIT {int(limit)}
    """
    try:
        execute_query(f"EXPLAIN {sql}")
        df = execute_query(sql)
    except Exception as exc:
        logger.warning("Distinct sample query failed for %s.%s: %s", fqn, column_name, str(exc))
        return []
    if df is None or df.empty:
        return []
    values = []
    for _, row in df.iterrows():
        value = row.get("sample_value")
        if value is None:
            continue
        text = str(value).strip()
        if text:
            values.append(text)
    return values


def _sample_match_ratio(values: list, regex: str) -> float:
    if not values:
        return 0.0
    pattern = re.compile(regex)
    matched = sum(1 for value in values if pattern.match(str(value or "").strip()))
    return matched / max(len(values), 1)


def _infer_format_pattern_params(column_name: str, sample_values: list) -> dict:
    leaf = _column_leaf(column_name).lower()
    values = [str(v).strip() for v in (sample_values or []) if str(v).strip()]
    if not values:
        if any(token in leaf for token in ("url", "image", "screenshot", "avatar", "video")):
            return {"pattern_name": "URL", "regex": _FORMAT_REGEX_LIBRARY["URL"]}
        if "email" in leaf:
            return {"pattern_name": "EMAIL", "regex": _FORMAT_REGEX_LIBRARY["EMAIL"]}
        if "uuid" in leaf:
            return {"pattern_name": "UUID", "regex": _FORMAT_REGEX_LIBRARY["UUID"]}
        return {}
    url_ratio = _sample_match_ratio(values, _FORMAT_REGEX_LIBRARY["URL"])
    email_ratio = _sample_match_ratio(values, _FORMAT_REGEX_LIBRARY["EMAIL"])
    uuid_ratio = _sample_match_ratio(values, _FORMAT_REGEX_LIBRARY["UUID"])

    if ("url" in leaf or "image" in leaf or "screenshot" in leaf or "avatar" in leaf or "video" in leaf) and url_ratio >= 0.6:
        return {"pattern_name": "URL", "regex": _FORMAT_REGEX_LIBRARY["URL"]}
    if "email" in leaf and email_ratio >= 0.6:
        return {"pattern_name": "EMAIL", "regex": _FORMAT_REGEX_LIBRARY["EMAIL"]}
    if "uuid" in leaf and uuid_ratio >= 0.6:
        return {"pattern_name": "UUID", "regex": _FORMAT_REGEX_LIBRARY["UUID"]}
    if url_ratio >= 0.9:
        return {"pattern_name": "URL", "regex": _FORMAT_REGEX_LIBRARY["URL"]}
    if email_ratio >= 0.9:
        return {"pattern_name": "EMAIL", "regex": _FORMAT_REGEX_LIBRARY["EMAIL"]}
    if uuid_ratio >= 0.9:
        return {"pattern_name": "UUID", "regex": _FORMAT_REGEX_LIBRARY["UUID"]}
    return {}


def _infer_date_validity_params(dtype: str, sample_values: list) -> dict:
    base = _dtype_norm(dtype)
    if base in {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ"}:
        return {"format": "AUTO"}

    values = [str(v).strip() for v in (sample_values or []) if str(v).strip()]
    if not values:
        return {}
    date_ratio = _sample_match_ratio(values, _DATE_FORMAT_REGEX_LIBRARY["ISO_DATE"])
    timestamp_ratio = _sample_match_ratio(values, _DATE_FORMAT_REGEX_LIBRARY["ISO_TIMESTAMP"])
    if date_ratio >= 0.8:
        return {"format": "ISO_DATE"}
    if timestamp_ratio >= 0.8:
        return {"format": "ISO_TIMESTAMP"}
    return {}


def _infer_referential_integrity_params(cname: str, table_meta: dict) -> dict:
    meta = table_meta or {}
    catalog = str(meta.get("catalog") or "").strip()
    schema = str(meta.get("schema") or "").strip()
    table_name = str(meta.get("table_name") or "").strip()
    if not catalog or not schema or not table_name:
        return {}

    leaf = _column_leaf(cname)
    leaf_lower = leaf.lower()
    ref_table_name = None
    ref_column = "id"

    if leaf_lower == "partnerid" and table_name.endswith("placement"):
        ref_table_name = table_name[:-len("placement")] + "campaign"
        ref_column = "partnerId"
    elif leaf_lower == "campaignid" and table_name.endswith("placement"):
        ref_table_name = table_name[:-len("placement")] + "campaign"
    elif leaf_lower == "placementid" and table_name.endswith("measurement"):
        ref_table_name = table_name[:-len("measurement")] + "placement"
    elif leaf_lower == "measurementid" and table_name.endswith("placement"):
        ref_table_name = table_name[:-len("placement")] + "measurement"
    elif leaf_lower.endswith("id") and leaf_lower not in {"id", "rowid"}:
        entity = leaf_lower[:-2]
        if entity and table_name.endswith("placement") and entity == "campaign":
            ref_table_name = table_name[:-len("placement")] + "campaign"
        elif entity and table_name.endswith("measurement") and entity == "placement":
            ref_table_name = table_name[:-len("measurement")] + "placement"

    if not ref_table_name or ref_table_name == table_name:
        return {}

    return {
        "ref_table": f"{catalog}.{schema}.{ref_table_name}",
        "ref_column": ref_column,
    }


def _auto_distribution_params(cname: str, profile: dict) -> dict:
    if _is_percent_like_name(cname):
        return {}
    leaf = _column_leaf(cname).lower()
    if not any(token in leaf for token in ("impression", "count", "volume", "amount", "spend", "revenue")):
        return {}
    observed_min = _safe_float((profile or {}).get("min_value"))
    observed_max = _safe_float((profile or {}).get("max_value"))
    approx_distinct = _safe_int((profile or {}).get("approx_distinct"))
    if observed_min is None or observed_max is None:
        return {}
    if observed_min >= observed_max:
        return {}
    if approx_distinct is not None and approx_distinct < 20:
        return {}

    span = observed_max - observed_min
    if span <= 0:
        return {}
    bins = max(8, min(20, int(round(math.sqrt(max(approx_distinct or 20, 20))))))
    step = span / bins
    edges = [round(observed_min + (step * i), 6) for i in range(bins + 1)]
    edges[0] = round(observed_min, 6)
    edges[-1] = round(observed_max, 6)
    return {"bins": edges}


def _parse_distinct_values(raw) -> list:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(v) for v in raw if v is not None and str(v) != ""]
    try:
        if pd.isna(raw):
            return []
    except Exception:
        pass
    txt = str(raw).strip()
    if not txt:
        return []
    try:
        parsed = json.loads(txt)
        if isinstance(parsed, list):
            return [str(v) for v in parsed if v is not None and str(v) != ""]
    except Exception:
        pass
    if txt.startswith("[") and txt.endswith("]"):
        inner = txt[1:-1].strip()
        if not inner:
            return []
        quoted = re.findall(r"""['"]([^'"]+)['"]""", inner)
        if quoted:
            return [q.strip() for q in quoted if q and q.strip()]
        parts = inner.split(",") if "," in inner else inner.split()
        return [p.strip().strip("'").strip('"') for p in parts if p.strip()]
    return [txt]


def _clean_domain_value(v) -> str:
    s = str(v or "").strip()
    if not s:
        return ""
    while len(s) >= 2 and ((s[0] == "'" and s[-1] == "'") or (s[0] == '"' and s[-1] == '"')):
        s = s[1:-1].strip()
    return s


def _normalize_domain_values(values) -> list:
    if values is None:
        return []
    if isinstance(values, str):
        values = values.split(",")
    out = []
    seen = set()
    for v in (values or []):
        cleaned = _clean_domain_value(v)
        if not cleaned:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return out


def _domain_values_to_text(values) -> str:
    return ", ".join(_normalize_domain_values(values))


def _domain_text_to_values(raw_text: str) -> list:
    parts = str(raw_text or "").split(",")
    return _normalize_domain_values(parts)


def _normalize_profile_rows(df: pd.DataFrame) -> dict:
    out = {}
    if df is None or df.empty:
        return out
    for _, row in df.iterrows():
        cname = str(row.get("column_name") or "").strip()
        if not cname:
            continue
        row_count = _safe_int(row.get("row_count")) or 0
        null_count = _safe_int(row.get("null_count")) or 0
        non_null_rows = max(row_count - null_count, 0)
        approx_distinct = _safe_int(row.get("approx_distinct")) or 0
        distinct_ratio = (approx_distinct / non_null_rows) if non_null_rows > 0 else 0.0
        parse_success_count = _safe_int(row.get("date_parse_success_count"))
        date_parse_ratio = (
            (parse_success_count / non_null_rows)
            if (parse_success_count is not None and non_null_rows > 0)
            else None
        )
        null_pct = (null_count / row_count * 100.0) if row_count > 0 else None
        out[cname] = {
            "row_count": row_count,
            "null_count": null_count,
            "non_null_rows": non_null_rows,
            "null_pct": null_pct,
            "approx_distinct": approx_distinct,
            "distinct_ratio": distinct_ratio,
            "min_value": _safe_float(row.get("min_value")),
            "max_value": _safe_float(row.get("max_value")),
            "p001": _safe_float(row.get("p001")),
            "p999": _safe_float(row.get("p999")),
            "distinct_values": _parse_distinct_values(row.get("distinct_values")),
            "date_parse_success_count": parse_success_count,
            "date_parse_ratio": date_parse_ratio,
        }
    return out


def _step2_scope_where_parts(
    fqn: str,
    date_col: str,
    top_level_schema: dict,
    require_date: bool = True,
) -> list:
    date_col = str(date_col or "").strip()
    if not date_col or date_col == _NO_DATE_COL_VALUE:
        if require_date:
            raise ValueError("No date column selected for Step 2 profiling.")
        return []
    if date_col not in (top_level_schema or {}):
        if require_date:
            raise ValueError(f"Date column '{date_col}' is not present in table schema.")
        return []

    date_dtype = _dtype_norm((top_level_schema or {}).get(date_col))
    date_parse_mode = None
    if date_dtype in {"INT", "BIGINT", "LONG"}:
        date_parse_mode = _infer_numeric_date_mode(fqn, date_col)
    date_expr = _date_parse_expr(date_col, date_dtype, numeric_mode=date_parse_mode)
    if not date_expr:
        if require_date:
            raise ValueError(f"Could not parse date column '{date_col}' as DATE.")
        return []

    has_end_at = "__END_AT" in {str(k).strip().upper() for k in (top_level_schema or {}).keys()}
    where_parts = [f"{date_expr} BETWEEN DATE_SUB(CURRENT_DATE(), 29) AND CURRENT_DATE()"]
    if has_end_at and date_col.upper() != "__START_AT":
        where_parts.append(f"{_bt('__END_AT')} IS NULL")
    return where_parts


def _build_step2_profile_query(
    fqn: str,
    date_col: str,
    top_level_schema: dict,
    col_config: dict,
) -> str:
    where_parts = _step2_scope_where_parts(
        fqn=fqn,
        date_col=date_col,
        top_level_schema=top_level_schema,
        require_date=True,
    )

    cte = f"""
        WITH scoped AS (
            SELECT *
            FROM {fqn}
            WHERE {' AND '.join(where_parts)}
        )
    """

    selects = []
    for cname, cfg in (col_config or {}).items():
        if bool(cfg.get("is_complex")):
            continue
        dtype = str(cfg.get("dtype") or "STRING")
        norm = _dtype_norm(dtype)
        root = path_root(cname)
        root_dtype = (top_level_schema or {}).get(root)
        from_clause, value_expr = nested_sql_source("scoped", cname, root_dtype)
        numeric_expr = f"TRY_CAST({value_expr} AS DOUBLE)" if _dtype_is_numeric(norm) else None
        is_string_expr = norm in {"STRING", "VARCHAR", "CHAR"}

        if numeric_expr:
            min_expr = f"MIN({numeric_expr})"
            max_expr = f"MAX({numeric_expr})"
            p001_expr = f"PERCENTILE_APPROX({numeric_expr}, 0.001)"
            p999_expr = f"PERCENTILE_APPROX({numeric_expr}, 0.999)"
        else:
            min_expr = "CAST(NULL AS DOUBLE)"
            max_expr = "CAST(NULL AS DOUBLE)"
            p001_expr = "CAST(NULL AS DOUBLE)"
            p999_expr = "CAST(NULL AS DOUBLE)"

        distinct_values_expr = "CAST(ARRAY() AS ARRAY<STRING>)"
        if norm in {"STRING", "VARCHAR", "CHAR", "BOOLEAN"} or _dtype_is_integer(norm):
            distinct_values_expr = (
                f"SLICE(SORT_ARRAY(COLLECT_SET(CAST({value_expr} AS STRING))), 1, 50)"
            )
        date_parse_success_expr = "CAST(NULL AS BIGINT)"
        if is_string_expr:
            date_parse_success_expr = (
                "SUM(CASE WHEN "
                f"{value_expr} IS NOT NULL AND "
                f"(TRY_TO_DATE(CAST({value_expr} AS STRING)) IS NOT NULL "
                f"OR TRY_TO_TIMESTAMP(CAST({value_expr} AS STRING)) IS NOT NULL) "
                "THEN 1 ELSE 0 END)"
            )

        selects.append(
            f"""
            SELECT column_name, row_count, null_count, approx_distinct, min_value, max_value, p001, p999, date_parse_success_count,
                   CASE WHEN approx_distinct <= 50 THEN distinct_values ELSE CAST(ARRAY() AS ARRAY<STRING>) END AS distinct_values
            FROM (
                SELECT
                    {_sql_str(cname)} AS column_name,
                    COUNT(1) AS row_count,
                    SUM(CASE WHEN {value_expr} IS NULL THEN 1 ELSE 0 END) AS null_count,
                    APPROX_COUNT_DISTINCT({value_expr}) AS approx_distinct,
                    {min_expr} AS min_value,
                    {max_expr} AS max_value,
                    {p001_expr} AS p001,
                    {p999_expr} AS p999,
                    {date_parse_success_expr} AS date_parse_success_count,
                    {distinct_values_expr} AS distinct_values
                FROM {from_clause}
            ) s
            """
        )

    if not selects:
        raise ValueError("No simple columns available for profiling.")
    return cte + "\n" + "\nUNION ALL\n".join(selects)


def _profile_step2_columns(
    fqn: str,
    date_col: str,
    top_level_schema: dict,
    col_config: dict,
) -> tuple:
    cached = _get_cached_column_profile(fqn, date_col)
    if cached is not None:
        return cached, ""

    sql = _build_step2_profile_query(fqn, date_col, top_level_schema, col_config)
    try:
        execute_query(f"EXPLAIN {sql}")
        execute_query(f"SELECT * FROM ({sql}) profile_preview LIMIT 1")
    except Exception as e:
        logger.warning("Step 2 profile planning failed for %s: %s", fqn, str(e))
        logger.warning("Step 2 profile SQL for %s:\n%s", fqn, sql)
        return {}, str(e)

    try:
        df = execute_query(sql)
        prof = _normalize_profile_rows(df)
        _set_cached_column_profile(fqn, date_col, prof)
        return prof, ""
    except Exception as e:
        logger.warning("Step 2 profiling failed for %s: %s", fqn, str(e))
        logger.warning("Step 2 profile SQL for %s:\n%s", fqn, sql)
        return {}, str(e)


def _compute_numeric_range_from_table(
    fqn: str,
    date_col: str,
    top_level_schema: dict,
    column_name: str,
    dtype: str,
):
    if not _dtype_is_numeric(dtype):
        return {}, ""

    where_parts = _step2_scope_where_parts(
        fqn=fqn,
        date_col=date_col,
        top_level_schema=top_level_schema or {},
        require_date=False,
    )
    where_clause = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
    cte = f"""
        WITH scoped AS (
            SELECT *
            FROM {fqn}
            {where_clause}
        )
    """
    root = path_root(column_name)
    root_dtype = (top_level_schema or {}).get(root)
    from_clause, value_expr = nested_sql_source("scoped", column_name, root_dtype)
    numeric_expr = f"TRY_CAST({value_expr} AS DOUBLE)"
    sql = f"""
        {cte}
        SELECT
            MIN({numeric_expr}) AS min_value,
            MAX({numeric_expr}) AS max_value
        FROM {from_clause}
    """
    try:
        execute_query(f"EXPLAIN {sql}")
        df = execute_query(sql)
    except Exception as e:
        logger.warning("Step 2 Numeric Range fallback query failed for %s.%s: %s", fqn, column_name, str(e))
        logger.warning("Step 2 Numeric Range fallback SQL for %s.%s:\n%s", fqn, column_name, sql)
        return {}, str(e)

    if df is None or df.empty:
        return {}, "No results from Numeric Range query."
    row = df.iloc[0].to_dict()
    observed_profile = {
        "min_value": _safe_float(row.get("min_value")),
        "max_value": _safe_float(row.get("max_value")),
    }
    return _auto_numeric_range_params(column_name, observed_profile), ""


def _apply_profile_suggestion_to_column(
    cname: str,
    cfg: dict,
    profile: dict,
    selected_date_col: str = "",
    table_meta: dict = None,
    fqn: str = "",
    top_level_schema: dict = None,
):
    dtype = str(cfg.get("dtype") or "STRING")
    allowed_list = get_available_checks_for_dtype(
        dtype,
        cname,
        profile=profile,
        selected_date_col=selected_date_col,
    )
    allowed = set(allowed_list)
    params = dict(cfg.get("check_parameters") or {})
    cfg["profile_excluded_checks"] = []
    checks_source = str(cfg.get("checks_source") or "default").strip().lower()
    if checks_source not in {"default", "saved", "user"}:
        checks_source = "default"
    cfg["checks_source"] = checks_source

    null_pct = _safe_float(profile.get("null_pct"))
    distinct_ratio = _safe_float(profile.get("distinct_ratio")) or 0.0

    if checks_source == "default":
        base_checks = get_default_checks_for_dtype(
            dtype,
            cname,
            profile=profile,
            selected_date_col=selected_date_col,
        )
    else:
        base_checks = list(cfg.get("checks") or [])
    selected = [c for c in base_checks if c in allowed]
    profile_notes = []
    if null_pct is not None and null_pct >= 100.0:
        profile_notes.append("always empty in the last 30 days")
    norm = _dtype_norm(dtype)
    is_id_like = _is_id_like_column(cname) and (norm in {"STRING", "VARCHAR", "CHAR", "INT", "BIGINT"} or _dtype_is_integer(norm))
    if is_id_like and distinct_ratio >= 0.99 and (null_pct is None or null_pct < 100.0):
        profile_notes.append("unique per row — use Volume Anomaly")

    domain_params = _auto_domain_params(profile)
    range_params = _auto_numeric_range_params(cname, profile)
    dist_params = _auto_distribution_params(cname, profile)
    sample_values = _normalize_domain_values((profile or {}).get("distinct_values") or [])
    requires_samples = {"FORMAT_PATTERN", "DATE_VALIDITY"} & set(selected)
    if requires_samples and len(sample_values) < 20:
        fetched = _fetch_distinct_sample_values(
            fqn=fqn or str((table_meta or {}).get("fqn") or ""),
            date_col=selected_date_col,
            top_level_schema=top_level_schema or dict((table_meta or {}).get("top_level_schema") or {}),
            column_name=cname,
            limit=1000,
        )
        if fetched:
            sample_values = fetched
    format_params = _infer_format_pattern_params(cname, sample_values)
    date_params = _infer_date_validity_params(dtype, sample_values)
    ref_params = _infer_referential_integrity_params(cname, table_meta or {})
    is_date_candidate = (
        str(cname or "").strip().lower() == str(selected_date_col or "").strip().lower()
        or _column_leaf(cname).lower() in {"date", "business_date", "event_date"}
    )
    if not date_params and is_date_candidate:
        date_params = {"format": "AUTO"}

    if checks_source == "default":
        if date_params and "DATE_VALIDITY" in allowed and "DATE_VALIDITY" not in selected:
            selected.append("DATE_VALIDITY")
        if format_params and "FORMAT_PATTERN" in allowed and "FORMAT_PATTERN" not in selected:
            selected.append("FORMAT_PATTERN")
        if ref_params and "REFERENTIAL_INTEGRITY" in allowed and "REFERENTIAL_INTEGRITY" not in selected:
            selected.append("REFERENTIAL_INTEGRITY")
        if dist_params and "DISTRIBUTION_DRIFT" in allowed and "DISTRIBUTION_DRIFT" not in selected:
            selected.append("DISTRIBUTION_DRIFT")

    cfg["profile_few_values"] = _profile_few_values(profile)
    cfg["profile_has_numeric"] = _profile_has_numeric(profile)
    cfg["profile_approx_distinct"] = _safe_int((profile or {}).get("approx_distinct"))
    cfg["profile_min_value"] = _safe_float((profile or {}).get("min_value"))
    cfg["profile_max_value"] = _safe_float((profile or {}).get("max_value"))
    cfg["profile_domain_values"] = list((domain_params.get("valid_values") or []))
    cfg["profile_range_params"] = dict(range_params)
    cfg["profile_sample_values"] = sample_values[:1000]
    cfg["profile_format_params"] = dict(format_params)
    cfg["profile_date_params"] = dict(date_params)
    cfg["profile_ref_params"] = dict(ref_params)
    cfg["profile_distribution_params"] = dict(dist_params)

    if "CATEGORICAL_DOMAIN" in selected and domain_params:
        params["CATEGORICAL_DOMAIN"] = domain_params
    elif "CATEGORICAL_DOMAIN" not in selected:
        params.pop("CATEGORICAL_DOMAIN", None)
    elif "CATEGORICAL_DOMAIN" in selected and not domain_params:
        cfg["profile_excluded_checks"].append("CATEGORICAL_DOMAIN")
        selected = [c for c in selected if c != "CATEGORICAL_DOMAIN"]
        params.pop("CATEGORICAL_DOMAIN", None)
        profile_notes.append("Categorical Domain excluded: too many or unstable values.")

    if "NUMERIC_RANGE" in selected and range_params:
        params["NUMERIC_RANGE"] = range_params
    elif "NUMERIC_RANGE" not in selected:
        params.pop("NUMERIC_RANGE", None)
    elif "NUMERIC_RANGE" in selected and not range_params:
        cfg["profile_excluded_checks"].append("NUMERIC_RANGE")
        selected = [c for c in selected if c != "NUMERIC_RANGE"]
        params.pop("NUMERIC_RANGE", None)
        profile_notes.append("Numeric Range excluded: could not infer min/max bounds.")

    if "FORMAT_PATTERN" in selected and format_params:
        params["FORMAT_PATTERN"] = format_params
    elif "FORMAT_PATTERN" not in selected:
        params.pop("FORMAT_PATTERN", None)
    else:
        cfg["profile_excluded_checks"].append("FORMAT_PATTERN")
        selected = [c for c in selected if c != "FORMAT_PATTERN"]
        params.pop("FORMAT_PATTERN", None)
        profile_notes.append("Format Pattern excluded: no stable regex pattern inferred.")

    if "DATE_VALIDITY" in selected and date_params:
        params["DATE_VALIDITY"] = date_params
    elif "DATE_VALIDITY" not in selected:
        params.pop("DATE_VALIDITY", None)
    else:
        cfg["profile_excluded_checks"].append("DATE_VALIDITY")
        selected = [c for c in selected if c != "DATE_VALIDITY"]
        params.pop("DATE_VALIDITY", None)
        profile_notes.append("Date Validity excluded: values do not match a consistent date format.")

    if "REFERENTIAL_INTEGRITY" in selected and ref_params:
        params["REFERENTIAL_INTEGRITY"] = ref_params
    elif "REFERENTIAL_INTEGRITY" not in selected:
        params.pop("REFERENTIAL_INTEGRITY", None)
    else:
        cfg["profile_excluded_checks"].append("REFERENTIAL_INTEGRITY")
        selected = [c for c in selected if c != "REFERENTIAL_INTEGRITY"]
        params.pop("REFERENTIAL_INTEGRITY", None)
        profile_notes.append("Referential Integrity excluded: no sister table reference inferred.")

    if "DISTRIBUTION_DRIFT" in selected and dist_params:
        params["DISTRIBUTION_DRIFT"] = dist_params
    elif "DISTRIBUTION_DRIFT" not in selected:
        params.pop("DISTRIBUTION_DRIFT", None)
    else:
        cfg["profile_excluded_checks"].append("DISTRIBUTION_DRIFT")
        selected = [c for c in selected if c != "DISTRIBUTION_DRIFT"]
        params.pop("DISTRIBUTION_DRIFT", None)
        profile_notes.append("Distribution Drift excluded: insufficient numeric spread for bins.")

    cfg["checks"] = [c for c in allowed_list if c in selected]
    cfg["profile_excluded_checks"] = sorted(set(cfg["profile_excluded_checks"]))
    cfg["profile_note"] = " | ".join(profile_notes)

    cfg["check_parameters"] = {
        k: v
        for k, v in params.items()
        if k in {
            "CATEGORICAL_DOMAIN",
            "NUMERIC_RANGE",
            "FORMAT_PATTERN",
            "DATE_VALIDITY",
            "REFERENTIAL_INTEGRITY",
            "DISTRIBUTION_DRIFT",
            "CROSS_COLUMN_CONSISTENCY",
        }
    }


def suggest_column_checks_from_profile(
    column_name: str,
    dtype: str,
    profile: dict,
    selected_date_column: str = "",
    table_meta: dict = None,
) -> dict:
    cfg = {
        "dtype": dtype,
        "checks": get_default_checks_for_dtype(
            dtype,
            column_name,
            profile=profile,
            selected_date_col=selected_date_column,
        ),
        "check_parameters": {},
        "profile_note": "",
        "enabled": True,
        "is_complex": is_complex_dtype(dtype),
        "checks_source": "default",
    }
    _apply_profile_suggestion_to_column(
        column_name,
        cfg,
        profile or {},
        selected_date_col=selected_date_column,
        table_meta=table_meta or {},
        fqn=str((table_meta or {}).get("fqn") or ""),
        top_level_schema=dict((table_meta or {}).get("top_level_schema") or {}),
    )
    available = [
        c
        for c in get_available_checks_for_dtype(
            dtype,
            column_name,
            profile=profile,
            selected_date_col=selected_date_column,
        )
        if c not in set(cfg.get("profile_excluded_checks") or [])
    ]
    return {
        "checks": list(cfg.get("checks") or []),
        "check_parameters": dict(cfg.get("check_parameters") or {}),
        "profile_note": str(cfg.get("profile_note") or ""),
        "locked": False,
        "available_checks": available,
    }


def normalize_dtype(dtype: str) -> str:
    norm = (dtype or "STRING").upper().split("(")[0].strip()
    # Preserve STRUCT<...>, MAP<...>, ARRAY<...> as their base type
    base = (dtype or "STRING").upper().split("<")[0].split("(")[0].strip()
    if base in COMPLEX_TYPES:
        return base
    return norm


def _strip_type_suffix(dtype: str) -> str:
    """
    Remove trailing qualifiers that break dtype->default-check mapping,
    e.g. "INT NOT NULL" -> "INT".
    """
    raw = (dtype or "").strip()
    up = raw.upper()
    for token in (" NOT NULL", " COMMENT"):
        idx = up.find(token)
        if idx >= 0:
            return raw[:idx].strip()
    return raw


def _split_top_level(expr: str, sep: str = ",") -> list:
    """
    Splits a type expression by separator only at depth 0 for <...> nesting.
    """
    parts = []
    chunk = []
    depth = 0

    for ch in (expr or ""):
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)

        if ch == sep and depth == 0:
            part = "".join(chunk).strip()
            if part:
                parts.append(part)
            chunk = []
            continue

        chunk.append(ch)

    tail = "".join(chunk).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_struct_fields(dtype: str) -> list:
    """
    Parses STRUCT<field:type,...> into [(field, type), ...].
    """
    raw = (dtype or "").strip()
    raw_upper = raw.upper()
    if not raw_upper.startswith("STRUCT<") or not raw.endswith(">"):
        return []

    inner = raw[raw.find("<") + 1:-1]
    fields = []

    for item in _split_top_level(inner, sep=","):
        if not item:
            continue

        depth = 0
        split_at = None
        for i, ch in enumerate(item):
            if ch == "<":
                depth += 1
            elif ch == ">":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                split_at = i
                break

        if split_at is None:
            bits = item.split(None, 1)
            if len(bits) != 2:
                continue
            field_name, field_dtype = bits[0], bits[1]
        else:
            field_name = item[:split_at]
            field_dtype = item[split_at + 1:]

        field_name = field_name.strip().strip("`")
        field_dtype = _strip_type_suffix(field_dtype.strip())
        if field_name:
            fields.append((field_name, field_dtype or "STRING"))

    return fields


def _array_element_type(dtype: str) -> str:
    raw = (dtype or "").strip()
    raw_upper = raw.upper()
    if raw_upper.startswith("ARRAY<") and raw.endswith(">"):
        return _strip_type_suffix(raw[raw.find("<") + 1:-1].strip())
    return ""


def expand_nested_columns(
    column_name: str,
    dtype: str,
    depth: int = 1,
    max_depth: int = 3,
    root_parent: str = None,
    sql_path: str = None,
) -> list:
    """
    Expands nested STRUCT and ARRAY<STRUCT> columns into selectable child paths.
    """
    nested = []
    raw_dtype = _strip_type_suffix((dtype or "").strip())
    raw_upper = raw_dtype.upper()
    root_parent = root_parent or column_name
    sql_path = sql_path or column_name

    if depth > max_depth:
        return nested

    if raw_upper.startswith("STRUCT<") and raw_dtype.endswith(">"):
        for child_name, child_dtype in _parse_struct_fields(raw_dtype):
            child_dtype = _strip_type_suffix(child_dtype)
            child_path = f"{column_name}.{child_name}"
            child_sql_path = f"{sql_path}.{child_name}"
            if is_complex_dtype(child_dtype):
                nested.extend(
                    expand_nested_columns(
                        child_path,
                        child_dtype,
                        depth=depth + 1,
                        max_depth=max_depth,
                        root_parent=root_parent,
                        sql_path=child_sql_path,
                    )
                )
            else:
                nested.append({
                    "name"         : child_path,
                    "dtype"        : child_dtype,
                    "sql_path"     : child_sql_path,
                    "parent_column": root_parent,
                    "nest_depth"   : depth,
                    "is_nested"    : True,
                })
        return nested

    elem_dtype = _array_element_type(raw_dtype)
    if not elem_dtype:
        return nested

    lineage_parent = f"{column_name}.items"

    if elem_dtype.upper().startswith("STRUCT<") and elem_dtype.endswith(">"):
        for child_name, child_dtype in _parse_struct_fields(elem_dtype):
            child_dtype = _strip_type_suffix(child_dtype)
            child_path = f"{lineage_parent}.{child_name}"
            child_sql_path = f"{lineage_parent}.{child_name}"
            if is_complex_dtype(child_dtype):
                nested.extend(
                    expand_nested_columns(
                        child_path,
                        child_dtype,
                        depth=depth + 1,
                        max_depth=max_depth,
                        root_parent=root_parent,
                        sql_path=child_sql_path,
                    )
                )
            else:
                nested.append({
                    "name"         : child_path,
                    "dtype"        : child_dtype,
                    "sql_path"     : child_sql_path,
                    "parent_column": root_parent,
                    "nest_depth"   : depth,
                    "is_nested"    : True,
                })
        return nested

    # ARRAY<primitive> -> expose a configurable leaf as parent.items
    if not is_complex_dtype(elem_dtype):
        nested.append({
            "name"         : lineage_parent,
            "dtype"        : elem_dtype,
            "sql_path"     : lineage_parent,
            "parent_column": root_parent,
            "nest_depth"   : depth,
            "is_nested"    : True,
        })
        return nested

    # ARRAY<ARRAY<...>> -> recurse using chained .items lineage.
    nested.extend(
        expand_nested_columns(
            lineage_parent,
            elem_dtype,
            depth=depth + 1,
            max_depth=max_depth,
            root_parent=root_parent,
            sql_path=lineage_parent,
        )
    )
    return nested

    return nested


def build_sql_column_expr(column_name: str) -> str:
    """
    Builds a backtick-safe SQL expression for dotted nested column paths.
    """
    parts = [p.strip() for p in str(column_name or "").split(".") if p.strip()]
    if not parts:
        return "NULL"
    return ".".join([f"`{p.replace('`', '')}`" for p in parts])


def _find_col(df, candidates, fallback_idx=0):
    cols_lower = {c.lower(): c for c in df.columns}
    for candidate in candidates:
        if candidate.lower() in cols_lower:
            return cols_lower[candidate.lower()]
    return df.columns[fallback_idx]


# ── Progress bar ───────────────────────────────────────────────────────────

def build_progress_bar(current_step: int) -> html.Div:
    steps = []
    for i, s in enumerate(STEPS):
        num     = s["num"]
        label   = s["label"]
        is_done = num < current_step
        is_curr = num == current_step

        if is_done:
            circle_style = {
                "width"          : "36px",
                "height"         : "36px",
                "borderRadius"   : "50%",
                "backgroundColor": STEP_COMPLETE,
                "color"          : "#fff",
                "display"        : "flex",
                "alignItems"     : "center",
                "justifyContent" : "center",
                "fontWeight"     : "700",
                "fontSize"       : "14px",
                "margin"         : "0 auto 6px",
            }
            circle_content = "✓"
        elif is_curr:
            circle_style = {
                "width"          : "36px",
                "height"         : "36px",
                "borderRadius"   : "50%",
                "backgroundColor": STEP_ACTIVE,
                "color"          : "#fff",
                "display"        : "flex",
                "alignItems"     : "center",
                "justifyContent" : "center",
                "fontWeight"     : "700",
                "fontSize"       : "14px",
                "margin"         : "0 auto 6px",
            }
            circle_content = str(num)
        else:
            circle_style = {
                "width"          : "36px",
                "height"         : "36px",
                "borderRadius"   : "50%",
                "backgroundColor": "#eceff4",
                "color"          : STEP_INACTIVE,
                "display"        : "flex",
                "alignItems"     : "center",
                "justifyContent" : "center",
                "fontWeight"     : "700",
                "fontSize"       : "14px",
                "margin"         : "0 auto 6px",
            }
            circle_content = str(num)

        label_color = (
            STEP_COMPLETE if is_done else
            STEP_ACTIVE   if is_curr else
            STEP_INACTIVE
        )

        steps.append(html.Div([
            html.Div(circle_content, style=circle_style),
            html.Div(
                label,
                style={
                    "fontSize"  : "11px",
                    "color"     : label_color,
                    "fontWeight": "600" if is_curr else "400",
                    "textAlign" : "center",
                }
            )
        ], style={"textAlign": "center", "flex": "1"}))

        if i < len(STEPS) - 1:
            line_color = (
                STEP_COMPLETE if num < current_step else "#d1d5db"
            )
            steps.append(html.Div(style={
                "flex"           : "0 0 40px",
                "height"         : "2px",
                "backgroundColor": line_color,
                "marginTop"      : "17px",
                "marginBottom"   : "auto",
            }))

    return html.Div(
        steps,
        style={
            "display"     : "flex",
            "alignItems"  : "flex-start",
            "marginBottom": "32px",
        }
    )


# ── Nav buttons ────────────────────────────────────────────────────────────

def _nav_buttons(step: int, show_back: bool = True) -> dbc.Row:
    """
    Renders visible buttons with -visible suffix IDs.
    These sync to hidden persistent buttons via bridge callbacks.
    """
    back_btn = dbc.Button(
        "← Back",
        id      = f"ob-back-{step}-visible",
        color   = "light",
        outline = True,
        style   = {
            "color"      : TEXT_PRIMARY,
            "borderColor": BORDER_COLOR,
            "marginRight": "12px",
        },
    ) if show_back else html.Div()

    next_label = "Next →" if step < 5 else "Review →"

    return dbc.Row([
        dbc.Col([
            back_btn,
            dbc.Button(
                next_label,
                id    = f"ob-next-{step}-visible",
                color = "primary",
                style = {
                    "fontWeight": "600",
                    "padding"   : "8px 24px",
                },
            ),
        ], className="d-flex align-items-center"),
    ], className="mt-4")


# ── Layout ─────────────────────────────────────────────────────────────────

def layout(fqn=None, mode=None, **kwargs):
    return html.Div(id="ob-wizard-page", children=[
        dcc.Location(id="ob-page-url", refresh=False),

        # Fixed page background
        html.Div(style={
            "position"       : "fixed",
            "top"            : 0,
            "left"           : 0,
            "right"          : 0,
            "bottom"         : 0,
            "backgroundColor": "transparent",
            "zIndex"         : -1,
        }),

        # ── Stores ────────────────────────────────────────────────────────
        dcc.Store(id="ob-step",         data=1),
        dcc.Store(id="ob-table-meta",   data={}),
        dcc.Store(id="ob-col-config",   data={}),
        dcc.Store(id="ob-table-checks", data={}),
        dcc.Store(id="ob-baseline",     data={}),
        dcc.Store(id="ob-original-config", data={}),
        dcc.Store(id="ob-exec-status",  data={}),
        dcc.Store(id="ob-date-col-advice", data={}),
        dcc.Store(id="ob-date-col-selection", data={}),
        dcc.Interval(id="ob-date-col-poll", interval=1000, disabled=True),

        # ── Persistent hidden components ───────────────────────────────────
        # These always exist in the DOM so Dash can register callbacks.
        # Visible counterparts (rendered dynamically in steps) sync
        # their values/clicks to these via bridge callbacks.
        html.Div([

            # ── Navigation buttons — hidden persistent versions ────────────
            dbc.Button(id="ob-next-1",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-next-2",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-next-3",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-next-4",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-next-5",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-back-2",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-back-3",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-back-4",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-back-5",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-back-6",        n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-execute-btn",   n_clicks=0,
                       style={"display": "none"}),
            dbc.Button(id="ob-restart-btn",   n_clicks=0,
                       style={"display": "none"}),
            dbc.RadioItems(
                id="ob-baseline-mode",
                options=[
                    {"label": "Automatic (recommended)", "value": "AUTOMATIC"},
                    {"label": "Custom dates", "value": "CUSTOM"},
                ],
                value="AUTOMATIC",
                style={"display": "none"},
            ),
            dbc.Modal(
                [
                    dbc.ModalHeader(dbc.ModalTitle("Table Already Registered")),
                    dbc.ModalBody(id="ob-registered-modal-body"),
                    dbc.ModalFooter(
                        [
                            dbc.Button(
                                "Go to Onboarding History",
                                id="ob-registered-modal-go",
                                href="/onboarding-history",
                                color="primary",
                            ),
                            dbc.Button(
                                "Close",
                                id="ob-registered-modal-close",
                                color="secondary",
                            ),
                        ]
                    ),
                ],
                id="ob-registered-modal",
                is_open=False,
                centered=True,
            ),
            dcc.DatePickerRange(
                id="ob-baseline-range",
                start_date=None,
                end_date=None,
                style={"display": "none"},
            ),

        ], style={"display": "none"}),

        # ── Execution progress modal ───────────────────────────────────────
        dbc.Modal([
            dbc.ModalHeader(
                html.Div([
                    html.Span(
                        "🚀 Onboarding Table",
                        style={
                            "fontWeight": "700",
                            "color"     : TEXT_HEADING,
                            "fontSize"  : "18px",
                        }
                    ),
                ]),
                close_button=True,
            ),
            dbc.ModalBody([
                dcc.Loading(
                    id             = "ob-exec-loading",
                    type           = "circle",
                    color          = STEP_ACTIVE,
                    overlay_style  = {
                        "visibility": "visible",
                        "filter"    : "blur(1px)"
                    },
                    custom_spinner = html.Div([
                        dbc.Spinner(color="primary", size="lg"),
                        html.P(
                            "Onboarding in progress…",
                            style={
                                "color"     : TEXT_PRIMARY,
                                "fontWeight": "600",
                                "fontSize"  : "15px",
                                "marginTop" : "16px",
                            }
                        ),
                        html.P(
                            "Registering table, columns, validations "
                            "and computing baselines. "
                            "This may take 30-60 seconds.",
                            style={
                                "color"   : TEXT_MUTED,
                                "fontSize": "13px",
                            }
                        ),
                    ], style={"textAlign": "center", "padding": "40px 20px"}),
                    children = html.Div(id="ob-exec-modal-body"),
                ),
            ]),
        ],
            id                 = "ob-exec-modal",
            is_open            = False,
            centered           = True,
            backdrop           = True,
            size               = "lg",
            style              = {"fontFamily": "inherit"},
            content_class_name = "ob-exec-modal-content",
        ),

        # ── Visible content wrapper ────────────────────────────────────────
        html.Div([

            # Header
            html.Div([
                html.H2(
                    "Table Onboarding Wizard",
                    style={
                        "color"       : TEXT_HEADING,
                        "fontWeight"  : "700",
                        "marginBottom": "4px",
                    }
                ),
                html.P(
                    "Register a new table for automated data quality "
                    "monitoring in 5 guided steps.",
                    style={**MUTED_STYLE, "fontSize": "14px"}
                ),
            ], style={"marginBottom": "32px", "paddingTop": "24px"}),

            # Progress bar
            html.Div(id="ob-progress-bar"),

            # Alert
            html.Div(id="ob-schema-alert", className="mb-3"),
            html.Div(id="ob-alert", className="mb-3"),

            # Step content (with loading overlay — keeps content visible)
            dcc.Loading(
                id="ob-step-loading",
                type="circle",
                color=STEP_ACTIVE,
                target_components={"ob-step-content": "children"},
                overlay_style={
                    "visibility": "visible",
                    "opacity"   : 0.4,
                    "filter"    : "blur(1px)",
                },
                children=html.Div(id="ob-step-content"),
            ),

        ], style={**WIZARD_WIDTH, "padding": "0 16px 60px"}),

    ], style={"backgroundColor": "transparent", "minHeight": "100vh"})


def _section(title: str, hint: str, children: list, num=None, **kw) -> html.Div:
    """One visually grouped block of a wizard step: numbered header + body."""
    badge = html.Span(str(num), className="ob-section-num") if num is not None else None
    return html.Div([
        html.Div([
            *([badge] if badge else []),
            html.Div([
                html.Div(title, className="ob-section-title"),
                html.Div(hint, className="ob-section-hint") if hint else None,
            ]),
        ], className="ob-section-head"),
        html.Div(children, className="ob-section-body"),
    ], className="ob-section", **kw)


# ── Step 1 — Table Details ─────────────────────────────────────────────────

def build_step1(prefill: dict = None) -> html.Div:
    p = prefill or {}
    is_modify = str(p.get("mode") or "").lower() == "modify"
    fqn = (
        f"{p.get('catalog', '')}.{p.get('schema', '')}.{p.get('table_name', '')}"
    ).strip(".")
    schema_options = []
    table_options = []
    date_options = []
    if is_modify:
        schema_val = str(p.get("schema") or "").strip()
        table_val = str(p.get("table_name") or "").strip()
        if schema_val:
            schema_options = [{"label": schema_val, "value": schema_val}]
        if table_val:
            table_options = [{"label": table_val, "value": table_val}]
        top_level_schema = dict(p.get("top_level_schema") or {})
        date_options = date_advisor.dropdown_options({
            "candidates": date_advisor.candidates_for(
                date_advisor.Metadata(top_level_schema), p.get("date_column")
            ),
        })
    return html.Div([
        html.Div([
            html.H4(
                "Step 1 — Table Details",
                style={"color": TEXT_HEADING, "fontWeight": "700",
                       "marginBottom": "4px"}
            ),
            html.P(
                "Select the table you want to onboard and provide "
                "its operational metadata.",
                style=MUTED_STYLE
            ),
        ], style={"marginBottom": "24px"}),
        dbc.Alert(
            [html.Strong("Modifying: "), html.Span(fqn)],
            color="info",
            className="py-2 mb-3",
            style={"display": "block" if is_modify else "none"},
        ),

        _section("Source table", "Which table do you want to onboard?", [
            dbc.Row([
                dbc.Col([
                    html.Label("Catalog", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id          = "ob-catalog",
                        options     = [],
                        placeholder = "Loading catalogs…",
                        value       = p.get("catalog"),
                        clearable   = False,
                        disabled    = is_modify,
                        className   = "ob-dropdown",
                    ),
                ], md=6),
                dbc.Col([
                    html.Label("Schema", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id          = "ob-schema",
                        options     = schema_options,
                        placeholder = "Select catalog first…",
                        value       = p.get("schema"),
                        clearable   = False,
                        disabled    = is_modify,
                        className   = "ob-dropdown",
                    ),
                ], md=6),
            ], className="mb-3"),

            dbc.Row([
                dbc.Col([
                    html.Label("Table", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id          = "ob-table",
                        options     = table_options,
                        placeholder = "Select schema first…",
                        value       = p.get("table_name"),
                        clearable   = False,
                        disabled    = is_modify,
                        className   = "ob-dropdown",
                    ),
                ], md=12),
            ], className="mb-3"),

        ], num=1),

        _section("Data profile", "How this table is loaded. This decides how it is checked.", [
            dbc.Row([
                dbc.Col([
                    html.Label("Data Layer", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id        = "ob-layer",
                        options   = [
                            {"label": "BRONZE", "value": "BRONZE"},
                            {"label": "SILVER", "value": "SILVER"},
                            {"label": "GOLD",   "value": "GOLD"},
                        ],
                        value     = p.get("layer", "BRONZE"),
                        clearable = False,
                        className = "ob-dropdown",
                    ),
                ], md=4),
                dbc.Col([
                    html.Label("Ingestion Type", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id        = "ob-ingestion-type",
                        options   = [
                            {"label": "FILE",        "value": "FILE"},
                            {"label": "CDC",         "value": "CDC"},
                            {"label": "API",         "value": "API"},
                            {"label": "AUTOLOADER",  "value": "AUTOLOADER"},
                            {"label": "BATCH",       "value": "BATCH"},
                            {"label": "STREAMING",   "value": "STREAMING"},
                        ],
                        value     = p.get("ingestion_type", "FILE"),
                        clearable = False,
                        className = "ob-dropdown",
                    ),
                ], md=4),
                dbc.Col([
                    html.Label("Frequency", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id        = "ob-frequency",
                        options   = [
                            {"label": "DAILY",        "value": "DAILY"},
                            {"label": "HOURLY",       "value": "HOURLY"},
                            {"label": "NEAR_REALTIME","value": "NEAR_REALTIME"},
                            {"label": "BATCH",        "value": "BATCH"},
                            {"label": "WEEKLY",       "value": "WEEKLY"},
                        ],
                        value     = p.get("ingestion_frequency", "DAILY"),
                        clearable = False,
                        className = "ob-dropdown",
                    ),
                ], md=4),
            ], className="mb-3"),

        ], num=2),

        _section("Baseline and ownership", "The date column sets the baseline window; the owner gets alerts.", [
            dbc.Row([
                dbc.Col([
                    html.Label("Date Column", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id          = "ob-date-col",
                        options     = date_options,
                        placeholder = "Select table first…",
                        value       = p.get("date_column"),
                        clearable   = False,
                        className   = "ob-dropdown",
                    ),
                    html.Small(
                        "Date/timestamp column for baseline window. "
                        "Also detects date-like STRING columns. "
                        "Choose 'No date column' to baseline "
                        "over the full table.",
                        style=MUTED_STYLE
                    ),
                    html.Div([
                        html.Div(
                            id="ob-date-col-note",
                            style={"minHeight": "0"},
                        ),
                        html.Div(
                            [
                                dbc.Spinner(size="sm", color="secondary", spinner_style={"marginRight": "6px"}),
                                html.Small("Checking date columns…", style=MUTED_STYLE),
                            ],
                            id="ob-date-col-checking",
                            style={"display": "none", "minHeight": "22px", "alignItems": "center"},
                        ),
                    ], style={"marginTop": "8px"}),
                    html.Button(
                        "Check again", id="ob-date-col-check-again", n_clicks=0,
                        className="btn btn-link p-0", style={"fontSize": "12px"},
                    ),
                ], md=6),
                dbc.Col([
                    dbc.Row([
                        dbc.Col([
                            html.Label("Owner Email", style=LABEL_STYLE),
                            dbc.Input(
                                id          = "ob-owner",
                                placeholder = "e.g. s115118@8451.com",
                                value       = p.get("owner_email", ""),
                                type        = "email",
                                style       = {
                                    "backgroundColor": "#fafbfc",
                                    "color"          : TEXT_PRIMARY,
                                    "border"         : f"1px solid {BORDER_COLOR}",
                                },
                            ),
                        ], md=12),
                    ], className="mb-2"),
                    dbc.Row([
                        dbc.Col([
                            html.Label("Validation lag (days)", style=LABEL_STYLE),
                            dbc.Input(
                                id="ob-validation-lag-days",
                                type="number",
                                min=0,
                                step=1,
                                value=int(p.get("validation_lag_days") or 1),
                                style={
                                    "backgroundColor": "#fafbfc",
                                    "color": TEXT_PRIMARY,
                                    "border": f"1px solid {BORDER_COLOR}",
                                },
                            ),
                            html.Small(
                                "How many days after a date the data is complete.",
                                style=MUTED_STYLE,
                            ),
                        ], md=12),
                    ]),
                ], md=6),
            ], className="mb-4"),

        ], num=3),

        _nav_buttons(step=1, show_back=False),
    ])


# ── Step 2 — Column Configuration ─────────────────────────────────────────

def build_step2(columns: list, prefill_cols: dict = None, table_meta: dict = None) -> html.Div:
    p = prefill_cols or {}
    selected_date_col = str((table_meta or {}).get("date_column") or "")
    is_modify_mode = str((table_meta or {}).get("mode") or "").lower() == "modify"

    col_map = {}
    if p:
        for cname, cfg in p.items():
            row = dict(cfg)
            row["sql_path"] = row.get("sql_path", cname)
            row.setdefault(
                "checks_source",
                "saved" if str((table_meta or {}).get("mode") or "").lower() == "modify" else "default",
            )
            if row.get("parent_column") and is_complex_dtype(row.get("dtype", "STRING")):
                continue
            col_map[cname] = row
    else:
        for col in columns:
            cname = col.get("name")
            dtype = col.get("dtype", "STRING")
            is_cplx = is_complex_dtype(dtype)
            default_warn, default_crit = _column_default_thresholds(
                dtype=dtype,
                column_name=cname,
                selected_date_col=selected_date_col,
            )
            col_map[cname] = {
                "dtype"          : dtype,
                "nullable"       : col.get("nullable", True),
                "enabled"        : False if is_cplx else True,
                "is_complex"     : is_cplx,
                "checks"         : get_default_checks_for_dtype(dtype, cname, selected_date_col=selected_date_col),
                "check_parameters": {},
                "warn_threshold" : default_warn,
                "crit_threshold" : default_crit,
                "sql_path"       : cname,
                "parent_column"  : None,
                "nest_depth"     : 0,
                "is_nested"      : False,
                "profile_note"   : "",
                "profile_domain_values": [],
                "profile_range_params": {},
                "checks_source": "default",
                "unsupported_checks": [],
                "profile_excluded_checks": [],
                "step1_date_column": selected_date_col,
            }

    if not col_map:
        return html.Div([
            warning_alert("No columns detected. Check the table name."),
            _nav_buttons(step=2, show_back=True),
        ])

    top_level_count = 0
    complex_count = 0
    nested_count = 0
    for cfg in col_map.values():
        if cfg.get("parent_column"):
            nested_count += 1
        else:
            top_level_count += 1
            if is_complex_dtype(cfg.get("dtype", "STRING")):
                complex_count += 1

    parent_to_children = {}
    for cname, cfg in col_map.items():
        parent = cfg.get("parent_column")
        if parent:
            parent_to_children.setdefault(parent, []).append(cname)

    top_level_names = [
        col.get("name") for col in columns
        if col.get("name") in col_map and not col_map[col.get("name")].get("parent_column")
    ]
    for cname, cfg in col_map.items():
        if not cfg.get("parent_column") and cname not in top_level_names:
            top_level_names.append(cname)

    def _column_row(cname: str, existing: dict, child_count: int = 0):
        dtype      = existing.get("dtype", "STRING")
        norm_dt    = normalize_dtype(dtype)
        is_cplx    = is_complex_dtype(dtype)
        is_in_array = ".items" in str(cname or "")
        available, defaults, eligibility_note = eligible_column_checks(
            path=str(cname or ""),
            dtype=dtype,
            is_in_array=is_in_array,
            profile={
                "approx_distinct": (existing or {}).get("profile_approx_distinct"),
                "distinct_values": (existing or {}).get("profile_domain_values"),
                "min_value": (existing or {}).get("profile_min_value"),
                "max_value": (existing or {}).get("profile_max_value"),
            },
            selected_date_col=selected_date_col,
        )
        excluded_checks = set(existing.get("profile_excluded_checks") or [])
        available = [c for c in available if c not in excluded_checks]
        existing_checks = existing.get("checks")
        if existing_checks:
            for check in existing_checks:
                c = canonical_check_name(check)
                if c in IMPLEMENTED_COLUMN_CHECKS and c not in available:
                    available.append(c)
        check_parameters = dict(existing.get("check_parameters") or {})
        checks_source = str(existing.get("checks_source") or "default").strip().lower()
        if existing_checks is None:
            checks = list(defaults)
        else:
            checks = [c for c in (existing_checks or []) if c in available]
            # Migration safety: older configs may have pre-selected every option.
            # Collapse those to rule-based defaults for clearer first-run UX.
            if checks_source == "default" and checks and set(checks) == set(available):
                checks = list(defaults)
        enabled    = bool(existing.get("enabled", True))
        default_warn, default_crit = _column_default_thresholds(
            dtype=dtype,
            column_name=cname,
            profile={
                "approx_distinct": (existing or {}).get("profile_approx_distinct"),
                "distinct_values": (existing or {}).get("profile_domain_values"),
                "min_value": (existing or {}).get("profile_min_value"),
                "max_value": (existing or {}).get("profile_max_value"),
            },
            selected_date_col=selected_date_col,
        )
        threshold_step = _threshold_step_for_checks(checks)
        parent_col = existing.get("parent_column")
        nest_depth = int(existing.get("nest_depth", 0) or 0)
        is_child   = bool(parent_col)
        lifecycle = str(existing.get("lifecycle") or "").lower()
        unsupported_checks = [canonical_check_name(c) for c in (existing.get("unsupported_checks") or [])]

        parent_enabled = True
        if is_child:
            parent_enabled = bool(
                col_map.get(parent_col, {}).get("enabled", True)
            )

        show_row = (not is_child) or parent_enabled
        system_col = is_system_column(cname)
        if system_col:
            enabled = False
        controls_disabled = system_col or (not enabled) or (is_child and not parent_enabled)
        type_badge = dbc.Badge(
            norm_dt.lower() if is_child else (
                f"{norm_dt} · {child_count} fields"
                if (is_cplx and child_count > 0) else (
                    f"{norm_dt} · JSON" if is_cplx else norm_dt
                )
            ),
            color="secondary" if is_child else ("info" if is_cplx else "secondary"),
            className="mt-1",
            style={
                "fontSize"       : "11px",
                "backgroundColor": "#12b886" if is_child else None,
                "color"          : "#062018" if is_child else None,
                "textTransform"  : "lowercase" if is_child else "none",
                "maxWidth"       : "fit-content",
            },
        )

        helper_text = None
        if str(existing.get("profile_note_level") or "").lower() == "error" and existing.get("profile_note"):
            helper_text = html.Small(
                str(existing.get("profile_note")),
                style={**MUTED_STYLE, "color": "#be123c", "fontSize": "12px", "display": "block", "marginTop": "2px"},
            )
        elif (not is_child) and is_cplx and child_count > 0:
            helper_text = html.Small(
                "Switch on to configure nested fields",
                style={**MUTED_STYLE, "fontSize": "12px", "display": "block", "marginTop": "2px"},
            )
        elif eligibility_note:
            helper_text = html.Small(
                eligibility_note,
                style={**MUTED_STYLE, "fontSize": "12px", "display": "block", "marginTop": "2px"},
            )
        elif existing.get("profile_note"):
            note_style = {**MUTED_STYLE, "fontSize": "12px", "display": "block", "marginTop": "2px"}
            if str(existing.get("profile_note_level") or "").lower() == "error":
                note_style["color"] = "#be123c"
            elif str(existing.get("profile_note_level") or "").lower() == "warning":
                note_style["color"] = "#f1c40f"
            helper_text = html.Small(
                str(existing.get("profile_note")),
                style=note_style,
            )

        name_block = html.Div([
            html.Div([
                html.Span(
                    cname,
                    style={
                        "fontWeight": "700" if not is_child else "600",
                        "color"     : TEXT_PRIMARY,
                        "fontSize"  : "16px" if not is_child else "15px",
                        "fontFamily": "monospace",
                        "lineHeight": "1.1",
                        "wordBreak" : "break-word",
                    },
                ),
                dbc.Badge(
                    "New" if lifecycle == "new" else "Removed",
                    color="success" if lifecycle == "new" else "danger",
                    className="ms-2",
                    style={"display": "inline-block" if lifecycle in {"new", "removed"} else "none"},
                ),
            ], style={"display": "flex", "alignItems": "center"}),
            type_badge,
            helper_text if helper_text else html.Div(),
        ])

        return html.Div([
            dbc.Row([
                dbc.Col(
                    html.Div([
                        dbc.Switch(
                            id    = {"type": "ob-col-enabled", "index": cname},
                            value = enabled,
                            label = "",
                            disabled = system_col or (is_child and not parent_enabled),
                            style={"marginTop": "4px"},
                        ),
                        html.Div(name_block, style={"minWidth": "0", "flex": "1"}),
                    ], style={"display": "flex", "gap": "12px", "alignItems": "flex-start"}),
                    md=4,
                ),

                dbc.Col([
                    dcc.Dropdown(
                        id          = {"type": "ob-col-checks", "index": cname},
                        options     = [{"label": CHECK_LABELS.get(c, c.replace("_", " ").title()), "value": c} for c in available],
                        value       = [c for c in checks if c in available],
                        multi       = True,
                        disabled    = controls_disabled,
                        placeholder = "Select check types…",
                        className   = "ob-dropdown ob-multi",
                    ),
                ], md=4),

                dbc.Col(
                    dbc.Input(
                        id          = {"type": "ob-col-warn", "index": cname},
                        placeholder = "Warning %",
                        value       = existing.get("warn_threshold", default_warn),
                        type        = "number",
                        min         = 0,
                        max         = 100,
                        step        = threshold_step,
                        disabled    = controls_disabled,
                        style       = {
                            "backgroundColor": "#fafbfc",
                            "color"          : TEXT_PRIMARY,
                            "border"         : f"1px solid {BORDER_COLOR}",
                            "fontSize"       : "13px",
                        },
                    ),
                md=2),

                dbc.Col(
                    dbc.Input(
                        id          = {"type": "ob-col-crit", "index": cname},
                        placeholder = "Critical %",
                        value       = existing.get("crit_threshold", default_crit),
                        type        = "number",
                        min         = 0,
                        max         = 100,
                        step        = threshold_step,
                        disabled    = controls_disabled,
                        style       = {
                            "backgroundColor": "#fafbfc",
                            "color"          : TEXT_PRIMARY,
                            "border"         : f"1px solid {BORDER_COLOR}",
                            "fontSize"       : "13px",
                        },
                    ),
                md=2),
            ], className="align-items-center g-2"),
            html.Div(
                [
                    dbc.Badge(
                        f"{CHECK_LABELS.get(c, c)} — no longer supported — will be deactivated on save",
                        color="secondary",
                        pill=False,
                        style={"fontSize": "11px", "backgroundColor": "#495057", "color": "#DEE2E6", "whiteSpace": "normal"},
                    )
                    for c in unsupported_checks
                ],
                style={"display": "flex", "flexDirection": "column", "gap": "4px", "marginTop": "8px"} if unsupported_checks else {"display": "none"},
            ),
        ], id={
            "type"  : "ob-col-row",
            "index" : cname,
            "parent": parent_col or "",
            "depth" : nest_depth,
        }, style={
            "padding"        : "10px 12px",
            "borderBottom"   : f"1px solid {BORDER_COLOR}",
            "backgroundColor": "#fafbfc" if is_child else CARD_BG,
            "display"        : "block" if show_row else "none",
        })

    col_rows = []
    for parent_col in top_level_names:
        parent_cfg = col_map.get(parent_col)
        if not parent_cfg:
            continue

        children = parent_to_children.get(parent_col, [])
        child_count = len(children)

        col_rows.append(_column_row(parent_col, parent_cfg, child_count=child_count))

        if not children:
            continue

        children = sorted(
            children,
            key=lambda c: (int(col_map.get(c, {}).get("nest_depth", 1) or 1), c)
        )
        parent_enabled = bool(parent_cfg.get("enabled", True))

        nested_header = html.Div([
            html.Div([
                html.Span("Nested fields of ", style={**MUTED_STYLE, "fontSize": "15px"}),
                html.Strong(parent_col, style={"color": "#00c57a", "fontSize": "15px"}),
                html.Span(
                    f" · {len(children)} fields",
                    style={**MUTED_STYLE, "fontSize": "15px"},
                ),
            ]),
            html.Div([
                dbc.Button(
                    "All on",
                    id={"type": "ob-nested-all-on", "index": parent_col},
                    size="sm",
                    color="success",
                    outline=True,
                    className="me-2",
                ),
                dbc.Button(
                    "All off",
                    id={"type": "ob-nested-all-off", "index": parent_col},
                    size="sm",
                    color="secondary",
                    outline=True,
                ),
            ]),
        ], style={
            "display"       : "flex",
            "justifyContent": "space-between",
            "alignItems"    : "center",
            "padding"       : "10px 14px",
            "borderBottom"  : f"1px solid {BORDER_COLOR}",
            "backgroundColor": "#fafbfc",
        })

        nested_body = html.Div(
            [_column_row(cname, col_map[cname]) for cname in children],
            style={"backgroundColor": "#1D1F24"},
        )

        col_rows.append(
            html.Div(
                [nested_header, nested_body],
                id={"type": "ob-nested-group", "index": parent_col},
                style={
                    "margin"         : "0 8px 12px 8px",
                    "border"         : f"1px solid {BORDER_COLOR}",
                    "borderLeft"     : "4px solid #00c57a",
                    "borderRadius"   : "8px",
                    "overflow"       : "hidden",
                    "display"        : "block" if parent_enabled else "none",
                    "backgroundColor": "#1D1F24",
                },
            )
        )

    return html.Div([
        html.Div([
            html.H4(
                "Step 2 — Column Configuration",
                style={"color": TEXT_HEADING, "fontWeight": "700",
                       "marginBottom": "4px"}
            ),
            html.P(
                f"{top_level_count} columns detected "
                + f"({complex_count} complex/JSON with {nested_count} nested fields). "
                + "Enable the checks you want to run on each column.",
                style=MUTED_STYLE
            ),
            html.P(
                f"Could not read data for suggestions — showing name/type defaults ({str((table_meta or {}).get('column_profile_error') or 'unknown error')}).",
                style={**MUTED_STYLE, "color": "#adb5bd", "marginBottom": "8px"},
            ) if bool((table_meta or {}).get("column_profile_fallback")) else html.Div(),
        ] + ([
            dbc.Alert(
                [
                    html.Strong(f"{complex_count} complex column(s) detected. "),
                    "STRUCT/ARRAY columns start switched off. Switch a complex "
                    "column on to expand its nested fields below it with their "
                    "full lineage path (e.g. stores.selected.items.id); each "
                    "nested field can then be enabled and configured like a "
                    "normal column.",
                ],
                color="info",
                className="py-2 mb-3",
                style={"fontSize": "13px"},
            )
        ] if complex_count else []),
        style={"marginBottom": "24px"}),

        _section("Columns and checks", "Switch a column on, pick its check types, and set warning and critical limits.", [
            html.Div([
                dbc.Row([
                    dbc.Col(html.Small("On · Column / Type",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=4),
                    dbc.Col(html.Small("Check Types",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=4),
                    dbc.Col(html.Small("Warning %",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=2),
                    dbc.Col(html.Small("Critical %",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=2),
                ])
            ], style={
                "padding"        : "8px 12px",
                "backgroundColor": "#fafbfc",
                "borderRadius"   : "6px 6px 0 0",
                "border"         : f"1px solid {BORDER_COLOR}",
            }),
            html.Div(col_rows, style={
                "border"         : f"1px solid {BORDER_COLOR}",
                "borderTop"      : "none",
                "borderRadius"   : "0 0 6px 6px",
                "maxHeight"      : "560px",
                "overflowY"      : "auto",
                "backgroundColor": CARD_BG,
            }),
        ], num=1),

        _nav_buttons(step=2, show_back=True),
    ])


# ── Step 3 — Table-Level Checks ────────────────────────────────────────────

def _cross_rule_slug(label_or_rule: str, fallback_idx: int) -> str:
    key = make_cross_rule_key(str(label_or_rule or ""))
    return key if key else f"rule_{fallback_idx}"


def _cross_rule_is_system_or_id(name: str) -> bool:
    leaf = _column_leaf(name).lower()
    return (
        leaf in {"__start_at", "__end_at", "_rescued_data", "id"}
        or leaf.endswith("id")
        or leaf.endswith("_id")
        or leaf.endswith("key")
    )


def _cross_rule_column_kind(cfg: dict) -> str:
    dtype = _dtype_norm(str((cfg or {}).get("dtype") or "STRING"))
    if dtype in {"TINYINT", "SMALLINT", "INT", "INTEGER", "BIGINT", "FLOAT", "DOUBLE", "DECIMAL", "NUMERIC", "REAL", "LONG"}:
        return "NUMBER"
    if dtype in {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ"}:
        return "DATE"
    if dtype in {"STRING", "VARCHAR", "CHAR", "TEXT"}:
        sample_values = _normalize_domain_values((cfg or {}).get("profile_sample_values") or [])
        if _infer_date_validity_params(dtype, sample_values):
            return "DATE"
    return ""


def _cross_rule_quote_path(path: str) -> str:
    return ".".join([f"`{part}`" for part in str(path or "").split(".") if part])


def _cross_rule_allowed_columns(col_config: dict = None) -> list:
    allowed = []
    for name, cfg in (col_config or {}).items():
        cname = str(name or "").strip()
        if not cname or cname.startswith("__rule__:"):
            continue
        if not bool(dict(cfg or {}).get("enabled", True)):
            continue
        if _cross_rule_is_system_or_id(cname):
            continue
        dtype = str((cfg or {}).get("dtype") or "STRING")
        if dtype.upper().startswith("ARRAY"):
            continue
        if ".items." in normalize_path(cname) or normalize_path(cname).endswith(".items"):
            continue
        kind = _cross_rule_column_kind(cfg)
        if kind not in {"DATE", "NUMBER"}:
            continue
        allowed.append(
            {
                "name": cname,
                "dtype": dtype,
                "kind": kind,
                "group": ".".join(cname.split(".")[:-1]),
            }
        )
    return sorted(allowed, key=lambda x: x["name"].lower())


def _fetch_cross_rule_profile_sample(fqn: str, allowed_columns: list, sample_limit: int = 1000) -> pd.DataFrame:
    if not fqn or not allowed_columns:
        return pd.DataFrame()
    select_parts = []
    alias_to_name = {}
    for idx, col in enumerate(allowed_columns):
        cname = str(col.get("name") or "")
        alias = f"__c{idx}"
        select_parts.append(f"{_cross_rule_quote_path(cname)} AS `{alias}`")
        alias_to_name[alias] = cname
    sql = f"""
        SELECT {", ".join(select_parts)}
        FROM {fqn}
        LIMIT {int(sample_limit)}
    """
    df = execute_query(sql)
    if df is None or df.empty:
        return pd.DataFrame(columns=[c.get("name") for c in allowed_columns if c.get("name")])
    out = pd.DataFrame()
    for alias, cname in alias_to_name.items():
        if alias in df.columns:
            out[cname] = df[alias]
    return out


def _rule_from_builder(left: str, operator_label: str, right: str, col_lookup: dict):
    left = str(left or "").strip()
    right = str(right or "").strip()
    op_label = str(operator_label or "").strip().lower()
    op_sql = cross_operator_sql_from_label(op_label)
    if not left or not right or not op_sql:
        return "", "Choose both columns and an operator."
    left_meta = dict(col_lookup.get(left) or {})
    right_meta = dict(col_lookup.get(right) or {})
    left_kind = left_meta.get("kind")
    right_kind = right_meta.get("kind")
    if left_kind not in {"DATE", "NUMBER"} or right_kind not in {"DATE", "NUMBER"} or left_kind != right_kind:
        return "", "These two columns can't be compared."
    if left_meta.get("group", "") != right_meta.get("group", ""):
        return "", "These two columns can't be compared."
    left_expr = _cross_rule_quote_path(left)
    right_expr = _cross_rule_quote_path(right)
    if left_kind == "DATE":
        if _dtype_norm(left_meta.get("dtype", "")) in {"STRING", "VARCHAR", "CHAR", "TEXT"}:
            left_expr = f"try_to_timestamp({left_expr})"
        if _dtype_norm(right_meta.get("dtype", "")) in {"STRING", "VARCHAR", "CHAR", "TEXT"}:
            right_expr = f"try_to_timestamp({right_expr})"
    return f"{left_expr} {op_sql} {right_expr}", ""


def _suggest_cross_column_rules(col_config: dict = None, table_meta: dict = None) -> list:
    fqn = (
        f"{(table_meta or {}).get('catalog', '')}."
        f"{(table_meta or {}).get('schema', '')}."
        f"{(table_meta or {}).get('table_name', '')}"
    ).strip(".")
    allowed = _cross_rule_allowed_columns(col_config or {})
    if not fqn or not allowed:
        return []
    sample_df = _fetch_cross_rule_profile_sample(fqn, allowed, sample_limit=1000)
    schema_rows = [{"name": c["name"], "dtype": c["dtype"]} for c in allowed]
    try:
        suggestions = suggest_cross_rules(
            table_fqn=fqn,
            schema=schema_rows,
            profile_sample_df=sample_df,
        )
    except Exception as exc:
        logger.warning("Cross-column rule suggestion failed for %s: %s", fqn, str(exc))
        return []
    out = []
    for idx, rule in enumerate(suggestions, start=1):
        out.append(
            {
                "rule_name": str(rule.get("rule_key") or _cross_rule_slug(rule.get("rule_label"), idx)),
                "rule_label": str(rule.get("rule_label") or ""),
                "rule": str(rule.get("rule") or ""),
                "left": str(rule.get("left") or ""),
                "operator": str(rule.get("operator") or "<="),
                "right": str(rule.get("right") or ""),
                "mode": str(rule.get("mode") or "builder"),
                "source": str(rule.get("source") or "suggested"),
                "sample_rows": int(rule.get("sample_rows") or 0),
                "sample_pass_pct": float(rule.get("sample_pass_pct") or 0.0),
                "warn": 0.1,
                "crit": 1.0,
                "enabled": True,
            }
        )
    return out


def build_step3(prefill: dict = None, table_meta: dict = None, col_config: dict = None) -> html.Div:
    p = prefill or {}
    table_check_types = _table_check_types_for_meta(table_meta or {})
    no_date_table = _is_no_date_table(table_meta or {})

    def _threshold_input_value(value):
        try:
            if pd.isna(value):
                return None
        except Exception:
            pass
        return value

    check_rows = []
    for chk in table_check_types:
        chk_id   = chk["id"]
        existing = p.get(chk_id, {})
        is_partition = chk_id == "PARTITION_FRESHNESS"
        enabled  = existing.get("enabled", chk["default_on"])
        if no_date_table and is_partition:
            enabled = False
        warn_val = _threshold_input_value(existing.get("warn", chk["warn"]))
        crit_val = _threshold_input_value(existing.get("crit", chk["crit"]))
        has_thr  = chk["warn"] is not None
        warn_placeholder = "Warning days" if is_partition else "Warning %"
        crit_placeholder = "Critical days" if is_partition else "Critical %"
        force_disabled = bool(no_date_table and is_partition)

        check_rows.append(
            html.Div([
                dbc.Row([
                    dbc.Col([
                        dbc.Switch(
                            id    = {"type": "ob-tbl-check-enabled",
                                     "index": chk_id},
                            value = enabled,
                            disabled=force_disabled,
                        ),
                    ], md=1),
                    dbc.Col([
                        html.Div(
                            chk["label"],
                            style={"fontWeight": "600",
                                   "color"     : TEXT_PRIMARY,
                                   "fontSize"  : "14px"}
                        ),
                        html.Small(chk["description"], style=MUTED_STYLE),
                        html.Small(
                            "Requires a date column",
                            style={**MUTED_STYLE, "display": "block", "marginTop": "2px"},
                        ) if force_disabled else html.Div(),
                    ], md=6),
                    dbc.Col([
                        dbc.Input(
                            id          = {"type": "ob-tbl-check-warn",
                                           "index": chk_id},
                            placeholder = warn_placeholder,
                            value       = warn_val,
                            type        = "number",
                            min         = 0,
                            max         = 100,
                            disabled    = force_disabled or not has_thr or not enabled,
                            style       = {
                                "backgroundColor": "#fafbfc",
                                "color"          : TEXT_PRIMARY,
                                "border"         : f"1px solid {BORDER_COLOR}",
                                "fontSize"       : "13px",
                            },
                        ) if has_thr else
                        html.Small("No threshold", style=MUTED_STYLE),
                    ], md=2),
                    dbc.Col([
                        dbc.Input(
                            id          = {"type": "ob-tbl-check-crit",
                                           "index": chk_id},
                            placeholder = crit_placeholder,
                            value       = crit_val,
                            type        = "number",
                            min         = 0,
                            max         = 100,
                            disabled    = force_disabled or not has_thr or not enabled,
                            style       = {
                                "backgroundColor": "#fafbfc",
                                "color"          : TEXT_PRIMARY,
                                "border"         : f"1px solid {BORDER_COLOR}",
                                "fontSize"       : "13px",
                            },
                        ) if has_thr else html.Div(),
                    ], md=2),
                ], className="align-items-center"),
            ], style={
                "padding"        : "14px 16px",
                "borderBottom"   : f"1px solid {BORDER_COLOR}",
                "backgroundColor": CARD_BG,
            })
        )

    cross_rules = p.get("__cross_column_rules__")
    if not isinstance(cross_rules, list) or not cross_rules:
        cross_rules = _suggest_cross_column_rules(col_config=col_config or {}, table_meta=table_meta or {})
    allowed_cols = _cross_rule_allowed_columns(col_config or {})
    col_lookup = {c["name"]: c for c in allowed_cols}
    col_options = [{"label": c["name"], "value": c["name"]} for c in allowed_cols]
    op_options = [{"label": label, "value": label} for label in CROSS_RULE_OPERATORS.keys()]

    normalized_rules = []
    for idx, raw in enumerate(cross_rules or [], start=1):
        raw_dict = dict(raw or {})
        warn_val = _safe_float(raw_dict.get("warn"))
        crit_val = _safe_float(raw_dict.get("crit"))
        mode = str(raw_dict.get("mode") or "builder").strip().lower()
        left = str(raw_dict.get("left") or "").strip()
        right = str(raw_dict.get("right") or "").strip()
        op_sql = str(raw_dict.get("operator") or "<=").strip()
        op_label = cross_operator_label_from_sql(op_sql)
        rule = str(raw_dict.get("rule") or "").strip()
        if mode == "builder" and left and right:
            built_sql, _err = _rule_from_builder(left, op_label, right, col_lookup)
            if built_sql:
                rule = built_sql
        normalized_rules.append(
            {
                "rule_name": str(raw_dict.get("rule_name") or _cross_rule_slug(raw_dict.get("rule_label") or rule, idx)),
                "rule_label": str(raw_dict.get("rule_label") or ""),
                "rule": rule,
                "left": left,
                "operator": op_sql,
                "right": right,
                "mode": "advanced" if mode == "advanced" else "builder",
                "source": str(raw_dict.get("source") or "user"),
                "sample_rows": int(raw_dict.get("sample_rows") or 0),
                "sample_pass_pct": float(raw_dict.get("sample_pass_pct") or 0.0),
                "warn": warn_val if warn_val is not None else 1.0,
                "crit": crit_val if crit_val is not None else 1.0,
                "enabled": bool(raw_dict.get("enabled", True)),
                "errors": list(raw_dict.get("errors") or []),
            }
        )

    cross_rule_rows = []
    for idx, rule_cfg in enumerate(normalized_rules):
        mode = str(rule_cfg.get("mode") or "builder")
        left_value = str(rule_cfg.get("left") or "")
        right_value = str(rule_cfg.get("right") or "")
        operator_value = cross_operator_label_from_sql(str(rule_cfg.get("operator") or "<="))
        expression_value = str(rule_cfg.get("rule") or "")
        display_sql = expression_value or "—"
        if mode == "builder":
            rebuilt, mismatch = _rule_from_builder(left_value, operator_value, right_value, col_lookup)
            if rebuilt:
                display_sql = rebuilt
            elif mismatch and left_value and right_value:
                rule_cfg.setdefault("errors", []).append(mismatch)
        pass_text = "Passed on sample: n/a"
        sample_rows = int(rule_cfg.get("sample_rows") or 0)
        if sample_rows > 0:
            pass_text = f"Passed on sample: {float(rule_cfg.get('sample_pass_pct') or 0.0):.1f}% of {sample_rows} rows"
        error_block = html.Div(
            [html.Small(str(err), style={"color": "#ff8787", "display": "block"}) for err in (rule_cfg.get("errors") or []) if str(err).strip()],
            style={"marginTop": "4px"},
        ) if (rule_cfg.get("errors") or []) else html.Div()

        cross_rule_rows.append(
            html.Div(
                [
                    dbc.Row(
                        [
                            dbc.Col(
                                dbc.Switch(
                                    id={"type": "ob-cross-rule-enabled", "index": idx},
                                    value=bool(rule_cfg.get("enabled", True)),
                                ),
                                md=1,
                            ),
                            dbc.Col(
                                [
                                    dbc.Input(
                                        id={"type": "ob-cross-rule-name", "index": idx},
                                        value=str(rule_cfg.get("rule_label") or ""),
                                        placeholder="Rule name (full sentence)",
                                        type="text",
                                        style={
                                            "backgroundColor": "#fafbfc",
                                            "color": TEXT_PRIMARY,
                                            "border": f"1px solid {BORDER_COLOR}",
                                            "fontSize": "13px",
                                            "marginBottom": "8px",
                                        },
                                    ),
                                    dcc.Input(
                                        id={"type": "ob-cross-rule-mode", "index": idx},
                                        value=mode,
                                        type="text",
                                        style={"display": "none"},
                                    ),
                                    dbc.Row(
                                        [
                                            dbc.Col(
                                                dcc.Dropdown(
                                                    id={"type": "ob-cross-rule-left", "index": idx},
                                                    options=col_options,
                                                    value=left_value or None,
                                                    placeholder="Column A",
                                                    disabled=mode == "advanced",
                                                    clearable=True,
                                                ),
                                                md=4,
                                            ),
                                            dbc.Col(
                                                dcc.Dropdown(
                                                    id={"type": "ob-cross-rule-operator", "index": idx},
                                                    options=op_options,
                                                    value=operator_value,
                                                    placeholder="Operator",
                                                    disabled=mode == "advanced",
                                                    clearable=False,
                                                ),
                                                md=4,
                                            ),
                                            dbc.Col(
                                                dcc.Dropdown(
                                                    id={"type": "ob-cross-rule-right", "index": idx},
                                                    options=col_options,
                                                    value=right_value or None,
                                                    placeholder="Column B",
                                                    disabled=mode == "advanced",
                                                    clearable=True,
                                                ),
                                                md=4,
                                            ),
                                        ],
                                        className="g-2",
                                        style={"display": "none" if mode == "advanced" else "flex"},
                                    ),
                                    dbc.Textarea(
                                        id={"type": "ob-cross-rule-expression", "index": idx},
                                        value=expression_value,
                                        placeholder="SQL condition, for example `reach` <= (`impressions` * 1.0)",
                                        style={
                                            "backgroundColor": "#fafbfc",
                                            "color": TEXT_PRIMARY,
                                            "border": f"1px solid {BORDER_COLOR}",
                                            "fontSize": "13px",
                                            "minHeight": "72px",
                                            "marginTop": "8px",
                                            "display": "block" if mode == "advanced" else "none",
                                        },
                                    ),
                                    html.Small(
                                        f"SQL: {display_sql}",
                                        style={**MUTED_STYLE, "display": "block", "marginTop": "8px"},
                                    ),
                                    html.Small(
                                        pass_text,
                                        style={**MUTED_STYLE, "display": "block", "marginTop": "2px"},
                                    ),
                                    dbc.Button(
                                        "Advanced: write my own condition" if mode != "advanced" else "Use simple builder",
                                        id={"type": "ob-cross-rule-toggle-advanced", "index": idx},
                                        color="link",
                                        size="sm",
                                        className="px-0",
                                        style={"marginTop": "2px"},
                                    ),
                                    error_block,
                                ],
                                md=6,
                            ),
                            dbc.Col(
                                dbc.Input(
                                    id={"type": "ob-cross-rule-warn", "index": idx},
                                    placeholder="Warning %",
                                    value=rule_cfg.get("warn", 1.0),
                                    type="number",
                                    min=0,
                                    max=100,
                                    style={
                                        "backgroundColor": "#fafbfc",
                                        "color": TEXT_PRIMARY,
                                        "border": f"1px solid {BORDER_COLOR}",
                                        "fontSize": "13px",
                                    },
                                ),
                                md=2,
                            ),
                            dbc.Col(
                                dbc.Input(
                                    id={"type": "ob-cross-rule-crit", "index": idx},
                                    placeholder="Critical %",
                                    value=rule_cfg.get("crit", 1.0),
                                    type="number",
                                    min=0,
                                    max=100,
                                    style={
                                        "backgroundColor": "#fafbfc",
                                        "color": TEXT_PRIMARY,
                                        "border": f"1px solid {BORDER_COLOR}",
                                        "fontSize": "13px",
                                    },
                                ),
                                md=2,
                            ),
                            dbc.Col(
                                dbc.Button(
                                    "Remove",
                                    id={"type": "ob-cross-rule-remove", "index": idx},
                                    color="outline-danger",
                                    size="sm",
                                    className="mt-1",
                                ),
                                md=1,
                            ),
                        ],
                        className="align-items-start g-2",
                    ),
                ],
                style={
                    "padding": "14px 16px",
                    "borderBottom": f"1px solid {BORDER_COLOR}",
                    "backgroundColor": CARD_BG,
                },
            )
        )

    return html.Div([
        html.Div([
            html.H4(
                "Step 3 — Table-Level Checks",
                style={"color": TEXT_HEADING, "fontWeight": "700",
                       "marginBottom": "4px"}
            ),
            html.P(
                "Configure checks that apply to the whole table.",
                style=MUTED_STYLE
            ),
        ], style={"marginBottom": "24px"}),

        _section("Table-level checks", "Checks on the whole table. Switch on the ones you need and set warning and critical limits.", [
            html.Div([
                dbc.Row([
                    dbc.Col(html.Small("On",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=1),
                    dbc.Col(html.Small("Check / Description",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=6),
                    dbc.Col(html.Small("Warning",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=2),
                    dbc.Col(html.Small("Critical",
                        style={**MUTED_STYLE, "fontWeight": "600"}),
                        md=2),
                ])
            ], style={
                "padding"        : "8px 16px",
                "backgroundColor": "#fafbfc",
                "borderRadius"   : "6px 6px 0 0",
                "border"         : f"1px solid {BORDER_COLOR}",
            }),
            html.Div(check_rows, style={
                "border"         : f"1px solid {BORDER_COLOR}",
                "borderTop"      : "none",
                "borderRadius"   : "0 0 6px 6px",
                "backgroundColor": CARD_BG,
            }),
        ], num=1),

        _section("Cross-column consistency rules", "Rules that compare two columns in the same row. A row breaks the rule when the condition is false; rows where either column is empty are not counted.", [
                html.Div(
                    [
                        html.Div(
                            [
                                dbc.Row(
                                    [
                                        dbc.Col(html.Small("On", style={**MUTED_STYLE, "fontWeight": "600"}), md=1),
                                        dbc.Col(html.Small("Rule", style={**MUTED_STYLE, "fontWeight": "600"}), md=6),
                                        dbc.Col(html.Small("Warning %", style={**MUTED_STYLE, "fontWeight": "600"}), md=2),
                                        dbc.Col(html.Small("Critical %", style={**MUTED_STYLE, "fontWeight": "600"}), md=2),
                                        dbc.Col(html.Small("Actions", style={**MUTED_STYLE, "fontWeight": "600"}), md=1),
                                    ]
                                )
                            ],
                            style={
                                "padding": "8px 16px",
                                "backgroundColor": "#fafbfc",
                                "borderRadius": "6px 6px 0 0",
                                "border": f"1px solid {BORDER_COLOR}",
                            },
                        ),
                        html.Div(
                            cross_rule_rows,
                            style={
                                "border": f"1px solid {BORDER_COLOR}",
                                "borderTop": "none",
                                "borderRadius": "0 0 6px 6px",
                                "backgroundColor": CARD_BG,
                            },
                        ),
                        dbc.Button(
                            "+ Add rule",
                            id="ob-cross-rule-add",
                            color="secondary",
                            size="sm",
                            className="mt-2",
                        ),
                    ]
                ),
        ], num=2),

        _nav_buttons(step=3, show_back=True),
    ])


# ── Step 4 — Baseline Window ───────────────────────────────────────────────

def _is_no_date_table(table_meta: dict = None) -> bool:
    return (table_meta or {}).get("date_column") == _NO_DATE_COL_VALUE


def _baseline_window_type_for_table(table_meta: dict = None) -> str:
    return "ROLLING"


def _table_check_threshold_unit(check_id: str) -> str:
    unit = str(catalog_threshold_unit(check_id) or "%").strip().upper()
    if unit == "DAYS":
        return "DAYS"
    if unit == "PSI":
        return "PSI"
    return "PERCENT"


def _column_check_threshold_unit(check_id: str) -> str:
    unit = str(catalog_threshold_unit(check_id) or "%").strip().upper()
    if unit == "PSI":
        return "PSI"
    if unit == "DAYS":
        return "DAYS"
    return "PERCENT"


def _table_check_custom_parameters(check_id: str, table_meta: dict) -> str:
    check_name = canonical_check_name(check_id)
    meta = table_meta or {}
    if check_name == "SCHEMA_CONFORMANCE":
        expected_columns = dict(meta.get("top_level_schema") or {})
        return json.dumps({"expected_columns": expected_columns}, separators=(",", ":"))
    if check_name == "DUPLICATE_CHECK":
        key_cols = [str(c) for c in (meta.get("recommended_key") or []) if str(c).strip()]
        scope = str(meta.get("recommended_key_scope") or "ALL").upper()
        if scope not in {"CURRENT", "ALL"}:
            scope = "ALL"
        return json.dumps({"key_columns": key_cols, "scope": scope}, separators=(",", ":"))
    if check_name == "PARTITION_FRESHNESS":
        freq = str(meta.get("ingestion_frequency") or "DAILY")
        return json.dumps({"expected_frequency": freq}, separators=(",", ":"))
    return None


def _column_check_custom_parameters(check_id: str, col_cfg: dict) -> str:
    check_name = canonical_check_name(check_id)
    params = dict(((col_cfg or {}).get("check_parameters") or {}).get(check_name) or {})
    if check_name == "NUMERIC_RANGE":
        min_value = _safe_float(params.get("min_value"))
        max_value = _safe_float(params.get("max_value"))
        if min_value is None or max_value is None:
            return None
        return json.dumps({"min_value": min_value, "max_value": max_value}, separators=(",", ":"))
    if check_name == "CATEGORICAL_DOMAIN":
        values = _normalize_domain_values(params.get("valid_values") or [])
        return json.dumps({"valid_values": values}, separators=(",", ":")) if values else None
    if check_name == "FORMAT_PATTERN":
        pattern_name = str(params.get("pattern_name") or "").strip()
        regex = str(params.get("regex") or "").strip()
        if not pattern_name and not regex:
            return None
        out = {}
        if pattern_name:
            out["pattern_name"] = pattern_name
        if regex:
            out["regex"] = regex
        return json.dumps(out, separators=(",", ":"))
    if check_name == "DATE_VALIDITY":
        fmt = str(params.get("format") or "").strip()
        if not fmt:
            return None
        return json.dumps({"format": fmt}, separators=(",", ":"))
    if check_name == "REFERENTIAL_INTEGRITY":
        ref_table = str(params.get("ref_table") or "").strip()
        ref_column = str(params.get("ref_column") or "").strip()
        if not ref_table or not ref_column:
            return None
        return json.dumps({"ref_table": ref_table, "ref_column": ref_column}, separators=(",", ":"))
    if check_name == "DISTRIBUTION_DRIFT":
        bins = params.get("bins")
        if not isinstance(bins, list) or len(bins) < 3:
            return None
        numeric_bins = []
        for value in bins:
            converted = _safe_float(value)
            if converted is None:
                return None
            numeric_bins.append(converted)
        if sorted(numeric_bins) != numeric_bins:
            return None
        return json.dumps({"bins": numeric_bins}, separators=(",", ":"))
    if check_name == "CROSS_COLUMN_CONSISTENCY":
        rule = str(params.get("rule") or "").strip()
        rule_label = str(params.get("rule_label") or "").strip()
        left = str(params.get("left") or "").strip()
        right = str(params.get("right") or "").strip()
        operator_sql = str(params.get("operator") or "").strip()
        mode = str(params.get("mode") or "builder").strip().lower()
        source = str(params.get("source") or "user").strip().lower()
        columns = params.get("columns")
        if not isinstance(columns, list):
            columns = [c for c in [left, right] if c]
        if not rule or not rule_label:
            return None
        payload = {
            "rule": rule,
            "rule_label": rule_label,
            "columns": [str(c) for c in columns if str(c).strip()],
            "left": left,
            "operator": operator_sql if operator_sql else "<=",
            "right": right,
            "mode": "advanced" if mode == "advanced" else "builder",
            "source": "suggested" if source == "suggested" else "user",
        }
        return json.dumps(payload, separators=(",", ":"))
    return None


def _resolved_threshold_pair_for_check(check_id: str, col_cfg: dict) -> tuple:
    check_name = canonical_check_name(check_id)
    default_warn, default_crit = default_thresholds(check_name)
    cfg = dict(col_cfg or {})
    source = str(cfg.get("checks_source") or "default").strip().lower()

    if source == "default":
        return float(default_warn), float(default_crit)

    warn = _safe_float(cfg.get("warn_threshold"))
    crit = _safe_float(cfg.get("crit_threshold"))
    if warn is None:
        warn = float(default_warn)
    if crit is None:
        crit = float(default_crit)
    return float(warn), float(crit)


def _normalize_baseline_mode(mode: str, no_date_table: bool) -> str:
    if no_date_table:
        return "AUTOMATIC"
    return "CUSTOM" if (mode or "").upper() == "CUSTOM" else "AUTOMATIC"


def build_step4(table_meta: dict = None, prefill: dict = None) -> html.Div:
    p = prefill or {}
    meta = table_meta or {}
    today = date.today()
    yesterday = today - timedelta(days=1)
    no_date_table = _is_no_date_table(meta)
    fqn = (
        f"{meta.get('catalog', '')}."
        f"{meta.get('schema', '')}."
        f"{meta.get('table_name', '')}"
    ).strip(".")

    current_start, current_end = window_for(anchor_for(today), fqn or None)
    default_start = str(current_start)
    default_end = str(current_end)
    mode = _normalize_baseline_mode(p.get("mode"), no_date_table)
    start_val = p.get("window_start") or default_start
    end_val = p.get("window_end") or default_end
    takeover = auto_takeover_date(today)

    options = [
        {"label": "Automatic (recommended)", "value": "AUTOMATIC", "disabled": False},
        {
            "label": "Custom dates",
            "value": "CUSTOM",
            "disabled": no_date_table,
        },
    ]

    automatic_message = (
        "Baseline uses the full table. Refreshes automatically on the 1st and 15th."
        if no_date_table
        else (
            f"Baseline uses data from {format_human_date(current_start)} "
            f"to {format_human_date(current_end)}. Refreshes automatically on the 1st and 15th."
        )
    )

    custom_errors, custom_days = validate_custom_baseline_window(
        start_val,
        end_val,
        run_date=today,
    )

    return html.Div([
        html.Div([
            html.H4(
                "Step 4 — Baseline Window",
                style={"color": TEXT_HEADING, "fontWeight": "700",
                       "marginBottom": "4px"}
            ),
            html.P(
                "Choose how the first baseline is calculated. Baselines then "
                "refresh automatically on the 1st and 15th.",
                style=MUTED_STYLE
            ),
        ], style={"marginBottom": "24px"}),

        _section("Baseline window", "The period used to learn this table's normal behaviour.", [
            html.Label("Baseline mode", style=LABEL_STYLE),
            dbc.RadioItems(
                id="ob-baseline-mode-visible",
                options=options,
                value=mode,
                inline=True,
                inputClassName="me-2",
                labelClassName="me-4",
                style={"color": TEXT_PRIMARY, "fontSize": "14px"},
            ),
            html.Small(
                "Custom dates need a date column. This table has none, so the baseline uses the full table.",
                id="ob-baseline-no-date-note",
                style={
                    **MUTED_STYLE,
                    "display": "block" if no_date_table else "none",
                    "marginTop": "8px",
                },
            ),
            dbc.Alert(
                automatic_message,
                id="ob-baseline-automatic-card",
                color="info",
                className="mt-3 mb-0 py-2",
                style={
                    "display": "block" if mode == "AUTOMATIC" else "none",
                    "fontSize": "13px",
                },
            ),
            html.Div([
                dcc.DatePickerRange(
                    id="ob-baseline-range-visible",
                    start_date=start_val,
                    end_date=end_val,
                    max_date_allowed=yesterday,
                    display_format="DD MMM YYYY",
                    clearable=False,
                    minimum_nights=0,
                    day_size=36,
                ),
                html.Div(
                    (
                        f"{custom_days} days selected"
                        if custom_days is not None
                        else "0 days selected"
                    ),
                    id="ob-baseline-custom-days",
                    style={
                        "color": TEXT_PRIMARY,
                        "fontSize": "13px",
                        "marginTop": "10px",
                    },
                ),
                html.Small(
                    "Pick at least 14 days, ending before today. "
                    f"Automatic refreshes take over from {format_human_date(takeover)}.",
                    id="ob-baseline-custom-helper",
                    style={**MUTED_STYLE, "display": "block", "marginTop": "6px"},
                ),
                html.Div(
                    [
                        html.Small(
                            err,
                            style={
                                "color": "#dc3545",
                                "display": "block",
                                "marginTop": "6px",
                            },
                        )
                        for err in custom_errors
                    ],
                    id="ob-baseline-custom-errors",
                ),
            ], id="ob-baseline-custom-card", style={
                "display": "none" if mode == "AUTOMATIC" else "block",
                "marginTop": "14px",
            }),
        ], num=1),

        _nav_buttons(step=4, show_back=True),
    ])


# ── Step 5 — Schedule ──────────────────────────────────────────────────────

def _schedule_meta(table_meta: dict = None) -> dict:
    return normalize_schedule(
        {
            "validation_lag_days": (table_meta or {}).get("validation_lag_days"),
            "schedule_enabled": (table_meta or {}).get("schedule_enabled"),
            "schedule_frequency": (table_meta or {}).get("schedule_frequency"),
            "schedule_days": (table_meta or {}).get("schedule_days"),
            "schedule_time": (table_meta or {}).get("schedule_time"),
            "schedule_timezone": (table_meta or {}).get("schedule_timezone"),
            "schedule_notify_on": (table_meta or {}).get("schedule_notify_on"),
            "schedule_start_hour": (table_meta or {}).get("schedule_start_hour"),
        }
    )


def build_step5_schedule(table_meta: dict = None) -> html.Div:
    meta = _schedule_meta(table_meta)
    now_ist = datetime.now(SCHEDULE_IST_ZONE)
    upcoming = schedule_next_runs(now_ist, meta, count=3)

    next_runs_lines = (
        [html.Li(dt.strftime("%d %b %Y %I:%M %p %Z")) for dt in upcoming]
        if upcoming else [html.Li("No upcoming runs.")]
    )

    return html.Div([
        html.Div([
            html.H4(
                "Step 5 — Schedule",
                style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "4px"},
            ),
            html.P(
                "Configure when this table should be picked by the hourly scheduler.",
                style=MUTED_STYLE,
            ),
        ], style={"marginBottom": "24px"}),
        _section("Validation schedule", "When this table is checked.", [
            html.P(
                "Validation runs automatically every day at 2:00 AM New York time, after the daily data load "
                "(about 12:15 AM EST / 1:15 AM EDT). This schedule is managed by Data Sentinel and can't be changed here.",
                style={**MUTED_STYLE, "marginBottom": "12px"},
            ),
            dbc.Alert(
                describe_schedule(meta),
                id="ob-schedule-summary",
                color="info",
                className="mt-3 mb-2 py-2",
                style={"fontSize": "13px"},
            ),
            html.Small("Next scheduled picks:", style={**MUTED_STYLE, "display": "block", "marginTop": "4px"}),
            html.Ul(
                next_runs_lines,
                id="ob-schedule-next-runs",
                style={"color": TEXT_PRIMARY, "fontSize": "13px", "marginBottom": "0"},
            ),
        ], num=1),
        _nav_buttons(step=5, show_back=True),
    ])


# ── Step 6 — Review & Confirm ──────────────────────────────────────────────

def _build_modify_changes_summary(
    table_meta: dict,
    col_config: dict,
    table_checks: dict,
    baseline: dict,
    original_config: dict,
) -> html.Div:
    def _normalize_display(value):
        if value in (None, ""):
            return "—"
        return value

    def _format_change_value(field: str, value):
        return _normalize_display(value)

    def _item_label(change, rule_labels):
        area = str(change.get("area") or "")
        item = str(change.get("item") or "")
        if area == "cross_column_rules":
            label = rule_labels.get(item) or item
            return f"Cross column rule {label}"
        if area == "table_settings":
            return "Table settings"
        if area == "table_checks":
            return f"Table check {item}"
        if area == "columns":
            return f"Column {item}"
        if area == "baseline_settings":
            return "Baseline settings"
        return item or area

    def _field_label(change):
        field = str(change.get("field") or "")
        return field

    def _rule_label_map(source_checks):
        out = {}
        rules = (source_checks or {}).get("__cross_column_rules__", [])
        if not isinstance(rules, list):
            return out
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            rule_name = str(rule.get("rule_name") or "").strip()
            if not rule_name:
                continue
            out[rule_name] = str(rule.get("rule_label") or rule.get("rule") or rule_name)
        return out

    before_snapshot = build_config_snapshot(
        (original_config or {}).get("table_meta") or {},
        (original_config or {}).get("col_config") or {},
        (original_config or {}).get("table_checks") or {},
        (original_config or {}).get("baseline") or {},
    )
    after_snapshot = build_config_snapshot(
        table_meta or {},
        col_config or {},
        table_checks or {},
        baseline or {},
    )
    rule_labels = {}
    rule_labels.update(_rule_label_map((original_config or {}).get("table_checks") or {}))
    rule_labels.update(_rule_label_map(table_checks or {}))
    changes = build_changes_summary_list(before_snapshot, after_snapshot)
    schedule_fields = {
        "schedule_enabled",
        "schedule_frequency",
        "schedule_days",
        "schedule_time",
        "schedule_timezone",
        "schedule_notify_on",
    }
    changes = [c for c in changes if str(c.get("field") or "") not in schedule_fields]
    if not changes:
        return html.Small("No changes detected.", style=MUTED_STYLE)

    def _render_change_line(change):
        area = str(change.get("area") or "")
        field = str(change.get("field") or "")
        old_val = change.get("old")
        new_val = change.get("new")
        if area == "columns" and field == "status":
            item_label = _item_label(change, rule_labels)
            if old_val == "off" and new_val == "on":
                return f"{item_label} · turned on"
            if old_val == "on" and new_val == "off":
                return f"{item_label} · turned off"
            if new_val == "added":
                return f"{item_label} · added"
            if new_val == "removed":
                return f"{item_label} · removed"
        return (
            f"{_item_label(change, rule_labels)} · {_field_label(change)}: "
            f"{_format_change_value(field, old_val)} → "
            f"{_format_change_value(field, new_val)}"
        )

    return html.Ul(
        [
            html.Li(_render_change_line(c))
            for c in changes
        ],
        style={"marginBottom": "0", "paddingLeft": "20px"},
    )

def build_step6(
    table_meta  : dict,
    col_config  : dict,
    table_checks: dict,
    baseline    : dict,
    original_config: dict = None,
) -> html.Div:

    fqn = (
        f"{table_meta.get('catalog','?')}."
        f"{table_meta.get('schema','?')}."
        f"{table_meta.get('table_name','?')}"
    )

    enabled_cols   = [
        c for c, v in col_config.items() if v.get("enabled", True)
    ]
    disabled_cols  = [
        c for c, v in col_config.items() if not v.get("enabled", True)
    ]
    enabled_checks = [
        k
        for k, v in table_checks.items()
        if not str(k).startswith("__") and isinstance(v, dict) and v.get("enabled", False)
    ]
    cross_rules = [
        r for r in (table_checks or {}).get("__cross_column_rules__", [])
        if isinstance(r, dict) and bool(r.get("enabled", True)) and str(r.get("rule") or "").strip()
    ]
    table_check_types = _table_check_types_for_meta(table_meta or {})

    complex_cols = [
        c for c, v in col_config.items()
        if v.get("enabled", True) and v.get("is_complex", False)
    ]
    standard_cols = [
        c for c, v in col_config.items()
        if v.get("enabled", True) and not v.get("is_complex", False)
    ]
    total_col_checks = sum(
        len(v.get("checks", []))
        for v in col_config.values()
        if v.get("enabled", True)
    )
    total_tbl_checks = len(enabled_checks) + len(cross_rules)
    total_checks     = total_col_checks + total_tbl_checks
    unsupported_col_checks = []
    for col_name, cfg in (col_config or {}).items():
        for check_name in cfg.get("unsupported_checks", []) or []:
            unsupported_col_checks.append((col_name, check_name))

    no_date_table = _is_no_date_table(table_meta)
    is_modify_mode = str((table_meta or {}).get("mode") or "").lower() == "modify"
    bl_mode = _normalize_baseline_mode(baseline.get("mode"), no_date_table)
    bl_mode_label = "Custom" if bl_mode == "CUSTOM" else "Automatic"
    bl_start = baseline.get("window_start")
    bl_end = baseline.get("window_end")
    takeover_date = baseline.get("auto_takeover_date")

    if no_date_table:
        bl_window_text = "Full table"
    elif bl_start and bl_end:
        bl_window_text = f"{format_human_date(bl_start)} – {format_human_date(bl_end)}"
    else:
        bl_window_text = "—"

    if bl_mode == "CUSTOM":
        takeover_text = format_human_date(takeover_date) if takeover_date else "—"
        refresh_text = (
            f"Custom baseline until {takeover_text}, then automatic on the 1st and 15th"
        )
    else:
        refresh_text = "Automatic on the 1st and 15th"
    schedule_meta = _schedule_meta(table_meta)

    changes_summary = _build_modify_changes_summary(
        table_meta=table_meta or {},
        col_config=col_config or {},
        table_checks=table_checks or {},
        baseline=baseline or {},
        original_config=original_config or {},
    ) if is_modify_mode else None

    def srow(label, value, color=TEXT_PRIMARY):
        return dbc.Row([
            dbc.Col(
                html.Small(label,
                           style={**MUTED_STYLE, "fontWeight": "600"}),
                md=4
            ),
            dbc.Col(
                html.Span(value,
                          style={"color"     : color,
                                 "fontWeight": "600",
                                 "fontSize"  : "14px"}),
                md=8
            ),
        ], className="mb-2")

    def _render_column_check_summary(col_cfg: dict):
        checks = list(col_cfg.get("checks") or [])
        if not checks:
            return html.Small("—", style=MUTED_STYLE)
        params_map = dict(col_cfg.get("check_parameters") or {})
        lines = []
        for check in checks:
            label = CHECK_LABELS.get(check, check.replace("_", " ").title())
            params = dict(params_map.get(check) or {})
            if check == "NUMERIC_RANGE":
                min_value = _safe_float(params.get("min_value"))
                max_value = _safe_float(params.get("max_value"))
                if min_value is not None or max_value is not None:
                    label = f"{label} (min: {min_value if min_value is not None else '—'}, max: {max_value if max_value is not None else '—'})"
            elif check == "CATEGORICAL_DOMAIN":
                values = _normalize_domain_values(params.get("valid_values") or [])
                if values:
                    label = f"{label} ({', '.join(values)})"
            elif check == "FORMAT_PATTERN":
                pattern_name = str(params.get("pattern_name") or "").strip()
                regex = str(params.get("regex") or "").strip()
                if pattern_name or regex:
                    suffix = pattern_name if pattern_name else regex
                    label = f"{label} ({suffix})"
            elif check == "DATE_VALIDITY":
                fmt = str(params.get("format") or "").strip()
                if fmt:
                    label = f"{label} ({fmt})"
            elif check == "REFERENTIAL_INTEGRITY":
                ref_table = str(params.get("ref_table") or "").strip()
                ref_column = str(params.get("ref_column") or "").strip()
                if ref_table and ref_column:
                    label = f"{label} ({ref_table}.{ref_column})"
            elif check == "DISTRIBUTION_DRIFT":
                bins = params.get("bins")
                if isinstance(bins, list) and bins:
                    label = f"{label} ({len(bins) - 1} bins)"
            lines.append(html.Small(label, style=MUTED_STYLE))
        return html.Div(lines, style={"display": "flex", "flexDirection": "column", "gap": "2px"})

    return html.Div([
        html.Div([
            html.H4(
                "Step 6 — Review & Confirm",
                style={"color": TEXT_HEADING, "fontWeight": "700",
                       "marginBottom": "4px"}
            ),
            html.P(
                "Review the complete configuration before onboarding.",
                style=MUTED_STYLE
            ),
        ], style={"marginBottom": "24px"}),

        # Table details
        html.Div([
            html.H6("📋 Table Details",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            srow("Fully Qualified Name", fqn),
            srow("Ingestion Pattern",   table_meta.get("layer",               "—")),
            srow("Source Type",         table_meta.get("ingestion_type",      "—")),
            srow("Frequency",           table_meta.get("ingestion_frequency",  "—")),
            srow("Date Column",
                 table_meta.get("date_column", "—")
                 if table_meta.get("date_column") != _NO_DATE_COL_VALUE
                 else "None (full table)"),
            srow("Owner",               table_meta.get("owner_email",          "—")),
            srow("Validation lag (days)", str(table_meta.get("validation_lag_days", 1))),
            srow("Schedule", describe_schedule(schedule_meta)),
        ], style={**CARD_STYLE, "marginBottom": "16px"}),

        # Column config
        html.Div([
            html.H6("🔢 Column Configuration",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            srow("Columns Enabled",
                 f"{len(enabled_cols)}", STEP_COMPLETE),
            srow("Columns Skipped",
                 f"{len(disabled_cols)}", TEXT_MUTED),
            srow("Standard Columns",
                 f"{len(standard_cols)}"),
            srow("Complex / JSON Columns",
                 f"{len(complex_cols)}",
                 "#2563eb" if complex_cols else TEXT_MUTED),
            srow("Column-Level Checks",
                 f"{total_col_checks} total"),
            html.Div([
                # Header row
                html.Div(
                    dbc.Row([
                        dbc.Col(html.Small("Column",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=3),
                        dbc.Col(html.Small("Checks",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=5),
                        dbc.Col(html.Small("Warning %",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=2),
                        dbc.Col(html.Small("Critical %",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=2),
                    ]),
                    style={"padding"      : "6px 0",
                           "borderBottom" : f"1px solid {BORDER_COLOR}",
                           "marginBottom" : "2px"},
                ),
            ] + [
                html.Div([
                    dbc.Row([
                        dbc.Col([
                            html.Small(
                                c,
                                style={"color"     : TEXT_PRIMARY,
                                       "fontWeight": "600"}
                            ),
                            dbc.Badge(
                                (
                                    normalize_dtype(
                                        col_config[c].get("dtype", "")
                                    ) + " · JSON"
                                ) if col_config[c].get("is_complex")
                                else normalize_dtype(
                                    col_config[c].get("dtype", "")
                                ),
                                color="info"
                                    if col_config[c].get("is_complex")
                                    else "secondary",
                                className="ms-2",
                                style={"fontSize": "10px",
                                       "verticalAlign": "middle"},
                            ),
                        ], md=3),
                        dbc.Col(
                            _render_column_check_summary(col_config[c]), md=5
                        ),
                        dbc.Col(
                            html.Small(
                                f"{col_config[c].get('warn_threshold', '—')}%",
                                style={"color": "#b45309", "fontWeight": "600"}
                            ), md=2
                        ),
                        dbc.Col(
                            html.Small(
                                f"{col_config[c].get('crit_threshold', '—')}%",
                                style={"color": "#be123c", "fontWeight": "600"}
                            ), md=2
                        ),
                    ])
                ], style={"padding"     : "5px 0",
                          "borderBottom": f"1px solid {BORDER_COLOR}"})
                for c in enabled_cols
            ], style={
                "maxHeight"      : "220px",
                "overflowY"      : "auto",
                "marginTop"      : "12px",
                "border"         : f"1px solid {BORDER_COLOR}",
                "borderRadius"   : "6px",
                "padding"        : "8px 12px",
                "backgroundColor": CARD_BG,
            }) if enabled_cols else html.Div(),
        ], style={**CARD_STYLE, "marginBottom": "16px"}),

        html.Div([
            html.H6("⚠️ Unsupported checks",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "12px"}),
            html.Ul([
                html.Li(
                    f"Will be removed: {check_name} on {col_name} (not supported)",
                    style={"color": TEXT_MUTED, "fontSize": "13px"},
                )
                for col_name, check_name in unsupported_col_checks
            ], style={"marginBottom": "0", "paddingLeft": "18px"}),
        ], style={**CARD_STYLE, "marginBottom": "16px"}) if (is_modify_mode and unsupported_col_checks) else html.Div(),

        # Table checks
        html.Div([
            html.H6("🏷️ Table-Level Checks",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            srow("Checks Enabled",
                 f"{total_tbl_checks} of {len(table_check_types)}"),
            html.Div([
                # Header row
                html.Div(
                    dbc.Row([
                        dbc.Col(html.Small("Check",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=5),
                        dbc.Col(html.Small("Status",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=3),
                        dbc.Col(html.Small("Warning",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=2),
                        dbc.Col(html.Small("Critical",
                            style={**MUTED_STYLE, "fontWeight": "700"}), md=2),
                    ]),
                    style={"padding"      : "6px 0",
                           "borderBottom" : f"1px solid {BORDER_COLOR}",
                           "marginBottom" : "2px"},
                ),
            ] + [
                html.Div([
                    dbc.Row([
                        dbc.Col(
                            html.Small(
                                chk["label"],
                                style={"color"     : TEXT_PRIMARY,
                                       "fontWeight": "600"}
                            ), md=5
                        ),
                        dbc.Col(
                            dbc.Badge(
                                "✓ Enabled"
                                if chk["id"] in enabled_checks
                                else "Disabled",
                                color=(
                                    "success"
                                    if chk["id"] in enabled_checks
                                    else "light"
                                ),
                                text_color=(
                                    "white"
                                    if chk["id"] in enabled_checks
                                    else "secondary"
                                ),
                            ), md=3
                        ),
                        dbc.Col([
                            (lambda unit: html.Small(
                                f"{table_checks.get(chk['id'],{}).get('warn','—')} {unit}",
                                style={"color": "#b45309", "fontWeight": "600"}
                            ))(catalog_threshold_unit(chk["id"]))
                            if chk["warn"] is not None else html.Small("—", style=MUTED_STYLE),
                        ], md=2),
                        dbc.Col([
                            (lambda unit: html.Small(
                                f"{table_checks.get(chk['id'],{}).get('crit','—')} {unit}",
                                style={"color": "#be123c", "fontWeight": "600"}
                            ))(catalog_threshold_unit(chk["id"]))
                            if chk["warn"] is not None else html.Small("—", style=MUTED_STYLE),
                        ], md=2),
                    ])
                ], style={"padding"     : "6px 0",
                          "borderBottom": f"1px solid {BORDER_COLOR}"})
                for chk in table_check_types
            ] + ([
                html.Div(
                    [
                        dbc.Row(
                            [
                                dbc.Col(
                                    html.Small(
                                        f"Cross column rule: {rule.get('rule_label') or rule.get('rule_name')}",
                                        style={"color": TEXT_PRIMARY, "fontWeight": "600"},
                                    ),
                                    md=5,
                                ),
                                dbc.Col(dbc.Badge("✓ Enabled", color="success"), md=3),
                                dbc.Col(
                                    html.Small(
                                        f"{rule.get('warn', '—')} %",
                                        style={"color": "#b45309", "fontWeight": "600"},
                                    ),
                                    md=2,
                                ),
                                dbc.Col(
                                    html.Small(
                                        f"{rule.get('crit', '—')} %",
                                        style={"color": "#be123c", "fontWeight": "600"},
                                    ),
                                    md=2,
                                ),
                            ]
                        ),
                        html.Small(str(rule.get("rule") or ""), style={**MUTED_STYLE, "display": "block", "paddingLeft": "2px"}),
                    ],
                    style={"padding": "6px 0", "borderBottom": f"1px solid {BORDER_COLOR}"},
                )
                for rule in cross_rules
            ] if cross_rules else []), style={
                "marginTop"      : "12px",
                "border"         : f"1px solid {BORDER_COLOR}",
                "borderRadius"   : "6px",
                "padding"        : "8px 12px",
                "backgroundColor": CARD_BG,
            }),
        ], style={**CARD_STYLE, "marginBottom": "16px"}),

        # Baseline
        html.Div([
            html.H6("📊 Baseline Window",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            srow("Baseline Mode", bl_mode_label),
            srow("Baseline Window", bl_window_text),
            srow("Refresh", refresh_text),
            srow("Total Checks", f"{total_checks}"),
        ], style={**CARD_STYLE, "marginBottom": "24px"}),
        html.Div([
            html.H6("🧾 Changes", style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "16px"}),
            changes_summary or html.Small("No changes detected.", style=MUTED_STYLE),
        ], style={**CARD_STYLE, "marginBottom": "24px", "display": "block" if is_modify_mode else "none"}),

        dbc.Row([
            dbc.Col([
                dbc.Button(
                    "← Back",
                    id      = "ob-back-6-visible",
                    color   = "light",
                    outline = True,
                    style   = {
                        "color"      : TEXT_PRIMARY,
                        "borderColor": BORDER_COLOR,
                        "marginRight": "12px",
                    }
                ),
                dbc.Button(
                    "💾 Save Changes" if is_modify_mode else "🚀 Onboard Table",
                    id    = "ob-execute-btn-visible",
                    color = "primary",
                    size  = "lg",
                    style = {
                        "fontWeight": "700",
                        "padding"   : "10px 32px",
                    }
                ),
            ], className="d-flex align-items-center"),
        ]),
    ])


def build_step5(
    table_meta: dict,
    col_config: dict,
    table_checks: dict,
    baseline: dict,
    original_config: dict = None,
) -> html.Div:
    return build_step6(
        table_meta=table_meta,
        col_config=col_config,
        table_checks=table_checks,
        baseline=baseline,
        original_config=original_config,
    )


# ── Modify-mode loader ─────────────────────────────────────────────────────

def _load_existing_config(fqn: str) -> dict:
    fqn = str(fqn or "").strip()
    if not fqn:
        return {"ok": False, "error": "Missing fqn"}

    try:
        validate_identifier(fqn)
        parts = fqn.split(".")
        if len(parts) != 3:
            return {"ok": False, "error": "Invalid fqn format"}
        catalog, schema, table_name = parts

        reg_df = execute_query(
            f"""
            SELECT *
            FROM {PREFIX}uc1_table_registry_b
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
              AND COALESCE(is_active, true) = true
            ORDER BY registered_timestamp DESC
            LIMIT 1
            """,
            {"fqn": fqn},
        )
        if reg_df is None or reg_df.empty:
            return {"ok": False, "error": f"{fqn} is not currently registered as active."}
        reg = reg_df.iloc[0].to_dict()
        selected_date_col = str(reg.get("business_date_column") or "")

        desc_df = execute_query(f"DESCRIBE TABLE {fqn}")
        col_config = {}
        top_level_schema = {}
        for _, row in desc_df.iterrows():
            cname = str(row.iloc[0]).strip()
            dtype = _strip_type_suffix(str(row.iloc[1]).strip()) if len(desc_df.columns) > 1 else "STRING"
            if not cname or cname.startswith("#"):
                continue
            top_level_schema[cname] = dtype
            is_cplx = is_complex_dtype(dtype)
            default_warn, default_crit = _column_default_thresholds(
                dtype=dtype,
                column_name=cname,
                selected_date_col=selected_date_col,
            )
            col_config[cname] = {
                "dtype": dtype,
                "nullable": True,
                "enabled": False if is_cplx else True,
                "is_complex": is_cplx,
                "checks": get_default_checks_for_dtype(dtype, cname, selected_date_col=selected_date_col),
                "check_parameters": {},
                "warn_threshold": default_warn,
                "crit_threshold": default_crit,
                "sql_path": cname,
                "parent_column": None,
                "nest_depth": 0,
                "is_nested": False,
                "lifecycle": "new",
                "unsupported_checks": [],
                "profile_note": "",
                "profile_domain_values": [],
                "profile_range_params": {},
                "checks_source": "default",
                "step1_date_column": selected_date_col,
            }
            for nested in expand_nested_columns(cname, dtype):
                child_name = nested["name"]
                child_dtype = nested["dtype"]
                if child_name in col_config:
                    continue
                child_warn, child_crit = _column_default_thresholds(
                    dtype=child_dtype,
                    column_name=child_name,
                    selected_date_col=selected_date_col,
                )
                col_config[child_name] = {
                    "dtype": child_dtype,
                    "nullable": True,
                    "enabled": False,
                    "is_complex": is_complex_dtype(child_dtype),
                    "checks": get_default_checks_for_dtype(child_dtype, child_name, selected_date_col=selected_date_col),
                    "check_parameters": {},
                    "warn_threshold": child_warn,
                    "crit_threshold": child_crit,
                    "sql_path": nested.get("sql_path", child_name),
                    "parent_column": nested.get("parent_column"),
                    "nest_depth": int(nested.get("nest_depth", 1)),
                    "is_nested": bool(nested.get("is_nested", True)),
                    "lifecycle": "new",
                    "unsupported_checks": [],
                    "profile_note": "",
                    "profile_domain_values": [],
                    "profile_range_params": {},
                    "checks_source": "default",
                    "step1_date_column": selected_date_col,
                }

        col_df = execute_query(
            f"""
            SELECT column_name, expected_data_type, is_nullable, is_active, is_business_key
            FROM {PREFIX}uc1_column_registry_b
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
            """,
            {"fqn": fqn},
        )
        saved_cols = {}
        if col_df is not None and not col_df.empty:
            for _, row in col_df.iterrows():
                saved_cols[str(row.get("column_name") or "")] = {
                    "dtype": _strip_type_suffix(str(row.get("expected_data_type") or "STRING")),
                    "nullable": bool(row.get("is_nullable", True)),
                    "enabled": bool(row.get("is_active", True)),
                    "is_business_key": bool(row.get("is_business_key", False)),
                }

        cv_df = execute_query(
            f"""
            SELECT column_name, validation_name, is_active, warning_threshold, critical_threshold, custom_parameters
            FROM {PREFIX}uc1_column_validation_registry_b
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
            """,
            {"fqn": fqn},
        )
        checks_by_col = {}
        saved_cross_rules = []
        if cv_df is not None and not cv_df.empty:
            for _, row in cv_df.iterrows():
                cname = str(row.get("column_name") or "")
                check_name = canonical_check_name(str(row.get("validation_name") or ""))
                payload = {
                    "name": check_name,
                    "is_active": bool(row.get("is_active", True)),
                    "warn": row.get("warning_threshold"),
                    "crit": row.get("critical_threshold"),
                    "custom_parameters": row.get("custom_parameters"),
                }
                if check_name == "CROSS_COLUMN_CONSISTENCY" and cname.startswith("__rule__:"):
                    raw = row.get("custom_parameters")
                    parsed = {}
                    if raw:
                        try:
                            candidate = json.loads(str(raw))
                            if isinstance(candidate, dict):
                                parsed = candidate
                        except Exception:
                            parsed = {}
                    rule_name = cname.split(":", 1)[-1] if ":" in cname else cname
                    saved_cross_rules.append(
                        {
                            "rule_name": str(parsed.get("rule_key") or rule_name),
                            "rule_label": str(parsed.get("rule_label") or rule_name.replace("_", " ")),
                            "rule": str(parsed.get("rule") or ""),
                            "left": str(parsed.get("left") or ""),
                            "operator": str(parsed.get("operator") or "<="),
                            "right": str(parsed.get("right") or ""),
                            "columns": list(parsed.get("columns") or []),
                            "mode": str(parsed.get("mode") or "advanced"),
                            "source": str(parsed.get("source") or "user"),
                            "warn": row.get("warning_threshold"),
                            "crit": row.get("critical_threshold"),
                            "enabled": bool(row.get("is_active", True)),
                        }
                    )
                    continue
                checks_by_col.setdefault(cname, []).append(payload)

        for cname, cfg in list(col_config.items()):
            saved = saved_cols.get(cname)
            if saved:
                cfg["dtype"] = saved.get("dtype") or cfg["dtype"]
                cfg["nullable"] = saved.get("nullable", cfg["nullable"])
                cfg["enabled"] = saved.get("enabled", cfg["enabled"])
                cfg["lifecycle"] = ""
            col_checks = checks_by_col.get(cname) or []
            active_checks = [c["name"] for c in col_checks if c["is_active"]]
            allowed = set(get_available_checks_for_dtype(cfg.get("dtype", "STRING"), cname, selected_date_col=selected_date_col))
            allowed |= {canonical_check_name(c) for c in active_checks if canonical_check_name(c) in IMPLEMENTED_COLUMN_CHECKS}
            unsupported = sorted({canonical_check_name(c) for c in active_checks if canonical_check_name(c) not in allowed})
            active_supported = [canonical_check_name(c) for c in active_checks if canonical_check_name(c) in allowed]
            cfg["unsupported_checks"] = unsupported
            if active_supported:
                cfg["checks"] = active_supported
                cfg["checks_source"] = "saved"
                first = next((c for c in col_checks if c["is_active"]), None)
                if first:
                    cfg["warn_threshold"] = first.get("warn", cfg["warn_threshold"])
                    cfg["crit_threshold"] = first.get("crit", cfg["crit_threshold"])
                check_params = {}
                for c in col_checks:
                    if not c.get("is_active"):
                        continue
                    cname_norm = canonical_check_name(c.get("name"))
                    if cname_norm not in active_supported:
                        continue
                    raw = c.get("custom_parameters")
                    if raw:
                        try:
                            parsed = json.loads(str(raw))
                            if isinstance(parsed, dict):
                                check_params[cname_norm] = parsed
                        except Exception:
                            pass
                cfg["check_parameters"] = check_params
            for c in col_checks:
                if (
                    c.get("is_active")
                    and canonical_check_name(c.get("name")) == "DISTRIBUTION_DRIFT"
                ):
                    warn = _safe_float(c.get("warn"))
                    crit = _safe_float(c.get("crit"))
                    if (warn is not None and warn > 1) or (crit is not None and crit > 1):
                        cfg["profile_note"] = "PSI is usually 0-1; this threshold can't fire"
                        cfg["profile_note_level"] = "warning"
                    break

        for cname, saved in saved_cols.items():
            if cname in col_config:
                continue
            dtype = saved.get("dtype") or "STRING"
            col_checks = checks_by_col.get(cname) or []
            active_checks = [c["name"] for c in col_checks if c["is_active"]]
            allowed = set(get_available_checks_for_dtype(dtype, cname, selected_date_col=selected_date_col))
            allowed |= {canonical_check_name(c) for c in active_checks if canonical_check_name(c) in IMPLEMENTED_COLUMN_CHECKS}
            active_supported = [canonical_check_name(c) for c in active_checks if canonical_check_name(c) in allowed]
            unsupported = sorted({canonical_check_name(c) for c in active_checks if canonical_check_name(c) not in allowed})
            first = next((c for c in col_checks if c["is_active"]), None)
            check_params = {}
            for c in col_checks:
                if not c.get("is_active"):
                    continue
                cname_norm = canonical_check_name(c.get("name"))
                if cname_norm not in active_supported:
                    continue
                raw = c.get("custom_parameters")
                if raw:
                    try:
                        parsed = json.loads(str(raw))
                        if isinstance(parsed, dict):
                            check_params[cname_norm] = parsed
                    except Exception:
                        pass
            profile_note = ""
            profile_note_level = ""
            for c in col_checks:
                if (
                    c.get("is_active")
                    and canonical_check_name(c.get("name")) == "DISTRIBUTION_DRIFT"
                ):
                    warn = _safe_float(c.get("warn"))
                    crit = _safe_float(c.get("crit"))
                    if (warn is not None and warn > 1) or (crit is not None and crit > 1):
                        profile_note = "PSI is usually 0-1; this threshold can't fire"
                        profile_note_level = "warning"
                    break
            default_warn, default_crit = _column_default_thresholds(
                dtype=dtype,
                column_name=cname,
                selected_date_col=selected_date_col,
            )
            col_config[cname] = {
                "dtype": dtype,
                "nullable": saved.get("nullable", True),
                "enabled": False,
                "is_complex": is_complex_dtype(dtype),
                "checks": active_supported if active_supported else get_default_checks_for_dtype(dtype, cname, selected_date_col=selected_date_col),
                "check_parameters": check_params,
                "warn_threshold": first.get("warn", default_warn) if first else default_warn,
                "crit_threshold": first.get("crit", default_crit) if first else default_crit,
                "sql_path": cname,
                "parent_column": None,
                "nest_depth": 0,
                "is_nested": False,
                "lifecycle": "removed",
                "unsupported_checks": unsupported,
                "profile_note": profile_note,
                "profile_note_level": profile_note_level,
                "profile_domain_values": [],
                "profile_range_params": {},
                "checks_source": "saved" if active_supported else "default",
                "step1_date_column": selected_date_col,
            }

        table_check_defs = _table_check_types_for_meta({"top_level_schema": top_level_schema})
        table_checks = {
            chk["id"]: {"enabled": bool(chk.get("default_on", False)), "warn": chk.get("warn"), "crit": chk.get("crit")}
            for chk in table_check_defs
        }
        table_checks["__cross_column_rules__"] = saved_cross_rules
        tv_df = execute_query(
            f"""
            SELECT validation_name, is_active, warning_threshold, critical_threshold, custom_parameters
            FROM {PREFIX}uc1_table_validation_registry_b
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
            """,
            {"fqn": fqn},
        )
        recommended_key = []
        recommended_key_scope = "ALL"
        if tv_df is not None and not tv_df.empty:
            for _, row in tv_df.iterrows():
                name = canonical_check_name(str(row.get("validation_name") or ""))
                if name in table_checks:
                    table_checks[name] = {
                        "enabled": bool(row.get("is_active", True)),
                        "warn": row.get("warning_threshold"),
                        "crit": row.get("critical_threshold"),
                    }
                if name in {"DUPLICATE_CHECK", "DUPLICATE_INGESTION"}:
                    raw = row.get("custom_parameters")
                    if raw:
                        try:
                            parsed = json.loads(str(raw))
                            recommended_key = [str(c) for c in (parsed.get("key_columns") or []) if str(c).strip()]
                            scope = str(parsed.get("scope") or "ALL").upper()
                            if scope in {"ALL", "CURRENT"}:
                                recommended_key_scope = scope
                        except Exception:
                            pass

        date_column = str(reg.get("business_date_column") or "").strip() or _NO_DATE_COL_VALUE
        validation_lag_days = 1
        if "validation_lag_days" in reg and reg.get("validation_lag_days") is not None:
            try:
                validation_lag_days = int(reg.get("validation_lag_days"))
            except Exception:
                validation_lag_days = 1
        schedule_meta = normalize_schedule(
            {
                "validation_lag_days": validation_lag_days,
                "schedule_enabled": reg.get("schedule_enabled"),
                "schedule_frequency": reg.get("schedule_frequency"),
                "schedule_days": reg.get("schedule_days"),
                "schedule_time": reg.get("schedule_time"),
                "schedule_timezone": reg.get("schedule_timezone"),
                "schedule_notify_on": reg.get("schedule_notify_on"),
                "schedule_start_hour": reg.get("schedule_start_hour"),
            }
        )
        owner_email = ""
        for owner_key in ("owner_email", "owner", "owner_contact", "contact_email", "owner_contact_email"):
            if owner_key in reg and reg.get(owner_key):
                owner_email = str(reg.get(owner_key)).strip()
                break
        if not owner_email:
            logger.warning(
                "No owner/contact column found in uc1_table_registry_b for %s; owner_email left blank.",
                fqn,
            )
        table_meta = {
            "mode": "modify",
            "table_id": str(reg.get("table_id") or ""),
            "catalog": catalog,
            "schema": schema,
            "table_name": table_name,
            "fqn": fqn,
            "layer": str(reg.get("ingestion_pattern") or "BRONZE"),
            "ingestion_type": str(reg.get("source_type") or "FILE"),
            "ingestion_frequency": str(reg.get("ingestion_frequency") or "DAILY"),
            "date_column": date_column,
            "owner_email": owner_email,
            "validation_lag_days": schedule_meta.get("validation_lag_days", validation_lag_days),
            "schedule_enabled": schedule_meta.get("schedule_enabled", True),
            "schedule_frequency": schedule_meta.get("schedule_frequency", "DAILY"),
            "schedule_days": schedule_meta.get("schedule_days", []),
            "schedule_time": schedule_meta.get("schedule_time", "02:00"),
            "schedule_timezone": schedule_meta.get("schedule_timezone", "America/New_York"),
            "schedule_notify_on": schedule_meta.get("schedule_notify_on", "FAILURES_ONLY"),
            "recommended_key": recommended_key,
            "recommended_key_scope": recommended_key_scope,
            "top_level_schema": top_level_schema,
            "_original_date_column": date_column,
            "_original_baseline_mode": str(reg.get("baseline_mode") or "AUTOMATIC"),
            "_original_baseline_window_start": str(reg.get("baseline_window_start") or ""),
            "_original_baseline_window_end": str(reg.get("baseline_window_end") or ""),
        }

        baseline = {
            "mode": str(reg.get("baseline_mode") or "AUTOMATIC").upper(),
            "window_start": reg.get("baseline_window_start"),
            "window_end": reg.get("baseline_window_end"),
            "auto_takeover_date": str(auto_takeover_date(date.today())),
            "baseline_window_type": "ROLLING",
            "baseline_history_start": None,
        }

        return {
            "ok": True,
            "table_meta": table_meta,
            "col_config": col_config,
            "table_checks": table_checks,
            "baseline": baseline,
            "original_config": {
                "table_meta": dict(table_meta),
                "col_config": json.loads(json.dumps(col_config)),
                "table_checks": json.loads(json.dumps(table_checks)),
                "baseline": dict(baseline),
            },
        }
    except Exception as e:
        logger.exception("_load_existing_config failed for %s", fqn)
        return {"ok": False, "error": str(e)}


def _run_onboarding(
    table_meta  : dict,
    col_config  : dict,
    table_checks: dict,
    baseline    : dict,
    original_config: dict = None,
) -> dict:
    """
    Executes all onboarding steps and returns a structured
    status dict for the progress modal.
    """
    fqn      = (
        f"{table_meta['catalog']}."
        f"{table_meta['schema']}."
        f"{table_meta['table_name']}"
    )
    tname    = table_meta["table_name"]
    no_date_table = _is_no_date_table(table_meta)
    is_modify_mode = str((table_meta or {}).get("mode") or "").lower() == "modify"
    table_id_for_modify = str((table_meta or {}).get("table_id") or "").strip()
    table_id_for_log = table_id_for_modify or str(uuid.uuid4())
    bl_mode = _normalize_baseline_mode(baseline.get("mode"), no_date_table)
    bl_start = baseline.get("window_start")
    bl_end = baseline.get("window_end")
    bl_takeover = baseline.get("auto_takeover_date")
    business_key_set = {
        str(c) for c in (table_meta.get("recommended_key") or []) if str(c).strip()
    }

    steps   = []
    all_ok  = True

    col_count  = 0
    val_count  = 0
    tval_count = 0
    bl_count   = 0

    # A single shared connection for the whole run: each step below used to
    # open its own SQL-warehouse session (~1s each), and a table with many
    # columns/checks easily racked up 50-100+ of those sequentially — enough
    # to blow past the Databricks Apps 120s reverse-proxy request timeout
    # and leave the review page's spinner hanging with no visible error.
    conn = get_connection()

    # ── Preflight: prevent duplicate onboarding runs for the same table ───
    if not is_modify_mode:
        try:
            df_dupe = execute_query(
                f"""
                SELECT
                    fully_qualified_name,
                    registered_timestamp,
                    registered_by
                FROM {PREFIX}uc1_table_registry_b
                WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fully_qualified_name))
                  AND COALESCE(is_active, true) = true
                ORDER BY registered_timestamp DESC
                LIMIT 1
            """,
                {"fully_qualified_name": fqn},
                conn=conn,
            )

            if not df_dupe.empty:
                r = df_dupe.iloc[0]
                steps.append({
                    "label" : "Table registration",
                    "state" : "done",
                    "detail": (
                        f"Already registered: {fqn} "
                        f"(by {r.get('registered_by', 'unknown')} at "
                        f"{str(r.get('registered_timestamp', 'unknown'))[:19]}). "
                        f"Skipped to prevent duplicate onboarding."
                    ),
                })
                conn.close()
                return {
                    "steps"     : steps,
                    "done"      : True,
                    "all_ok"    : True,
                    "col_count" : 0,
                    "val_count" : 0,
                    "tval_count": 0,
                    "bl_count"  : 0,
                }
        except Exception as e:
            steps.append({
                "label" : "Duplicate precheck",
                "state" : "error",
                "detail": str(e)[:120],
            })
            all_ok = False

    fixed_schedule = dict(FIXED_SCHEDULE)

    # ── Step A: Register / update table ───────────────────────────────────
    try:
        if is_modify_mode and table_id_for_modify:
            execute_write(
                f"""
                UPDATE {PREFIX}uc1_table_registry_b
                SET
                    table_catalog = :table_catalog,
                    table_schema = :table_schema,
                    table_name = :table_name,
                    fully_qualified_name = :fully_qualified_name,
                    source_type = :source_type,
                    ingestion_pattern = :ingestion_pattern,
                    ingestion_frequency = :ingestion_frequency,
                    business_date_column = :business_date_column,
                    validation_lag_days = :validation_lag_days,
                    schedule_enabled = :schedule_enabled,
                    schedule_frequency = :schedule_frequency,
                    schedule_days = :schedule_days,
                    schedule_time = :schedule_time,
                    schedule_timezone = :schedule_timezone,
                    schedule_notify_on = :schedule_notify_on,
                    baseline_mode = :baseline_mode,
                    baseline_window_start = :baseline_window_start,
                    baseline_window_end = :baseline_window_end,
                    baseline_window_type = 'ROLLING',
                    baseline_history_start = NULL,
                    is_active = true,
                    last_modified_timestamp = current_timestamp(),
                    registered_by = 'onboarding_wizard_modify'
                WHERE table_id = :table_id
                """,
                {
                    "table_id": table_id_for_modify,
                    "table_catalog": table_meta.get("catalog", TARGET_CATALOG),
                    "table_schema": table_meta.get("schema", TARGET_SCHEMA),
                    "table_name": tname,
                    "fully_qualified_name": fqn,
                    "source_type": table_meta.get("ingestion_type", "FILE"),
                    "ingestion_pattern": table_meta.get("layer", "BRONZE"),
                    "ingestion_frequency": table_meta.get("ingestion_frequency", "DAILY"),
                    "business_date_column": (
                        table_meta.get("date_column", "")
                        if table_meta.get("date_column") != _NO_DATE_COL_VALUE
                        else ""
                    ),
                    "validation_lag_days": int(table_meta.get("validation_lag_days") or 1),
                    "schedule_enabled": bool(fixed_schedule["schedule_enabled"]),
                    "schedule_frequency": str(fixed_schedule["schedule_frequency"]),
                    "schedule_days": json.dumps(fixed_schedule["schedule_days"]),
                    "schedule_time": str(fixed_schedule["schedule_time"]),
                    "schedule_timezone": str(fixed_schedule["schedule_timezone"]),
                    "schedule_notify_on": str(fixed_schedule["schedule_notify_on"]),
                    "baseline_mode": bl_mode,
                    "baseline_window_start": bl_start if bl_start else None,
                    "baseline_window_end": bl_end if bl_end else None,
                },
                conn=conn,
            )
            steps.append({
                "label" : "Table registration",
                "state" : "done",
                "detail": f"Updated existing registration for {fqn}",
            })
        else:
            execute_write(
                f"""
                INSERT INTO {PREFIX}uc1_table_registry_b (
                    table_id,
                    table_catalog,
                    table_schema,
                    table_name,
                    fully_qualified_name,
                    source_type,
                    ingestion_pattern,
                    ingestion_frequency,
                    business_date_column,
                    validation_lag_days,
                    schedule_enabled,
                    schedule_frequency,
                    schedule_days,
                    schedule_time,
                    schedule_timezone,
                    schedule_notify_on,
                    baseline_mode,
                    baseline_window_start,
                    baseline_window_end,
                    baseline_window_type,
                    baseline_history_start,
                    is_active,
                    registered_timestamp,
                    last_modified_timestamp,
                    registered_by
                ) VALUES (
                    :table_id,
                    :table_catalog,
                    :table_schema,
                    :table_name,
                    :fully_qualified_name,
                    :source_type,
                    :ingestion_pattern,
                    :ingestion_frequency,
                    :business_date_column,
                    :validation_lag_days,
                    :schedule_enabled,
                    :schedule_frequency,
                    :schedule_days,
                    :schedule_time,
                    :schedule_timezone,
                    :schedule_notify_on,
                    :baseline_mode,
                    :baseline_window_start,
                    :baseline_window_end,
                    :baseline_window_type,
                    :baseline_history_start,
                    true,
                    current_timestamp(),
                    current_timestamp(),
                    'onboarding_wizard'
                )
            """,
                {
                    "table_id": table_id_for_log,
                    "table_catalog": table_meta.get("catalog", TARGET_CATALOG),
                    "table_schema": table_meta.get("schema", TARGET_SCHEMA),
                    "table_name": tname,
                    "fully_qualified_name": fqn,
                    "source_type": table_meta.get("ingestion_type", "FILE"),
                    "ingestion_pattern": table_meta.get("layer", "BRONZE"),
                    "ingestion_frequency": table_meta.get("ingestion_frequency", "DAILY"),
                    "business_date_column": (
                        table_meta.get("date_column", "")
                        if table_meta.get("date_column") != _NO_DATE_COL_VALUE
                        else ""
                    ),
                    "validation_lag_days": int(table_meta.get("validation_lag_days") or 1),
                    "schedule_enabled": bool(fixed_schedule["schedule_enabled"]),
                    "schedule_frequency": str(fixed_schedule["schedule_frequency"]),
                    "schedule_days": json.dumps(fixed_schedule["schedule_days"]),
                    "schedule_time": str(fixed_schedule["schedule_time"]),
                    "schedule_timezone": str(fixed_schedule["schedule_timezone"]),
                    "schedule_notify_on": str(fixed_schedule["schedule_notify_on"]),
                    "baseline_mode": bl_mode,
                    "baseline_window_start": bl_start if bl_start else None,
                    "baseline_window_end": bl_end if bl_end else None,
                    "baseline_window_type": "ROLLING",
                    "baseline_history_start": None,
                },
                conn=conn,
            )
            steps.append({
                "label" : "Table registered in registry",
                "state" : "done",
                "detail": fqn,
            })
    except Exception as e:
        err_text = str(e)
        if (
            "baseline_window_type" in err_text.lower()
            or "baseline_history_start" in err_text.lower()
            or "validation_lag_days" in err_text.lower()
            or "schedule_enabled" in err_text.lower()
            or "schedule_frequency" in err_text.lower()
            or "schedule_days" in err_text.lower()
            or "schedule_time" in err_text.lower()
            or "schedule_timezone" in err_text.lower()
            or "schedule_notify_on" in err_text.lower()
        ):
            err_text = (
                "Missing required table registry columns. "
                "Run required migration SQL and retry."
            )
        steps.append({
            "label" : "Table registration",
            "state" : "error",
            "detail": err_text[:200],
        })
        all_ok = False

    # ── Step B: Register / merge columns ───────────────────────────────────
    col_err = []
    try:
        if is_modify_mode:
            col_sources = []
            col_params = {"fqn": fqn}
            for i, (cname, cfg) in enumerate(col_config.items()):
                col_sources.append(
                    f"SELECT :column_id_{i} AS column_id, :fqn AS fully_qualified_name, :column_name_{i} AS column_name, "
                    f":expected_data_type_{i} AS expected_data_type, :is_nullable_{i} AS is_nullable, :is_active_{i} AS is_active, :is_business_key_{i} AS is_business_key"
                )
                col_params.update({
                    f"column_id_{i}": str(uuid.uuid4()),
                    f"column_name_{i}": cname,
                    f"expected_data_type_{i}": cfg.get("dtype", "STRING"),
                    f"is_nullable_{i}": bool(cfg.get("nullable", True)),
                    f"is_active_{i}": bool(cfg.get("enabled", True)),
                    f"is_business_key_{i}": bool(cname in business_key_set),
                })
            if col_sources:
                execute_write(
                    f"""
                    MERGE INTO {PREFIX}uc1_column_registry_b t
                    USING (
                        {" UNION ALL ".join(col_sources)}
                    ) s
                    ON LOWER(TRIM(t.fully_qualified_name)) = LOWER(TRIM(s.fully_qualified_name))
                       AND LOWER(TRIM(t.column_name)) = LOWER(TRIM(s.column_name))
                    WHEN MATCHED THEN UPDATE SET
                        t.expected_data_type = s.expected_data_type,
                        t.is_nullable = s.is_nullable,
                        t.is_active = s.is_active,
                        t.is_business_key = s.is_business_key,
                        t.created_timestamp = current_timestamp(),
                        t.created_by = 'onboarding_wizard_modify'
                    WHEN NOT MATCHED THEN INSERT (
                        column_id, fully_qualified_name, column_name, expected_data_type,
                        is_nullable, is_active, is_business_key, created_timestamp, created_by
                    ) VALUES (
                        s.column_id, s.fully_qualified_name, s.column_name, s.expected_data_type,
                        s.is_nullable, s.is_active, s.is_business_key, current_timestamp(), 'onboarding_wizard_modify'
                    )
                    """,
                    col_params,
                    conn=conn,
                )
            col_count = len(col_config)
        else:
            col_rows, col_params = [], {"fully_qualified_name": fqn}
            for i, (cname, cfg) in enumerate(col_config.items()):
                col_rows.append(f"""(
                    :column_id_{i}, :fully_qualified_name, :column_name_{i},
                    :expected_data_type_{i}, :is_nullable_{i}, :is_active_{i},
                    :is_business_key_{i}, current_timestamp(), 'onboarding_wizard'
                )""")
                col_params.update({
                    f"column_id_{i}"          : str(uuid.uuid4()),
                    f"column_name_{i}"        : cname,
                    f"expected_data_type_{i}" : cfg.get("dtype", "STRING"),
                    f"is_nullable_{i}"        : bool(cfg.get("nullable", True)),
                    f"is_active_{i}"          : bool(cfg.get("enabled", True)),
                    f"is_business_key_{i}"    : bool(cname in business_key_set),
                })
            if col_rows:
                execute_write(
                    f"""
                    INSERT INTO {PREFIX}uc1_column_registry_b (
                        column_id,
                        fully_qualified_name,
                        column_name,
                        expected_data_type,
                        is_nullable,
                        is_active,
                        is_business_key,
                        created_timestamp,
                        created_by
                    ) VALUES {", ".join(col_rows)}
                """,
                    col_params,
                    conn=conn,
                )
            col_count = len(col_config)
    except Exception as e:
        col_err.append(str(e)[:160])
    if col_err:
        all_ok = False
    steps.append({
        "label": "Columns registered",
        "state": "done" if not col_err else "error",
        "detail": f"{col_count} of {len(col_config)} columns registered" + (f" | {len(col_err)} errors" if col_err else ""),
    })

    # ── Step C: Column validations (merge + disable unchecked) ────────────
    val_err = []
    desired_pairs = []
    for cname, cfg in col_config.items():
        if not cfg.get("enabled", True):
            continue
        for check_type in (cfg.get("checks") or []):
            check_name = canonical_check_name(check_type)
            if check_name in IMPLEMENTED_COLUMN_CHECKS:
                desired_pairs.append((cname, check_name, cfg))
    for rule_cfg in (table_checks or {}).get("__cross_column_rules__", []) or []:
        if not isinstance(rule_cfg, dict):
            continue
        if not bool(rule_cfg.get("enabled", True)):
            continue
        rule_expr = str(rule_cfg.get("rule") or "").strip()
        rule_label = str(rule_cfg.get("rule_label") or "").strip()
        if not rule_expr or not rule_label:
            continue
        rule_name = str(rule_cfg.get("rule_name") or _cross_rule_slug(rule_label, len(desired_pairs) + 1)).strip()
        operator_sql = str(rule_cfg.get("operator") or "<=").strip()
        left = str(rule_cfg.get("left") or "").strip()
        right = str(rule_cfg.get("right") or "").strip()
        mode = "advanced" if str(rule_cfg.get("mode") or "").lower() == "advanced" else "builder"
        source = "suggested" if str(rule_cfg.get("source") or "").lower() == "suggested" else "user"
        columns = list(rule_cfg.get("columns") or [left, right])
        pseudo_col = f"__rule__:{rule_name}"
        desired_pairs.append(
            (
                pseudo_col,
                "CROSS_COLUMN_CONSISTENCY",
                {
                    "warn_threshold": _safe_float(rule_cfg.get("warn")) if _safe_float(rule_cfg.get("warn")) is not None else 0.1,
                    "crit_threshold": _safe_float(rule_cfg.get("crit")) if _safe_float(rule_cfg.get("crit")) is not None else 1.0,
                    "check_parameters": {
                        "CROSS_COLUMN_CONSISTENCY": {
                            "rule": rule_expr,
                            "rule_label": rule_label,
                            "columns": [str(c) for c in columns if str(c).strip()],
                            "left": left,
                            "operator": operator_sql,
                            "right": right,
                            "mode": mode,
                            "source": source,
                        }
                    },
                },
            )
        )
    try:
        missing_param_checks = []
        for cname, check_type, cfg in desired_pairs:
            check_name = canonical_check_name(check_type)
            if check_name not in IMPLEMENTED_COLUMN_CHECKS:
                continue
            if check_name in {
                "NUMERIC_RANGE",
                "CATEGORICAL_DOMAIN",
                "FORMAT_PATTERN",
                "DATE_VALIDITY",
                "REFERENTIAL_INTEGRITY",
                "DISTRIBUTION_DRIFT",
                "CROSS_COLUMN_CONSISTENCY",
            }:
                custom_params = _column_check_custom_parameters(check_name, cfg)
                if not custom_params:
                    missing_param_checks.append(f"{cname}:{check_name}")
        if missing_param_checks:
            raise ValueError(
                "Missing required parameters for checks: " + ", ".join(sorted(missing_param_checks))
            )

        if desired_pairs:
            src = []
            params = {"fqn": fqn}
            for i, (cname, check_type, cfg) in enumerate(desired_pairs):
                check_name = canonical_check_name(check_type)
                custom_params = _column_check_custom_parameters(check_name, cfg)
                warn_threshold, crit_threshold = _resolved_threshold_pair_for_check(check_name, cfg)
                src.append(
                    f"SELECT :column_validation_id_{i} AS column_validation_id, :fqn AS fully_qualified_name, :column_name_{i} AS column_name, "
                    f":validation_name_{i} AS validation_name, :warning_threshold_{i} AS warning_threshold, :critical_threshold_{i} AS critical_threshold, "
                    f":threshold_unit_{i} AS threshold_unit, :custom_parameters_{i} AS custom_parameters"
                )
                params.update({
                    f"column_validation_id_{i}": str(uuid.uuid4()),
                    f"column_name_{i}": cname,
                    f"validation_name_{i}": check_name,
                    f"warning_threshold_{i}": warn_threshold,
                    f"critical_threshold_{i}": crit_threshold,
                    f"threshold_unit_{i}": _column_check_threshold_unit(check_name),
                    f"custom_parameters_{i}": custom_params,
                })
            execute_write(
                f"""
                MERGE INTO {PREFIX}uc1_column_validation_registry_b t
                USING (
                    {" UNION ALL ".join(src)}
                ) s
                ON LOWER(TRIM(t.fully_qualified_name)) = LOWER(TRIM(s.fully_qualified_name))
                   AND LOWER(TRIM(t.column_name)) = LOWER(TRIM(s.column_name))
                   AND UPPER(TRIM(t.validation_name)) = UPPER(TRIM(s.validation_name))
                WHEN MATCHED THEN UPDATE SET
                    t.is_active = true,
                    t.warning_threshold = s.warning_threshold,
                    t.critical_threshold = s.critical_threshold,
                    t.threshold_unit = s.threshold_unit,
                    t.custom_parameters = s.custom_parameters,
                    t.created_timestamp = current_timestamp(),
                    t.created_by = 'onboarding_wizard_modify'
                WHEN NOT MATCHED THEN INSERT (
                    column_validation_id, fully_qualified_name, column_name, validation_name,
                    is_active, warning_threshold, critical_threshold, threshold_unit, custom_parameters, created_timestamp, created_by
                ) VALUES (
                    s.column_validation_id, s.fully_qualified_name, s.column_name, s.validation_name,
                    true, s.warning_threshold, s.critical_threshold, s.threshold_unit, s.custom_parameters, current_timestamp(), 'onboarding_wizard_modify'
                )
                """,
                params,
                conn=conn,
            )
        if is_modify_mode:
            if desired_pairs:
                off_predicates = []
                off_params = {"fqn": fqn}
                for i, (cname, check_type, _cfg) in enumerate(desired_pairs):
                    off_predicates.append(
                        f"(LOWER(TRIM(column_name)) = LOWER(TRIM(:off_col_{i})) AND UPPER(TRIM(validation_name)) = UPPER(TRIM(:off_val_{i})))"
                    )
                    off_params[f"off_col_{i}"] = cname
                    off_params[f"off_val_{i}"] = canonical_check_name(check_type)
                execute_write(
                    f"""
                    UPDATE {PREFIX}uc1_column_validation_registry_b
                    SET is_active = false, created_timestamp = current_timestamp(), created_by = 'onboarding_wizard_modify'
                    WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                      AND NOT ({" OR ".join(off_predicates)})
                    """,
                    off_params,
                    conn=conn,
                )
            else:
                execute_write(
                    f"""
                    UPDATE {PREFIX}uc1_column_validation_registry_b
                    SET is_active = false, created_timestamp = current_timestamp(), created_by = 'onboarding_wizard_modify'
                    WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                    """,
                    {"fqn": fqn},
                    conn=conn,
                )
        val_count = len(desired_pairs)
    except Exception as e:
        val_err.append(str(e)[:160])
    if val_err:
        all_ok = False
    steps.append({
        "label": "Column validation rules configured",
        "state": "done" if not val_err else "error",
        "detail": f"{val_count} validation rules created" + (f" | {len(val_err)} errors" if val_err else ""),
    })

    # ── Step D: Table checks (merge + disable unchecked) ──────────────────
    tval_err = []
    desired_checks = []
    for chk_id, cfg in table_checks.items():
        if str(chk_id).startswith("__"):
            continue
        if not isinstance(cfg, dict):
            continue
        if not cfg.get("enabled", False):
            continue
        chk_name = canonical_check_name(chk_id)
        warn = cfg.get("warn")
        crit = cfg.get("crit")
        custom_params = _table_check_custom_parameters(chk_name, table_meta)
        threshold_unit = _table_check_threshold_unit(chk_name)
        if chk_name == "SCHEMA_CONFORMANCE":
            warn = None
            crit = None
        desired_checks.append((chk_name, warn, crit, threshold_unit, custom_params))
    try:
        if desired_checks:
            src = []
            params = {"fqn": fqn}
            for i, (chk_id, warn, crit, threshold_unit, custom_params) in enumerate(desired_checks):
                src.append(
                    f"SELECT :table_validation_id_{i} AS table_validation_id, :fqn AS fully_qualified_name, :validation_name_{i} AS validation_name, "
                    f":warning_threshold_{i} AS warning_threshold, :critical_threshold_{i} AS critical_threshold, "
                    f":threshold_unit_{i} AS threshold_unit, :custom_parameters_{i} AS custom_parameters"
                )
                params.update({
                    f"table_validation_id_{i}": str(uuid.uuid4()),
                    f"validation_name_{i}": chk_id,
                    f"warning_threshold_{i}": None if warn is None else float(warn),
                    f"critical_threshold_{i}": None if crit is None else float(crit),
                    f"threshold_unit_{i}": threshold_unit,
                    f"custom_parameters_{i}": custom_params,
                })
            execute_write(
                f"""
                MERGE INTO {PREFIX}uc1_table_validation_registry_b t
                USING (
                    {" UNION ALL ".join(src)}
                ) s
                ON LOWER(TRIM(t.fully_qualified_name)) = LOWER(TRIM(s.fully_qualified_name))
                   AND UPPER(TRIM(t.validation_name)) = UPPER(TRIM(s.validation_name))
                WHEN MATCHED THEN UPDATE SET
                    t.is_active = true,
                    t.warning_threshold = s.warning_threshold,
                    t.critical_threshold = s.critical_threshold,
                    t.threshold_unit = s.threshold_unit,
                    t.custom_parameters = s.custom_parameters,
                    t.created_timestamp = current_timestamp(),
                    t.created_by = 'onboarding_wizard_modify'
                WHEN NOT MATCHED THEN INSERT (
                    table_validation_id, fully_qualified_name, validation_name, is_active,
                    warning_threshold, critical_threshold, threshold_unit, custom_parameters,
                    created_timestamp, created_by
                ) VALUES (
                    s.table_validation_id, s.fully_qualified_name, s.validation_name, true,
                    s.warning_threshold, s.critical_threshold, s.threshold_unit, s.custom_parameters,
                    current_timestamp(), 'onboarding_wizard_modify'
                )
                """,
                params,
                conn=conn,
            )
        if is_modify_mode:
            if desired_checks:
                off_predicates = []
                off_params = {"fqn": fqn}
                for i, (chk_id, _w, _c, _u, _p) in enumerate(desired_checks):
                    off_predicates.append(f"UPPER(TRIM(validation_name)) = UPPER(TRIM(:off_chk_{i}))")
                    off_params[f"off_chk_{i}"] = chk_id
                execute_write(
                    f"""
                    UPDATE {PREFIX}uc1_table_validation_registry_b
                    SET is_active = false, created_timestamp = current_timestamp(), created_by = 'onboarding_wizard_modify'
                    WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                      AND NOT ({" OR ".join(off_predicates)})
                    """,
                    off_params,
                    conn=conn,
                )
            else:
                execute_write(
                    f"""
                    UPDATE {PREFIX}uc1_table_validation_registry_b
                    SET is_active = false, created_timestamp = current_timestamp(), created_by = 'onboarding_wizard_modify'
                    WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                    """,
                    {"fqn": fqn},
                    conn=conn,
                )
        tval_count = len(desired_checks)
    except Exception as e:
        tval_err.append(str(e)[:160])
    if tval_err:
        all_ok = False
    steps.append({
        "label": "Table-level checks configured",
        "state": "done" if not tval_err else "error",
        "detail": f"{tval_count} table checks enabled" + (f" | {len(tval_err)} errors" if tval_err else ""),
    })

    # ── Step E: Baselines ──────────────────────────────────────────────────
    def _active_nonfree_checks(current_col_cfg, current_tbl_checks):
        active = set()
        for check_name, cfg in (current_tbl_checks or {}).items():
            canonical = canonical_check_name(check_name)
            if canonical.startswith("__"):
                continue
            if canonical in BASELINE_FREE_CHECKS:
                continue
            if isinstance(cfg, dict) and bool(cfg.get("enabled", False)):
                active.add(("__table__", canonical))
        for col_name, cfg in (current_col_cfg or {}).items():
            if is_system_column(col_name):
                continue
            if not isinstance(cfg, dict) or not bool(cfg.get("enabled", True)):
                continue
            for check_name in (cfg.get("checks") or []):
                canonical = canonical_check_name(check_name)
                if canonical in BASELINE_FREE_CHECKS:
                    continue
                active.add((str(col_name), canonical))
        return active

    def _active_nonfree_checks_missing_baseline(fqn_value: str):
        try:
            baseline_df = execute_query(
                f"""
                SELECT column_name, check_type
                FROM {PREFIX}uc1_baseline_metrics_b
                WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                """,
                {"fqn": fqn_value},
                conn=conn,
            )
            baseline_keys = {
                (str(row.get("column_name") or "__table__"), canonical_check_name(row.get("check_type")))
                for _, row in baseline_df.iterrows()
                if canonical_check_name(row.get("check_type")) and canonical_check_name(row.get("check_type")) not in BASELINE_FREE_CHECKS
            }

            col_df = execute_query(
                f"""
                SELECT column_name, validation_name
                FROM {PREFIX}uc1_column_validation_registry_b
                WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                  AND COALESCE(is_active, false) = true
                """,
                {"fqn": fqn_value},
                conn=conn,
            )
            table_df = execute_query(
                f"""
                SELECT validation_name
                FROM {PREFIX}uc1_table_validation_registry_b
                WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
                  AND COALESCE(is_active, false) = true
                """,
                {"fqn": fqn_value},
                conn=conn,
            )
            active_keys = set()
            for _, row in table_df.iterrows():
                canonical = canonical_check_name(row.get("validation_name"))
                if canonical and canonical not in BASELINE_FREE_CHECKS:
                    active_keys.add(("__table__", canonical))
            for _, row in col_df.iterrows():
                canonical = canonical_check_name(row.get("validation_name"))
                column_name = str(row.get("column_name") or "").strip()
                if not column_name or is_system_column(column_name):
                    continue
                if canonical and canonical not in BASELINE_FREE_CHECKS:
                    active_keys.add((column_name, canonical))
            return active_keys - baseline_keys
        except Exception:
            logger.exception("Could not check missing baseline metrics for %s", fqn_value)
            return set()

    baseline_recompute_needed = True
    newly_enabled_baseline_checks = set()
    if is_modify_mode:
        original_table_checks = (original_config or {}).get("table_checks") or {}
        original_col_config = (original_config or {}).get("col_config") or {}
        newly_enabled_baseline_checks = (
            _active_nonfree_checks(col_config, table_checks)
            - _active_nonfree_checks(original_col_config, original_table_checks)
        )
        baseline_recompute_needed = (
            str(table_meta.get("date_column") or "") != str(table_meta.get("_original_date_column") or "")
            or str(bl_mode or "") != str(table_meta.get("_original_baseline_mode") or "")
            or str(bl_start or "") != str(table_meta.get("_original_baseline_window_start") or "")
            or str(bl_end or "") != str(table_meta.get("_original_baseline_window_end") or "")
        )
        if not baseline_recompute_needed and newly_enabled_baseline_checks:
            baseline_recompute_needed = True
        if not baseline_recompute_needed:
            missing_baseline_checks = _active_nonfree_checks_missing_baseline(fqn)
            if missing_baseline_checks:
                newly_enabled_baseline_checks = missing_baseline_checks
                baseline_recompute_needed = True

    if bl_mode == "AUTOMATIC" and not no_date_table and (not bl_start or not bl_end):
        start_dt, end_dt = window_for(anchor_for(date.today()), fqn)
        bl_start = str(start_dt)
        bl_end = str(end_dt)

    if is_modify_mode and not baseline_recompute_needed:
        log_warning = None
        try:
            before_snapshot = build_config_snapshot(
                (original_config or {}).get("table_meta") or {},
                (original_config or {}).get("col_config") or {},
                (original_config or {}).get("table_checks") or {},
                (original_config or {}).get("baseline") or {},
            )
            final_baseline = {
                **(baseline or {}),
                "mode": bl_mode,
                "window_start": bl_start if bl_start else None,
                "window_end": bl_end if bl_end else None,
                "baseline_window_type": "ROLLING",
                "baseline_history_start": None,
            }
            after_snapshot = build_config_snapshot(table_meta, col_config, table_checks, final_baseline)
            write_config_change_log(
                conn=conn,
                table_id=table_id_for_log,
                fully_qualified_name=fqn,
                change_type="MODIFY",
                changed_by="onboarding_wizard_modify",
                change_reason="Wizard modify save",
                config_before=before_snapshot,
                config_after=after_snapshot,
                changes_summary=build_changes_summary_list(before_snapshot, after_snapshot),
            )
        except Exception as log_exc:
            logger.exception("Could not write config change log for %s", fqn)
            log_warning = f"Config history logging failed: {str(log_exc)[:200]}"
        steps.append({
            "label": "Baseline computation",
            "state": "done",
            "detail": "Skipped baseline recompute because date column and baseline window are unchanged.",
        })
        conn.close()
        return {
            "steps"     : steps,
            "done"      : True,
            "all_ok"    : all_ok,
            "col_count" : col_count,
            "val_count" : val_count,
            "tval_count": tval_count,
            "bl_count"  : bl_count,
            "log_warning": log_warning,
        }

    host = _normalize_databricks_host(os.environ.get("DATABRICKS_HOST") or "")
    token = os.environ.get("DATABRICKS_TOKEN") or ""

    if not host or not token:
        steps.append({
            "label": "Baseline computation",
            "state": "error",
            "detail": "DATABRICKS_HOST or DATABRICKS_TOKEN is missing; onboarding continued without baseline run.",
        })
        all_ok = False
    else:
        try:
            job_id, source = _resolve_cached_baseline_job_id(
                host=host,
                token=token,
                force_refresh=False,
            )
        except Exception as e:
            steps.append({
                "label": "Baseline computation",
                "state": "error",
                "detail": (
                    f"Could not look up the baseline job: {str(e)[:180]}. "
                    "Onboarding continued."
                ),
            })
            all_ok = False
        else:
            if job_id is None:
                steps.append({
                    "label": "Baseline computation",
                    "state": "error",
                    "detail": source,
                })
                all_ok = False
            else:
                payload = {
                    "job_id": int(job_id),
                    "job_parameters": {
                        "catalog": TARGET_CATALOG,
                        "schema": TARGET_SCHEMA,
                        "fqn": fqn,
                        "anchor": "",
                        "validate_after": "true",
                        "catch_up": "false" if bl_mode == "CUSTOM" else "true",
                        "mode": bl_mode,
                        "window_start": bl_start or "",
                        "window_end": bl_end or "",
                    },
                }

                run_id = None
                run_job_id = int(job_id)
                last_error = None
                for attempt in (0, 1):
                    try:
                        resp = requests.post(
                            f"{host}/api/2.1/jobs/run-now",
                            headers={
                                "Authorization": f"Bearer {token}",
                                "Content-Type": "application/json",
                            },
                            json={**payload, "job_id": run_job_id},
                            timeout=30,
                        )
                        if resp.status_code >= 400:
                            body = (resp.text or "").upper()
                            if (
                                attempt == 0
                                and (resp.status_code == 404 or "INVALID_PARAMETER_VALUE" in body)
                            ):
                                _BASELINE_JOB_ID_CACHE.pop(host, None)
                                _BASELINE_JOB_SOURCE_CACHE.pop(host, None)
                                refreshed_job_id, refreshed_source = _resolve_cached_baseline_job_id(
                                    host=host,
                                    token=token,
                                    force_refresh=True,
                                )
                                if refreshed_job_id is None:
                                    raise RuntimeError(refreshed_source)
                                run_job_id = int(refreshed_job_id)
                                continue
                            resp.raise_for_status()
                        run_id = (resp.json() or {}).get("run_id", "unknown")
                        break
                    except Exception as run_exc:
                        last_error = run_exc
                        break

                if run_id is None:
                    steps.append({
                        "label": "Baseline computation",
                        "state": "error",
                        "detail": (
                            f"Failed to trigger baseline job: {str(last_error)[:180]}. "
                            "Onboarding continued."
                        ),
                    })
                    all_ok = False
                else:
                    if no_date_table:
                        window_text = "Full table"
                    elif bl_mode == "CUSTOM":
                        takeover_text = format_human_date(bl_takeover or auto_takeover_date(date.today()))
                        window_text = (
                            f"{format_human_date(bl_start)} to {format_human_date(bl_end)}; "
                            f"automatic from {takeover_text}"
                        )
                    else:
                        window_text = f"{format_human_date(bl_start)} to {format_human_date(bl_end)}"

                    run_url = f"{host}/jobs/{run_job_id}/runs/{run_id}"
                    auto_validation_date = format_human_date(date.today() - timedelta(days=1))
                    if is_modify_mode and newly_enabled_baseline_checks:
                        steps.append({
                            "label": "Baseline computation",
                            "state": "done",
                            "detail": html.Span([
                                f"Computing baselines for {len(newly_enabled_baseline_checks)} new checks... (run ",
                                html.A(
                                    str(run_id),
                                    href=run_url,
                                    target="_blank",
                                    rel="noopener noreferrer",
                                ),
                                ").",
                            ]),
                        })
                    else:
                        steps.append({
                            "label": "Baseline computation",
                            "state": "done",
                            "detail": html.Span([
                                "Baseline job started (run ",
                                html.A(
                                    str(run_id),
                                    href=run_url,
                                    target="_blank",
                                    rel="noopener noreferrer",
                                ),
                                f") — {window_text}. Baseline started; validation for {auto_validation_date} will run automatically after it finishes. Track it on Validation Results.",
                            ]),
                        })

    log_warning = None
    try:
        final_baseline = {
            **(baseline or {}),
            "mode": bl_mode,
            "window_start": bl_start if bl_start else None,
            "window_end": bl_end if bl_end else None,
            "auto_takeover_date": bl_takeover or str(auto_takeover_date(date.today())),
            "baseline_window_type": "ROLLING",
            "baseline_history_start": None,
        }
        after_snapshot = build_config_snapshot(table_meta, col_config, table_checks, final_baseline)
        if is_modify_mode:
            before_snapshot = build_config_snapshot(
                (original_config or {}).get("table_meta") or {},
                (original_config or {}).get("col_config") or {},
                (original_config or {}).get("table_checks") or {},
                (original_config or {}).get("baseline") or {},
            )
            changes_summary = build_changes_summary_list(before_snapshot, after_snapshot)
            write_config_change_log(
                conn=conn,
                table_id=table_id_for_log,
                fully_qualified_name=fqn,
                change_type="MODIFY",
                changed_by="onboarding_wizard_modify",
                change_reason="Wizard modify save",
                config_before=before_snapshot,
                config_after=after_snapshot,
                changes_summary=changes_summary,
            )
        else:
            write_config_change_log(
                conn=conn,
                table_id=table_id_for_log,
                fully_qualified_name=fqn,
                change_type="REGISTER",
                changed_by="onboarding_wizard",
                change_reason="Wizard register",
                config_before=None,
                config_after=after_snapshot,
                changes_summary=[],
            )
    except Exception as log_exc:
        logger.exception("Could not write config change log for %s", fqn)
        log_warning = f"Config history logging failed: {str(log_exc)[:200]}"

    conn.close()

    return {
        "steps"     : steps,
        "done"      : True,
        "all_ok"    : all_ok,
        "col_count" : col_count,
        "val_count" : val_count,
        "tval_count": tval_count,
        "bl_count"  : bl_count,
        "log_warning": log_warning,
    }


# ══════════════════════════════════════════════════════════════════════════
# CALLBACKS
# ══════════════════════════════════════════════════════════════════════════
@callback(
    Output("ob-schema-alert", "children"),
    Input("ob-page-url", "search"),
    prevent_initial_call=False,
)
def render_schema_alert(_search):
    message = _schema_update_message(
        [
            "uc1_table_registry_b",
            "uc1_column_registry_b",
            "uc1_column_validation_registry_b",
            "uc1_table_validation_registry_b",
            "uc1_baseline_metrics_b",
            "uc1_config_change_log_b",
        ]
    )
    if not message:
        return ""
    return dbc.Alert(message, color="warning", className="py-2")


@callback(
    Output("ob-step", "data", allow_duplicate=True),
    Output("ob-table-meta", "data", allow_duplicate=True),
    Output("ob-col-config", "data", allow_duplicate=True),
    Output("ob-table-checks", "data", allow_duplicate=True),
    Output("ob-baseline", "data", allow_duplicate=True),
    Output("ob-original-config", "data", allow_duplicate=True),
    Output("ob-alert", "children", allow_duplicate=True),
    Input("ob-page-url", "search"),
    prevent_initial_call="initial_duplicate",
)
def init_modify_mode(search):
    schema_message = _schema_update_message(
        [
            "uc1_table_registry_b",
            "uc1_column_registry_b",
            "uc1_column_validation_registry_b",
            "uc1_table_validation_registry_b",
            "uc1_baseline_metrics_b",
        ]
    )
    if schema_message:
        return 1, {}, {}, {}, {}, {}, dbc.Alert(schema_message, color="warning", className="py-2")

    params = parse_qs((search or "").lstrip("?"))
    mode = str((params.get("mode") or [""])[0] or "").strip().lower()
    fqn = str((params.get("fqn") or [""])[0] or "").strip()
    if mode != "modify":
        raise dash.exceptions.PreventUpdate
    if not fqn:
        return 1, {}, {}, {}, {}, {}, error_alert("Missing fqn for modify mode. Go back to Onboarding History.")

    try:
        loaded = _load_existing_config(fqn)
    except Exception as e:
        logger.exception("init_modify_mode failed while loading config for %s", fqn)
        return (
            1, {}, {}, {}, {}, {},
            dbc.Alert(
                [
                    html.Span(f"Cannot open modify mode for {fqn}: {str(e)} "),
                    html.A("Back to Onboarding History", href="/onboarding-history", className="ms-1"),
                ],
                color="danger",
                className="py-2",
            ),
        )
    if not loaded.get("ok"):
        return (
            1, {}, {}, {}, {}, {},
            dbc.Alert(
                [
                    html.Span(f"Cannot open modify mode for {fqn}: {loaded.get('error')} "),
                    html.A("Back to Onboarding History", href="/onboarding-history", className="ms-1"),
                ],
                color="danger",
                className="py-2",
            ),
        )
    return (
        1,
        loaded["table_meta"],
        loaded["col_config"],
        loaded["table_checks"],
        loaded["baseline"],
        loaded["original_config"],
        dbc.Alert(f"Loaded existing configuration for {fqn}.", color="info", className="py-2"),
    )


@callback(
    Output("ob-registered-modal", "is_open", allow_duplicate=True),
    Input("ob-registered-modal-close", "n_clicks"),
    prevent_initial_call=True,
)
def close_registered_modal(_n):
    return False


@callback(
    Output("ob-exec-modal",      "is_open",  allow_duplicate=True),
    Output("ob-exec-modal-body", "children", allow_duplicate=True),
    Output("ob-exec-status",     "data",     allow_duplicate=True),
    Input("ob-execute-btn-visible", "n_clicks"),
    State("ob-table-meta",   "data"),
    prevent_initial_call=True,
)
def open_exec_modal(n_clicks, table_meta):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate

    tname = (table_meta or {}).get("table_name", "")
    fqn   = (table_meta or {}).get("fqn", "")
    is_modify_mode = str((table_meta or {}).get("mode") or "").lower() == "modify"
    if fqn:
        try:
            validate_identifier(fqn)
            execute_query(f"SELECT 1 FROM {fqn} LIMIT 1")
        except Exception:
            blocked_body = dbc.Alert(
                "The Data Sentinel app can't read this table. Ask for SELECT access first.",
                color="danger",
                className="mb-0",
            )
            return True, blocked_body, {"pending": False}

    # Build pending UI
    pending_body = html.Div([
        html.Div([
            html.Small("Table: ", style={"color": TEXT_MUTED,
                                         "fontSize": "12px"}),
            html.Small(fqn or tname,
                       style={"color"     : TEXT_PRIMARY,
                              "fontWeight": "600",
                              "fontSize"  : "12px",
                              "fontFamily": "monospace"}),
        ], style={"marginBottom": "16px"}),

        dbc.Progress(
            value    = 0,
            animated = True,
            striped  = True,
            color    = "primary",
            style    = {"height": "8px", "marginBottom": "24px"},
        ),

        html.Div([
            dbc.Spinner(size="sm", color="primary",
                        spinner_style={"marginRight": "10px"}),
            html.Span("Saving changes in progress — please wait…" if is_modify_mode else "Onboarding in progress — please wait…",
                      style={"color"    : TEXT_PRIMARY,
                             "fontSize" : "14px",
                             "fontWeight": "500"}),
        ], style={"display"    : "flex",
                  "alignItems" : "center",
                  "marginBottom": "24px"}),

        html.Div([
            html.Div([
                dbc.Row([
                    dbc.Col(
                        html.Span("○", style={"fontSize"   : "16px",
                                              "color"      : STEP_INACTIVE,
                                              "marginRight": "10px"}),
                        md=1,
                        style={"display": "flex", "alignItems": "center"}
                    ),
                    dbc.Col(
                        html.Span(label,
                                  style={"color"   : TEXT_MUTED,
                                         "fontSize": "13px"}),
                        md=11
                    ),
                ], className="align-items-center"),
            ], style={"padding"        : "10px 16px",
                      "borderBottom"   : f"1px solid {BORDER_COLOR}",
                      "backgroundColor": PAGE_BG})
            for label in [
                "Registering table in registry",
                "Registering columns",
                "Configuring column validation rules",
                "Configuring table-level checks",
                "Computing statistical baselines",
                "Syncing table validation job",
            ]
        ], style={"border"      : f"1px solid {BORDER_COLOR}",
                  "borderRadius": "8px",
                  "overflow"    : "hidden"}),
    ])

    return True, pending_body, {"pending": True}

@callback(
    Output("ob-exec-modal-body", "children", allow_duplicate=True),
    Output("ob-exec-status",     "data",     allow_duplicate=True),
    Input("ob-exec-status",      "data"),
    State("ob-table-meta",   "data"),
    State("ob-col-config",   "data"),
    State("ob-table-checks", "data"),
    State("ob-baseline",     "data"),
    State("ob-original-config", "data"),
    background=True,
    prevent_initial_call=True,
)
def run_onboarding(
    status, table_meta, col_config, table_checks, baseline, original_config
):
    # Only run when status is pending
    if not status or not status.get("pending"):
        raise dash.exceptions.PreventUpdate

    if not table_meta or not table_meta.get("table_name"):
        raise dash.exceptions.PreventUpdate

    tname = table_meta.get("table_name", "")
    fqn   = table_meta.get("fqn", "")
    is_modify_mode = str((table_meta or {}).get("mode") or "").lower() == "modify"

    # Run onboarding
    results = _run_onboarding(
        table_meta, col_config, table_checks, baseline, original_config
    )

    steps      = results.get("steps",     [])
    ok         = results.get("all_ok",    False)
    col_count  = results.get("col_count",  0)
    val_count  = results.get("val_count",  0)
    tval_count = results.get("tval_count", 0)
    bl_count   = results.get("bl_count",   0)
    log_warning = str(results.get("log_warning") or "").strip()

    done_count = sum(1 for s in steps
                     if s.get("state") in ("done", "error"))
    pct = int((done_count / len(steps)) * 100) if steps else 100

    # Build step rows
    step_rows = []
    for s in steps:
        state  = s.get("state",  "pending")
        label  = s.get("label",  "")
        detail = s.get("detail", "")

        if state == "done":
            icon       = "✅"
            icon_color = STEP_COMPLETE
            lbl_color  = TEXT_PRIMARY
            row_bg     = "rgba(0, 200, 81, 0.08)"
        elif state == "error":
            icon       = "❌"
            icon_color = "#dc3545"
            lbl_color  = "#dc3545"
            row_bg     = "rgba(220, 53, 69, 0.08)"
        else:
            icon       = "○"
            icon_color = STEP_INACTIVE
            lbl_color  = TEXT_MUTED
            row_bg     = PAGE_BG

        step_rows.append(
            html.Div([
                dbc.Row([
                    dbc.Col(
                        html.Span(icon,
                                  style={"fontSize"   : "18px",
                                         "color"      : icon_color,
                                         "marginRight": "8px"}),
                        md=1,
                        style={"display"   : "flex",
                               "alignItems": "center"}
                    ),
                    dbc.Col([
                        html.Div(label,
                                 style={"fontWeight": "600",
                                        "color"     : lbl_color,
                                        "fontSize"  : "13px"}),
                        html.Small(detail,
                                   style={"color"   : TEXT_MUTED,
                                          "fontSize": "11px"}),
                    ], md=11),
                ], className="align-items-center"),
            ], style={
                "padding"        : "10px 16px",
                "borderBottom"   : f"1px solid {BORDER_COLOR}",
                "backgroundColor": row_bg,
            })
        )

    error_steps = [s for s in steps if s.get("state") == "error"]
    only_baseline_failed = (
        len(error_steps) == 1
        and str(error_steps[0].get("label") or "").strip() == "Baseline computation"
    )

    # Banner
    if ok:
        banner = dbc.Alert([
            html.H5("🎉 Changes Saved!" if is_modify_mode else "🎉 Table Successfully Onboarded!",
                    className="mb-1"),
            html.P(
                (
                    f"{tname} configuration is updated."
                    if is_modify_mode else
                    f"{tname} is now registered and ready for automated data quality monitoring."
                ),
                className="mb-0",
                style={"fontSize": "13px"}
            ),
        ], color="success", className="mb-3")
    elif only_baseline_failed:
        banner = dbc.Alert([
            html.H5("🟠 Onboarding complete — baseline not started",
                    className="mb-1"),
            html.P(
                "Table setup is complete. Baseline start failed in this run.",
                className="mb-0",
                style={"fontSize": "13px"}
            ),
        ], color="warning", className="mb-3")
    else:
        banner = dbc.Alert([
            html.H5("⚠️ Completed with Errors",
                    className="mb-1"),
            html.P(
                "Some steps failed. Successful steps have been saved.",
                className="mb-0",
                style={"fontSize": "13px"}
            ),
        ], color="warning", className="mb-3")

    # Stats
    def stat_box(label, value):
        return html.Div([
            html.Div(str(value),
                     style={"fontSize"  : "28px",
                             "fontWeight": "800",
                             "color"     : STEP_COMPLETE,
                             "fontFamily": "monospace",
                             "lineHeight": "1"}),
            html.Small(label, style=MUTED_STYLE),
        ], style={
            "textAlign"      : "center",
            "padding"        : "14px 8px",
            "backgroundColor": PAGE_BG,
            "borderRadius"   : "8px",
            "border"         : f"1px solid {BORDER_COLOR}",
        })

    stats = dbc.Row([
        dbc.Col(stat_box("Columns",    col_count),  md=3),
        dbc.Col(stat_box("Col Rules",  val_count),  md=3),
        dbc.Col(stat_box("Tbl Checks", tval_count), md=3),
        dbc.Col(stat_box("Baselines",  bl_count),   md=3),
    ], className="mb-3 g-2")

    # Action buttons
    action_buttons = dbc.Row([
        dbc.Col([
            dbc.Button("🔍 View Validation Results",
                       href="/validation-results",
                       color="primary", size="sm",
                       style={"marginRight": "8px",
                              "fontWeight" : "600"}),
            dbc.Button("📚 Onboarding History",
                       href=(
                           f"/onboarding-history?fqn={quote(fqn, safe='')}&msg=changes_saved"
                           if is_modify_mode else
                           f"/onboarding-history?fqn={quote(fqn, safe='')}"
                       ),
                       color="outline-secondary",
                       outline=True, size="sm",
                       style={"marginRight": "8px"}),
            dbc.Button("➕ Onboard Another",
                       id="ob-restart-btn",
                       color="outline-primary",
                       outline=True, size="sm"),
        ], className="d-flex flex-wrap gap-2"),
    ], className="mt-3")

    # Table info
    table_info = html.Div([
        html.Small("Table: ",
                   style={"color": TEXT_MUTED, "fontSize": "12px"}),
        html.Small(fqn or tname,
                   style={"color"     : TEXT_PRIMARY,
                          "fontWeight": "600",
                          "fontSize"  : "12px",
                          "fontFamily": "monospace"}),
    ], style={"marginBottom": "16px"})

    modal_body_children = [
        table_info,
        dbc.Progress(
            value = pct,
            label = f"{pct}%",
            color = "success" if ok else "warning",
            style = {"height": "8px", "marginBottom": "20px"},
        ),
        banner,
    ]
    if log_warning:
        modal_body_children.append(dbc.Alert(log_warning, color="warning", className="mb-3 py-2"))
    modal_body_children.extend([
        stats,
        html.Div(step_rows, style={
            "border"         : f"1px solid {BORDER_COLOR}",
            "borderRadius"   : "8px",
            "overflow"       : "hidden",
            "marginBottom"   : "16px",
            "backgroundColor": CARD_BG,
        }),
        action_buttons,
    ])
    modal_body = html.Div(modal_body_children)

    # Clear pending flag in status
    results["pending"] = False
    return modal_body, results
# ── Catalog options on page load ───────────────────────────────────────────

@callback(
    Output("ob-catalog", "options"),
    Output("ob-catalog", "value"),
    Input("ob-wizard-page", "id"),
    State("ob-table-meta", "data"),
)
def load_catalogs(_, table_meta):
    try:
        df = execute_query("SHOW CATALOGS")
        logger.info(f"load_catalogs: {df.columns.tolist()} "
                    f"{len(df)} rows")
        if df.empty:
            return [], None
        col     = _find_col(
            df, ["catalog", "catalogName", "catalog_name"],
            fallback_idx=0
        )
        options = [{"label": r, "value": r}
                   for r in df[col].tolist()]
        prefill_catalog = str((table_meta or {}).get("catalog") or "").strip()
        if prefill_catalog and any(o["value"] == prefill_catalog for o in options):
            default = prefill_catalog
        else:
            default = TARGET_CATALOG if any(
            o["value"] == TARGET_CATALOG for o in options
            ) else None
        return options, default
    except Exception as e:
        logger.error(f"load_catalogs failed: {e}")
        return [], None


# ── Schema options ─────────────────────────────────────────────────────────

@callback(
    Output("ob-schema", "placeholder", allow_duplicate=True),
    Input("ob-catalog", "value"),
    State("ob-table-meta", "data"),
    prevent_initial_call=True,
)
def mark_schema_loading(catalog, table_meta=None):
    if str((table_meta or {}).get("mode") or "").lower() == "modify":
        raise dash.exceptions.PreventUpdate
    if not catalog:
        return "Select catalog first…"
    return "Loading schemas…"


@callback(
    Output("ob-schema",  "options"),
    Output("ob-schema",  "value"),
    Output("ob-schema",  "placeholder"),
    Input("ob-catalog",  "value"),
    State("ob-catalog",  "value"),
    State("ob-table-meta", "data"),
)
def load_schemas(catalog, selected_catalog, table_meta=None):
    if str((table_meta or {}).get("mode") or "").lower() == "modify":
        schema_val = str((table_meta or {}).get("schema") or "").strip()
        if schema_val:
            return [{"label": schema_val, "value": schema_val}], schema_val, "Select schema…"
        raise dash.exceptions.PreventUpdate
    if not catalog:
        return [], None, "Select catalog first…"
    try:
        validate_identifier(catalog)
        df = execute_query(f"SHOW SCHEMAS IN {catalog}")
        if str(selected_catalog or "").strip() != str(catalog or "").strip():
            raise dash.exceptions.PreventUpdate
        if df.empty:
            return [], None, "No schemas found"
        col = _find_col(
            df,
            ["databaseName", "namespace", "schema", "schemaName"],
            fallback_idx=0
        )
        return (
            [{"label": r, "value": r} for r in df[col].tolist()],
            None,
            "Select schema…"
        )
    except dash.exceptions.PreventUpdate:
        raise
    except Exception as e:
        logger.error(f"load_schemas failed: {e}")
        return [], None, f"Error: {e}"


# ── Table options ──────────────────────────────────────────────────────────

@callback(
    Output("ob-table",  "options"),
    Output("ob-table",  "value"),
    Output("ob-table",  "placeholder"),
    Input("ob-catalog", "value"),
    Input("ob-schema",  "value"),
    State("ob-catalog", "value"),
    State("ob-schema",  "value"),
    State("ob-table-meta", "data"),
)
def load_tables(catalog, schema, selected_catalog, selected_schema, table_meta=None):
    if str((table_meta or {}).get("mode") or "").lower() == "modify":
        table_val = str((table_meta or {}).get("table_name") or "").strip()
        if table_val:
            return [{"label": table_val, "value": table_val}], table_val, "Select table…"
        raise dash.exceptions.PreventUpdate
    if not schema or not catalog:
        return [], None, "Select schema first…"
    try:
        triggered_id = dash.ctx.triggered_id
    except Exception:
        triggered_id = None
    if triggered_id == "ob-catalog":
        return [], None, "Select schema first…"
    try:
        df = execute_query(
            f"SHOW TABLES IN {catalog}.{schema}"
        )
        if str(selected_catalog or "").strip() != str(catalog or "").strip():
            raise dash.exceptions.PreventUpdate
        if str(selected_schema or "").strip() != str(schema or "").strip():
            raise dash.exceptions.PreventUpdate
        if df.empty:
            return [], None, "No tables found"
        col = _find_col(
            df,
            ["tableName", "table_name", "table"],
            fallback_idx=1
        )
        return (
            [{"label": r, "value": r} for r in df[col].tolist()],
            None,
            "Select table…"
        )
    except dash.exceptions.PreventUpdate:
        raise
    except Exception as e:
        logger.error(f"load_tables failed: {e}")
        return [], None, f"Error: {e}"


def _bt(name: str) -> str:
    return "`" + str(name or "").replace("`", "``") + "`"


def _sql_str(value: str) -> str:
    return "'" + str(value or "").replace("'", "''") + "'"


def _date_parse_expr(col_name: str, dtype_norm: str, numeric_mode: str = None) -> str:
    c = _bt(col_name)
    if dtype_norm == "DATE":
        return c
    if dtype_norm in {"TIMESTAMP", "TIMESTAMP_NTZ"} or dtype_norm.startswith("TIMESTAMP"):
        return f"TO_DATE({c})"
    if dtype_norm == "STRING":
        return f"COALESCE(TRY_TO_DATE({c}), TO_DATE(TRY_TO_TIMESTAMP({c})), TRY_TO_DATE({c}, 'yyyyMMdd'))"
    if dtype_norm in {"INT", "BIGINT", "LONG"}:
        if numeric_mode == "yyyymmdd":
            return f"TRY_TO_DATE(CAST({c} AS STRING), 'yyyyMMdd')"
        if numeric_mode == "epoch_seconds":
            return f"TO_DATE(TIMESTAMP_SECONDS(CAST({c} AS BIGINT)))"
        if numeric_mode == "epoch_millis":
            return f"TO_DATE(TIMESTAMP_MILLIS(CAST({c} AS BIGINT)))"
        return None
    return None


def _extract_json_obj(payload):
    if isinstance(payload, dict):
        return payload

    text = str(payload or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?", "", text).strip()
        text = re.sub(r"```$", "", text).strip()

    objs = []
    depth = 0
    start = None
    in_str = False
    escape = False
    for i, ch in enumerate(text):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue

        if ch == '"':
            in_str = True
            continue

        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
            continue

        if ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start is not None:
                objs.append(text[start:i + 1])
                start = None

    for obj in reversed(objs):
        try:
            return json.loads(obj)
        except Exception:
            continue

    if text.startswith("{") and text.endswith("}"):
        return json.loads(text)

    raise ValueError("LLM response did not contain valid JSON object")


def _extract_text_parts(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict):
                if p.get("type") == "text" and p.get("text"):
                    parts.append(str(p.get("text")))
                elif "text" in p and p.get("text"):
                    parts.append(str(p.get("text")))
            elif isinstance(p, str):
                parts.append(p)
        return "\n".join([p for p in parts if p])
    return str(content or "")


def _extract_llm_content(resp_json):
    if isinstance(resp_json, dict):
        choices = resp_json.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message", {})
            if isinstance(msg, dict) and msg.get("content") is not None:
                return _extract_text_parts(msg.get("content"))

        preds = resp_json.get("predictions")
        if isinstance(preds, list) and preds:
            first = preds[0]
            if isinstance(first, dict):
                if first.get("content") is not None:
                    return _extract_text_parts(first.get("content"))
                if first.get("text") is not None:
                    return str(first.get("text"))
                return json.dumps(first)
            return first

        if resp_json.get("output") is not None:
            return _extract_text_parts(resp_json.get("output"))

    return resp_json


def _compact_for_prompt(obj):
    if isinstance(obj, dict):
        return {k: _compact_for_prompt(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_compact_for_prompt(v) for v in obj]
    if isinstance(obj, float):
        return round(obj, 1)
    return obj


def _truncate_text(text, max_len=200):
    s = str(text or "").strip()
    if len(s) <= max_len:
        return s
    return s[:max_len - 3] + "..."


def _is_true_business_date_name(name: str) -> bool:
    return str(name or "").strip().lower() in {"date", "business_date", "event_date"}


def _is_load_time_name(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low:
        return False
    if low == "__start_at":
        return True
    hints = ("updated", "modified", "load", "ingest", "inserted", "processed")
    return any(h in low for h in hints)


def _dtype_norm(dtype: str) -> str:
    return str(dtype or "").upper().split("<")[0].split("(")[0].strip()


def _is_date_dtype(dtype: str) -> bool:
    norm = _dtype_norm(dtype)
    return norm in {"DATE", "DATETIME"} or norm.startswith("TIMESTAMP")


def _split_name_parts(name: str) -> list:
    s = str(name or "").strip()
    if not s:
        return []
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", s.lower()) if p]
    return parts


def _is_obvious_non_date_column(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low:
        return True
    if low in {"__start_at", "__end_at"}:
        return False
    if low.endswith("_seconds") or low.endswith("_diff"):
        return True
    if low in {
        "id", "name", "code", "description", "category",
        "type", "status", "source", "owner", "email",
    }:
        return True
    non_date_suffixes = ("_id", "_name", "_code", "_desc", "_description", "_category")
    return any(low.endswith(sfx) for sfx in non_date_suffixes)


def _looks_date_like_name(name: str) -> bool:
    parts = _split_name_parts(name)
    if not parts:
        return False
    hints = {
        "date", "dt", "day", "time", "ts", "start", "end",
        "timestamp", "created", "updated", "event",
    }
    if str(name or "").strip().lower() in {"__start_at", "__end_at"}:
        return True
    return any(p in hints for p in parts)


def _is_strong_date_candidate(name: str, dtype: str) -> bool:
    low = str(name or "").strip().lower()
    if low in {"date", "business_date", "event_date", "measurement_date", "__start_at"}:
        return True
    return low.endswith("_date")


def _infer_numeric_date_mode(fqn: str, col_name: str) -> str:
    try:
        validate_identifier(fqn)
        validate_identifier(col_name)
        c = _bt(col_name)
        sample_sql = f"""
            SELECT
                MIN(LENGTH(TRIM(CAST({c} AS STRING)))) AS min_len,
                MAX(LENGTH(TRIM(CAST({c} AS STRING)))) AS max_len,
                MIN(CAST({c} AS BIGINT)) AS min_val,
                MAX(CAST({c} AS BIGINT)) AS max_val
            FROM (
                SELECT {c}
                FROM {fqn}
                WHERE {c} IS NOT NULL
                LIMIT 1000
            ) s
        """
        df = execute_query(sample_sql)
        if df is None or df.empty:
            return None
        row = df.iloc[0]
        min_len = _safe_int(row.get("min_len"))
        max_len = _safe_int(row.get("max_len"))
        min_val = _safe_int(row.get("min_val"))
        max_val = _safe_int(row.get("max_val"))
        if min_len == 8 and max_len == 8:
            return "yyyymmdd"
        if min_len == 10 and max_len == 10 and min_val is not None and max_val is not None:
            if 946684800 <= min_val <= 4102444800 and 946684800 <= max_val <= 4102444800:
                return "epoch_seconds"
        if min_len == 13 and max_len == 13 and min_val is not None and max_val is not None:
            if 946684800000 <= min_val <= 4102444800000 and 946684800000 <= max_val <= 4102444800000:
                return "epoch_millis"
    except Exception as e:
        logger.warning("Numeric date sample check failed for %s.%s: %s", fqn, col_name, str(e))
    return None


def _get_date_column_options(columns_dict, saved_date_column=None, fqn: str = None):
    date_cols = []
    dropped_candidates = []
    for cname, dtype in (columns_dict or {}).items():
        cname = str(cname or "").strip()
        dtype = str(dtype or "").strip()
        if not cname or cname.startswith("#"):
            continue
        dtype_norm = _dtype_norm(dtype)
        if is_complex_dtype(dtype):
            continue
        if dtype_norm in {"DOUBLE", "FLOAT", "DECIMAL", "BOOLEAN", "BINARY"}:
            continue
        include = False
        parse_mode = None
        if dtype_norm in {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ"} or dtype_norm.startswith("TIMESTAMP"):
            include = True
        elif dtype_norm == "STRING":
            include = _looks_date_like_name(cname) and not _is_obvious_non_date_column(cname)
        elif dtype_norm in {"INT", "BIGINT", "LONG"}:
            if _looks_date_like_name(cname) and not _is_obvious_non_date_column(cname) and fqn:
                parse_mode = _infer_numeric_date_mode(fqn, cname)
                include = parse_mode is not None
                if not include:
                    dropped_candidates.append({
                        "name": cname,
                        "dtype": dtype_norm,
                        "reason": f"could not be read as a date ({dtype_norm})",
                    })
        if not include:
            continue
        tag = dtype_norm
        if not tag:
            tag = "UNKNOWN"
        date_cols.append({"name": cname, "dtype": tag, "tag": tag, "parse_mode": parse_mode})

    saved = str(saved_date_column or "").strip()
    if saved and saved != _NO_DATE_COL_VALUE and saved not in {c["name"] for c in date_cols}:
        saved_dtype = str((columns_dict or {}).get(saved) or "STRING").strip()
        date_cols.append({
            "name": saved,
            "dtype": _dtype_norm(saved_dtype) or "STRING",
            "tag": _dtype_norm(saved_dtype) or "STRING",
            "parse_mode": None,
        })

    options = []
    for c in date_cols:
        base_label = f"{c['name']}  ({c['tag']})"
        if _is_scd2_end_marker_column(c["name"]):
            options.append({
                "label": f"{base_label}  • not recommended (SCD2 end marker)",
                "value": c["name"],
                "disabled": True,
            })
        else:
            options.append({"label": base_label, "value": c["name"]})
    return options, date_cols, dropped_candidates


def _pick_rule_default_date_column(date_cols: list, has_end_at: bool) -> str:
    if not date_cols:
        return _NO_DATE_COL_VALUE

    col_by_lower = {str(c.get("name") or "").lower(): str(c.get("name") or "") for c in date_cols}
    base_priority = [
        "business_date", "date", "event_date", "inserted_dt", "updated_dt",
        "created", "updated", "created_at", "updated_at",
        "transaction_date", "load_date",
        "created_date", "modified_date", "run_date",
        "partition_date", "record_date", "file_date",
        "__start_at",
    ]

    if has_end_at:
        scd2_priority = ["business_date", "date", "event_date", "__start_at"]
        for p in scd2_priority:
            if p in col_by_lower:
                return col_by_lower[p]
        for p in base_priority:
            if p in {"created", "updated", "created_at", "updated_at"}:
                continue
            if p in col_by_lower:
                return col_by_lower[p]
    else:
        for p in base_priority:
            if p in col_by_lower:
                return col_by_lower[p]

    return str(date_cols[0].get("name") or _NO_DATE_COL_VALUE)


def _profile_is_empty(profile: dict) -> bool:
    profiles = ((profile or {}).get("profiles") or {}).get("ALL") or {}
    if not profiles:
        return True
    for p in profiles.values():
        if any(
            (p or {}).get(k) is not None
            for k in (
                "coverage_pct",
                "rows_per_day",
                "steadiness",
                "rows_per_day_avg_30d",
                "rows_per_day_stddev_30d",
                "days_with_zero_rows_30d",
                "null_pct",
                "distinct_dates",
                "days_since_max",
            )
        ):
            return False
    return True


def _safe_int(v):
    try:
        if v is None or pd.isna(v):
            return None
    except Exception:
        pass
    try:
        return int(v)
    except Exception:
        return None


def _safe_float(v):
    try:
        if v is None or pd.isna(v):
            return None
    except Exception:
        pass
    try:
        return float(v)
    except Exception:
        return None


def _fmt_pct(v):
    try:
        if v is None or pd.isna(v):
            return "n/a"
    except Exception:
        if v is None:
            return "n/a"
    if _safe_float(v) is None:
        return "n/a"
    try:
        return f"{float(v):.1f}%"
    except Exception:
        return "n/a"


def _fmt_num(v):
    try:
        if v is None or pd.isna(v):
            return "n/a"
    except Exception:
        if v is None:
            return "n/a"
    if _safe_float(v) is None:
        return "n/a"
    try:
        return f"{float(v):.1f}"
    except Exception:
        return "n/a"


def _fmt_range(min_date, max_date):
    try:
        if min_date is not None and pd.isna(min_date):
            min_date = None
    except Exception:
        pass
    try:
        if max_date is not None and pd.isna(max_date):
            max_date = None
    except Exception:
        pass
    if not min_date and not max_date:
        return "n/a"
    return f"{min_date or 'n/a'} to {max_date or 'n/a'}"


def _is_scd2_end_marker_column(col_name: str) -> bool:
    name = str(col_name or "").strip().lower()
    if not name:
        return False
    if name in {"__end_at", "__ds_end_at", "valid_to", "effective_to"}:
        return True
    if name.endswith("_end_at") or name.endswith("valid_to") or name.endswith("effective_to"):
        return True
    return False


def _set_statement_timeout_seconds(seconds: int):
    stmts = [
        f"SET statement_timeout = {int(seconds)}",
        f"SET spark.databricks.execution.timeout = {int(seconds)}s",
        f"SET spark.sql.execution.timeout = {int(seconds)}s",
    ]
    for stmt in stmts:
        try:
            execute_query(stmt)
            return
        except Exception:
            continue


def _get_cached_date_advice(fqn: str):
    entry = _DATE_COL_ADVICE_CACHE.get(fqn)
    now = time.time()
    if not entry:
        return None
    if now >= entry.get("expires_at", 0):
        _DATE_COL_ADVICE_CACHE.pop(fqn, None)
        return None
    if entry.get("version") != _ADVICE_CACHE_VERSION:
        _DATE_COL_ADVICE_CACHE.pop(fqn, None)
        return None
    return entry.get("data")


def _set_cached_date_advice(fqn: str, data: dict):
    _DATE_COL_ADVICE_CACHE[fqn] = {
        "expires_at": time.time() + _DATE_ADVICE_TTL_SECONDS,
        "version": _ADVICE_CACHE_VERSION,
        "data": data,
    }


def _get_cached_key_advice(fqn: str):
    entry = _KEY_ADVICE_CACHE.get(fqn)
    now = time.time()
    if not entry:
        return None
    if now >= entry.get("expires_at", 0):
        _KEY_ADVICE_CACHE.pop(fqn, None)
        return None
    if entry.get("version") != _ADVICE_CACHE_VERSION:
        _KEY_ADVICE_CACHE.pop(fqn, None)
        return None
    return entry.get("data")


def _set_cached_key_advice(fqn: str, data: dict):
    _KEY_ADVICE_CACHE[fqn] = {
        "expires_at": time.time() + _DATE_ADVICE_TTL_SECONDS,
        "version": _ADVICE_CACHE_VERSION,
        "data": data,
    }


def _profile_date_candidates(fqn: str, candidates: list, has_end_at: bool, _allow_split_fallback: bool = True) -> dict:
    validated = []
    dropped = {}
    for c in candidates:
        name = c.get("name")
        try:
            validate_identifier(name)
        except ValueError:
            logger.warning(f"Skipping candidate with invalid identifier: {name}")
            dropped[str(name or "")] = "invalid identifier"
            continue

        try:
            dtype_norm = c.get("dtype", "STRING").upper().split("(")[0].split("<")[0].strip()
            parse_mode = c.get("parse_mode")
            expr = _date_parse_expr(name, dtype_norm, numeric_mode=parse_mode)
            if not expr:
                dropped[name] = f"could not be read as a date ({dtype_norm})"
                continue
            c_copy = dict(c)
            c_copy["dtype"] = dtype_norm
            c_copy["_date_expr"] = expr
            validated.append(c_copy)
        except Exception:
            logger.exception("Unexpected error while preparing date candidate %s for %s", name, fqn)
            raise

    if not validated:
        return {"is_scd2": bool(has_end_at), "profiles": {}, "pairs": {}, "dropped_candidates": dropped}

    parsed_selects = []
    aliases = []
    lower_name_map = {}
    for i, c in enumerate(validated):
        cname = c["name"]
        dtype_norm = c.get("dtype", "STRING").upper().split("(")[0].split("<")[0].strip()
        raw_alias = f"c{i}_raw"
        dt_alias = f"c{i}_dt"
        parsed_selects.append(f"{_bt(cname)} AS {_bt(raw_alias)}")
        parsed_selects.append(f"{c['_date_expr']} AS {_bt(dt_alias)}")
        aliases.append(
            {
                "name": cname,
                "dtype": dtype_norm,
                "raw_alias": raw_alias,
                "dt_alias": dt_alias,
            }
        )
        lower_name_map[cname.lower()] = cname

    if has_end_at:
        parsed_selects.append(f"{_bt('__END_AT')} AS {_bt('__ds_end_at')}")

    current_pred = f"{_bt('__ds_end_at')} IS NULL" if has_end_at else "TRUE"

    candidate_type_rows = []
    candidate_union_rows = []
    for a in aliases:
        cand_sql = _sql_str(a["name"])
        dtype_sql = _sql_str(a["dtype"])
        d_expr = f"CAST({_bt(a['dt_alias'])} AS DATE)"
        raw_expr = _bt(a["raw_alias"])
        candidate_type_rows.append(f"SELECT {cand_sql} AS candidate, {dtype_sql} AS dtype")
        candidate_union_rows.append(
            f"""
            SELECT
                {cand_sql} AS candidate,
                {d_expr} AS d,
                CASE WHEN {raw_expr} IS NOT NULL THEN 1 ELSE 0 END AS has_raw
            FROM source
            """
        )

    pair_defs = []
    scd_start = lower_name_map.get("__start_at")
    if scd_start:
        for a in aliases:
            if a["name"] != scd_start:
                pair_defs.append((a["name"], scd_start))

    updated = lower_name_map.get("updated")
    created = lower_name_map.get("created")
    plain_start = lower_name_map.get("start")
    if updated and scd_start:
        pair_defs.append((scd_start, updated))
        pair_defs.append((updated, scd_start))
    if created and plain_start:
        pair_defs.append((created, plain_start))
        pair_defs.append((plain_start, created))

    pair_defs = list(dict.fromkeys(pair_defs))
    alias_by_name = {a["name"]: a for a in aliases}
    pair_rows = []
    for left, right in pair_defs:
        ldt = f"CAST({_bt(alias_by_name[left]['dt_alias'])} AS DATE)"
        rdt = f"CAST({_bt(alias_by_name[right]['dt_alias'])} AS DATE)"
        pair_rows.append(
            f"""
            SELECT
                'PAIR' AS row_type,
                'ALL' AS scope_name,
                {_sql_str(left)} AS candidate,
                CAST(NULL AS STRING) AS dtype,
                CAST(NULL AS DOUBLE) AS null_pct,
                CAST(NULL AS DOUBLE) AS parse_fail_pct,
                CAST(NULL AS BIGINT) AS distinct_dates,
                CAST(NULL AS DATE) AS min_date,
                CAST(NULL AS DATE) AS max_date,
                CAST(NULL AS BIGINT) AS days_since_max,
                CAST(NULL AS DOUBLE) AS rows_per_day_avg_30d,
                CAST(NULL AS DOUBLE) AS rows_per_day_min_30d,
                CAST(NULL AS DOUBLE) AS rows_per_day_max_30d,
                CAST(NULL AS DOUBLE) AS rows_per_day_stddev_30d,
                CAST(NULL AS BIGINT) AS days_with_zero_rows_30d,
                {_sql_str(right)} AS other_candidate,
                100.0 * SUM(CASE WHEN {ldt} IS NOT NULL AND {rdt} IS NOT NULL AND {ldt} = {rdt} THEN 1 ELSE 0 END)
                    / NULLIF(SUM(CASE WHEN {ldt} IS NOT NULL THEN 1 ELSE 0 END), 0) AS pct_rows_equal_to_other_candidate,
                CAST(NULL AS DOUBLE) AS coverage_pct,
                CAST(NULL AS DOUBLE) AS rows_per_day,
                CAST(NULL AS DOUBLE) AS steadiness,
                CAST(NULL AS DOUBLE) AS top_day_pct,
                CAST(NULL AS DOUBLE) AS future_pct,
                CAST(NULL AS DOUBLE) AS rows_per_day_median_60d
            FROM source
            """
        )

    profile_rows_sql = """
        SELECT
            'PROFILE' AS row_type,
            'ALL' AS scope_name,
            b.candidate AS candidate,
            t.dtype AS dtype,
            b.null_pct AS null_pct,
            b.parse_fail_pct AS parse_fail_pct,
            b.distinct_dates AS distinct_dates,
            b.min_date AS min_date,
            b.max_date AS max_date,
            b.days_since_max AS days_since_max,
            d.rows_per_day_avg_60d AS rows_per_day_avg_30d,
            d.rows_per_day_min_60d AS rows_per_day_min_30d,
            d.rows_per_day_max_60d AS rows_per_day_max_30d,
            d.rows_per_day_stddev_60d AS rows_per_day_stddev_30d,
            d.days_with_zero_rows_60d AS days_with_zero_rows_30d,
            CAST(NULL AS STRING) AS other_candidate,
            CAST(NULL AS DOUBLE) AS pct_rows_equal_to_other_candidate,
            (100.0 * COALESCE(d.days_with_rows_60d, 0) / 60.0) AS coverage_pct,
            d.rows_per_day_median_60d AS rows_per_day,
            CASE
                WHEN COALESCE(d.rows_per_day_avg_60d, 0) <= 0 THEN 0.0
                ELSE GREATEST(0.0, 100.0 - 100.0 * COALESCE(d.rows_per_day_stddev_60d, 0.0) / d.rows_per_day_avg_60d)
            END AS steadiness,
            CASE
                WHEN COALESCE(d.rows_60d, 0) <= 0 THEN NULL
                ELSE 100.0 * COALESCE(d.busiest_day_rows_60d, 0) / d.rows_60d
            END AS top_day_pct,
            b.future_pct AS future_pct,
            d.rows_per_day_median_60d AS rows_per_day_median_60d
        FROM base_stats b
        LEFT JOIN daily_stats d ON d.candidate = b.candidate
        LEFT JOIN candidate_types t ON t.candidate = b.candidate
    """

    sql = f"""
        WITH parsed_src AS (
            SELECT
                {', '.join(parsed_selects)}
            FROM {fqn}
        ),
        source AS (
            SELECT *
            FROM parsed_src
            WHERE {current_pred}
        ),
        candidate_types AS (
            {' UNION ALL '.join(candidate_type_rows)}
        ),
        candidate_rows AS (
            {' UNION ALL '.join(candidate_union_rows)}
        ),
        base_stats AS (
            SELECT
                candidate,
                COUNT(*) AS row_count,
                100.0 * AVG(CASE WHEN d IS NULL THEN 1.0 ELSE 0.0 END) AS null_pct,
                100.0 * SUM(CASE WHEN has_raw = 1 AND d IS NULL THEN 1 ELSE 0 END)
                    / NULLIF(SUM(has_raw), 0) AS parse_fail_pct,
                COUNT(DISTINCT d) AS distinct_dates,
                MIN(d) AS min_date,
                MAX(d) AS max_date,
                DATEDIFF(CURRENT_DATE(), MAX(d)) AS days_since_max,
                100.0 * AVG(CASE WHEN d > CURRENT_DATE() THEN 1.0 ELSE 0.0 END) AS future_pct
            FROM candidate_rows
            GROUP BY candidate
        ),
        daily_counts AS (
            SELECT
                candidate,
                d,
                COUNT(*) AS cnt
            FROM candidate_rows
            WHERE d BETWEEN DATE_SUB(CURRENT_DATE(), 59) AND CURRENT_DATE()
            GROUP BY candidate, d
        ),
        cand_list AS (
            SELECT DISTINCT candidate FROM candidate_rows
        ),
        calendar AS (
            SELECT EXPLODE(SEQUENCE(DATE_SUB(CURRENT_DATE(), 59), CURRENT_DATE(), INTERVAL 1 DAY)) AS d
        ),
        daily_filled AS (
            SELECT
                c.candidate,
                cal.d,
                COALESCE(dc.cnt, 0) AS cnt
            FROM cand_list c
            CROSS JOIN calendar cal
            LEFT JOIN daily_counts dc
              ON dc.candidate = c.candidate AND dc.d = cal.d
        ),
        daily_stats AS (
            SELECT
                candidate,
                SUM(cnt) AS rows_60d,
                SUM(CASE WHEN cnt > 0 THEN 1 ELSE 0 END) AS days_with_rows_60d,
                SUM(CASE WHEN cnt = 0 THEN 1 ELSE 0 END) AS days_with_zero_rows_60d,
                PERCENTILE_APPROX(CASE WHEN cnt > 0 THEN CAST(cnt AS DOUBLE) END, 0.5) AS rows_per_day_median_60d,
                AVG(CAST(cnt AS DOUBLE)) AS rows_per_day_avg_60d,
                MIN(CAST(cnt AS DOUBLE)) AS rows_per_day_min_60d,
                MAX(CAST(cnt AS DOUBLE)) AS rows_per_day_max_60d,
                STDDEV_SAMP(CAST(cnt AS DOUBLE)) AS rows_per_day_stddev_60d,
                MAX(cnt) AS busiest_day_rows_60d
            FROM daily_filled
            GROUP BY candidate
        )
        {profile_rows_sql}
        {f"UNION ALL {' UNION ALL '.join(pair_rows)}" if pair_rows else ""}
    """

    out = {
        "is_scd2": bool(has_end_at),
        "profiles": {"ALL": {}, "CURRENT": {} if has_end_at else {}},
        "pairs": {"ALL": {}, "CURRENT": {} if has_end_at else {}},
        "dropped_candidates": dropped,
    }
    for a in aliases:
        base_entry = {
            "dtype": a["dtype"],
            "null_pct": None,
            "parse_fail_pct": None,
            "distinct_dates": None,
            "min_date": None,
            "max_date": None,
            "days_since_max": None,
            "coverage_pct": None,
            "rows_per_day": None,
            "steadiness": None,
            "top_day_pct": None,
            "future_pct": None,
            "rows_per_day_avg_30d": None,
            "rows_per_day_min_30d": None,
            "rows_per_day_max_30d": None,
            "rows_per_day_stddev_30d": None,
            "days_with_zero_rows_30d": None,
        }
        out["profiles"].setdefault("ALL", {})[a["name"]] = dict(base_entry)
        if has_end_at:
            out["profiles"].setdefault("CURRENT", {})[a["name"]] = dict(base_entry)

    try:
        _set_statement_timeout_seconds(300)
        t0 = time.time()
        df = execute_query(sql)
        out["_profile_runtime_seconds"] = round(time.time() - t0, 3)
    except Exception as e:
        logger.warning("Date profiling query failed for %s: %s\nSQL:\n%s", fqn, str(e), sql, exc_info=True)
        if _allow_split_fallback:
            merged = {
                "is_scd2": bool(has_end_at),
                "profiles": {"ALL": {}, "CURRENT": {} if has_end_at else {}},
                "pairs": {"ALL": {}, "CURRENT": {} if has_end_at else {}},
                "dropped_candidates": dict(dropped),
            }
            any_success = False
            for cand in validated:
                try:
                    single = _profile_date_candidates(
                        fqn,
                        [{"name": cand["name"], "dtype": cand["dtype"], "parse_mode": cand.get("parse_mode")}],
                        has_end_at,
                        _allow_split_fallback=False,
                    )
                    sprof = ((single.get("profiles") or {}).get("ALL") or {}).get(cand["name"]) or {}
                    has_stats = any(
                        sprof.get(k) is not None
                        for k in (
                            "rows_per_day_avg_30d",
                            "rows_per_day_stddev_30d",
                            "days_with_zero_rows_30d",
                            "null_pct",
                            "distinct_dates",
                        )
                    )
                    if has_stats:
                        any_success = True
                    for scope_name, scope_map in (single.get("profiles") or {}).items():
                        merged["profiles"].setdefault(scope_name, {}).update(scope_map or {})
                    for scope_name, scope_map in (single.get("pairs") or {}).items():
                        merged["pairs"].setdefault(scope_name, {}).update(scope_map or {})
                    merged["dropped_candidates"].update(single.get("dropped_candidates") or {})
                except Exception as one_err:
                    merged["dropped_candidates"][cand["name"]] = (
                        f"could not be read as a date ({cand.get('dtype')})"
                    )
                    logger.warning("Date profiling dropped candidate %s for %s after split retry: %s", cand["name"], fqn, str(one_err))
            if any_success:
                merged["_profile_runtime_seconds"] = 0.0
                merged["profile_error_details"] = str(e)
                return merged
        raise RuntimeError(f"profiling query failed: {e}")

    if df is None or df.empty:
        return out

    for _, r in df.iterrows():
        row_type = str(r.get("row_type") or "")
        scope_name = str(r.get("scope_name") or "ALL")
        cand = str(r.get("candidate") or "")
        if not cand:
            continue
        if row_type == "PROFILE":
            try:
                min_date = r.get("min_date")
                if min_date is not None and pd.isna(min_date):
                    min_date = None
                max_date = r.get("max_date")
                if max_date is not None and pd.isna(max_date):
                    max_date = None
                out["profiles"].setdefault(scope_name, {})[cand] = {
                    "dtype": r.get("dtype"),
                    "null_pct": _safe_float(r.get("null_pct")),
                    "parse_fail_pct": _safe_float(r.get("parse_fail_pct")),
                    "distinct_dates": _safe_int(r.get("distinct_dates")),
                    "min_date": None if min_date is None else str(min_date),
                    "max_date": None if max_date is None else str(max_date),
                    "days_since_max": _safe_int(r.get("days_since_max")),
                    "coverage_pct": _safe_float(r.get("coverage_pct")),
                    "rows_per_day": _safe_float(r.get("rows_per_day")),
                    "steadiness": _safe_float(r.get("steadiness")),
                    "top_day_pct": _safe_float(r.get("top_day_pct")),
                    "future_pct": _safe_float(r.get("future_pct")),
                    "rows_per_day_avg_30d": _safe_float(r.get("rows_per_day_avg_30d")),
                    "rows_per_day_min_30d": _safe_float(r.get("rows_per_day_min_30d")),
                    "rows_per_day_max_30d": _safe_float(r.get("rows_per_day_max_30d")),
                    "rows_per_day_stddev_30d": _safe_float(r.get("rows_per_day_stddev_30d")),
                    "days_with_zero_rows_30d": _safe_int(r.get("days_with_zero_rows_30d")),
                    "rows_per_day_median_60d": _safe_float(r.get("rows_per_day_median_60d")),
                }
            except Exception:
                logger.warning("Could not read profile row for candidate %s in scope %s; marking as no data in last 30 days", cand, scope_name)
                out["profiles"].setdefault(scope_name, {}).setdefault(cand, {
                    "dtype": r.get("dtype"),
                    "null_pct": None,
                    "parse_fail_pct": None,
                    "distinct_dates": None,
                    "min_date": None,
                    "max_date": None,
                    "days_since_max": None,
                    "coverage_pct": None,
                    "rows_per_day": None,
                    "steadiness": None,
                    "top_day_pct": None,
                    "future_pct": None,
                    "rows_per_day_avg_30d": None,
                    "rows_per_day_min_30d": None,
                    "rows_per_day_max_30d": None,
                    "rows_per_day_stddev_30d": None,
                    "days_with_zero_rows_30d": None,
                    "rows_per_day_median_60d": None,
                })
        elif row_type == "PAIR":
            other = str(r.get("other_candidate") or "")
            if not other:
                continue
            out["pairs"].setdefault(scope_name, {}).setdefault(cand, {})[other] = (
                _safe_float(r.get("pct_rows_equal_to_other_candidate"))
            )

    # Attach top duplicate signal per candidate from ALL scope
    for cand, prof in out["profiles"].get("ALL", {}).items():
        pmap = out["pairs"].get("ALL", {}).get(cand, {})
        best_other, best_pct = None, None
        for other, pct in pmap.items():
            if pct is None:
                continue
            if best_pct is None or pct > best_pct:
                best_other, best_pct = other, pct
        prof["duplicate_of"] = best_other
        prof["pct_rows_equal_to_other_candidate"] = best_pct

    return out


def _rule_based_date_advice(profile: dict, candidates: list, fallback_col: str = None) -> dict:
    candidates = candidates or []
    c_names = [c.get("name") for c in candidates if c.get("name")]
    profiles_all = ((profile or {}).get("profiles") or {}).get("ALL") or {}
    pairs_all = ((profile or {}).get("pairs") or {}).get("ALL") or {}
    columns = {}
    start_name = next((name for name in c_names if str(name).strip().lower() == "__start_at"), None)
    best_rows_per_day = 0.0
    for cname in c_names:
        p = profiles_all.get(cname) or {}
        rows_per_day = _safe_float(p.get("rows_per_day"))
        if rows_per_day is None:
            rows_per_day = _safe_float(p.get("rows_per_day_median_60d"))
        if rows_per_day is None:
            rows_per_day = _safe_float(p.get("rows_per_day_avg_30d"))
        if rows_per_day is not None and rows_per_day > best_rows_per_day:
            best_rows_per_day = float(rows_per_day)

    scored = []
    for cand in candidates:
        cname = str(cand.get("name") or "").strip()
        if not cname:
            continue
        p = profiles_all.get(cname) or {}
        dtype = str(cand.get("dtype") or p.get("dtype") or "")

        coverage_pct = _safe_float(p.get("coverage_pct"))
        if coverage_pct is None:
            zero_days_compat = _safe_int(p.get("days_with_zero_rows_30d"))
            if zero_days_compat is not None:
                coverage_pct = max(0.0, min(100.0, 100.0 * (30.0 - float(zero_days_compat)) / 30.0))
        rows_per_day = _safe_float(p.get("rows_per_day"))
        if rows_per_day is None:
            rows_per_day = _safe_float(p.get("rows_per_day_median_60d"))
        if rows_per_day is None:
            rows_per_day = _safe_float(p.get("rows_per_day_avg_30d"))
        steadiness = _safe_float(p.get("steadiness"))
        if steadiness is None:
            avg_compat = _safe_float(p.get("rows_per_day_avg_30d"))
            std_compat = _safe_float(p.get("rows_per_day_stddev_30d"))
            if avg_compat is not None and std_compat is not None and avg_compat > 0:
                steadiness = max(0.0, 100.0 - 100.0 * (std_compat / avg_compat))
        null_pct = _safe_float(p.get("null_pct"))
        top_day_pct = _safe_float(p.get("top_day_pct"))
        future_pct = _safe_float(p.get("future_pct"))
        zero_days = _safe_int(p.get("days_with_zero_rows_30d"))
        days_since_max = _safe_int(p.get("days_since_max"))

        equal_start_pct = None
        if start_name and cname != start_name:
            equal_start_pct = _safe_float((pairs_all.get(cname) or {}).get(start_name))

        load_time_flag = _is_load_time_name(cname)
        if equal_start_pct is not None and equal_start_pct >= 95.0:
            load_time_flag = True

        verdict = "ACCEPTABLE"
        reasons = []
        if _is_scd2_end_marker_column(cname):
            verdict = "NOT_RECOMMENDED"
            reasons.append("SCD2 end marker")
        if null_pct is not None and null_pct > 50.0:
            verdict = "NOT_RECOMMENDED"
            reasons.append(f"{_fmt_pct(null_pct)} empty")
        if coverage_pct is not None and coverage_pct < 20.0:
            verdict = "NOT_RECOMMENDED"
            reasons.append(f"rows on only {_fmt_num(coverage_pct)}% of days")
        if load_time_flag:
            reasons.append("load-time signal")

        coverage_score = 0.0 if coverage_pct is None else max(0.0, min(100.0, coverage_pct))
        steadiness_score = 0.0 if steadiness is None else max(0.0, min(100.0, steadiness))
        null_score = 0.0 if null_pct is None else max(0.0, min(100.0, 100.0 - null_pct))
        rows_score = 0.0
        if rows_per_day is not None and best_rows_per_day > 0:
            rows_score = min(100.0, 100.0 * rows_per_day / best_rows_per_day)
        score = (
            0.40 * coverage_score
            + 0.25 * steadiness_score
            + 0.20 * null_score
            + 0.15 * rows_score
        )
        if load_time_flag:
            score -= 25.0
        if equal_start_pct is not None and equal_start_pct >= 95.0 and cname != start_name:
            score -= 10.0
            reasons.append("duplicates __START_AT")
        if top_day_pct is not None and top_day_pct > 30.0:
            score -= 20.0
            reasons.append(f"single day dominates ({_fmt_pct(top_day_pct)})")
        if future_pct is not None and future_pct > 5.0:
            score -= 30.0
            reasons.append(f"future dates {_fmt_pct(future_pct)}")

        if not reasons:
            reasons.append("balanced daily split")

        columns[cname] = {
            "verdict": verdict,
            "why": "; ".join(reasons),
            "coverage_pct": coverage_pct,
            "rows_per_day": rows_per_day,
            "steadiness": steadiness,
            "null_pct": null_pct,
            "top_day_pct": top_day_pct,
            "future_pct": future_pct,
            "days_with_zero_rows_30d": zero_days,
            "days_since_max": days_since_max,
            "load_time_flag": bool(load_time_flag),
        }

        scored.append(
            {
                "name": cname,
                "score": score,
                "dtype": dtype,
                "is_business_date_name": _is_true_business_date_name(cname),
                "is_date_dtype": _is_date_dtype(dtype),
            }
        )

    rec_col = _NO_DATE_COL_VALUE
    if not profiles_all:
        rec_col = fallback_col if fallback_col in c_names else (c_names[0] if c_names else _NO_DATE_COL_VALUE)
    else:
        acceptable = [s for s in scored if str((columns.get(s["name"]) or {}).get("verdict") or "").upper() != "NOT_RECOMMENDED"]
        pick_pool = acceptable if acceptable else scored
        if pick_pool:
            tie_priority = {
                "business_date": 0,
                "date": 1,
                "event_date": 2,
            }
            fallback_names = [
                "business_date",
                "date",
                "event_date",
                "inserted_dt",
                "updated_dt",
                "created",
                "updated",
                "created_at",
                "updated_at",
                "transaction_date",
                "load_date",
                "created_date",
                "modified_date",
                "run_date",
                "partition_date",
                "record_date",
                "file_date",
                "__start_at",
            ]
            fallback_order = {name: idx for idx, name in enumerate(fallback_names)}
            pick_pool.sort(
                key=lambda x: (
                    -float(x.get("score") or 0.0),
                    0 if bool(x.get("is_date_dtype")) else 1,
                    tie_priority.get(str(x.get("name") or "").strip().lower(), 9),
                    fallback_order.get(str(x.get("name") or "").strip().lower(), 9999),
                    str(x.get("name") or "").lower(),
                )
            )
            rec_col = str(pick_pool[0].get("name") or _NO_DATE_COL_VALUE)
        elif fallback_col in c_names:
            rec_col = fallback_col
        else:
            rec_col = c_names[0] if c_names else _NO_DATE_COL_VALUE

    if rec_col != _NO_DATE_COL_VALUE and _is_scd2_end_marker_column(rec_col):
        non_marker = [c for c in c_names if not _is_scd2_end_marker_column(c)]
        rec_col = non_marker[0] if non_marker else _NO_DATE_COL_VALUE

    rec_meta = columns.get(rec_col) or {}
    if rec_col in columns:
        columns[rec_col]["verdict"] = "RECOMMENDED"
    if rec_col == _NO_DATE_COL_VALUE:
        reason = "No date-like columns were profiled."
    elif not profiles_all:
        reason = "Could not profile date candidates; using fallback ranking."
    else:
        reason = (
            f"{rec_col}: rows on {_fmt_num(rec_meta.get('coverage_pct'))}% of 60 days, "
            f"about {_fmt_num(rec_meta.get('rows_per_day'))} rows per day, "
            f"{_fmt_pct(rec_meta.get('null_pct'))} empty."
        )
        if rec_meta.get("load_time_flag"):
            reason += " This column records when rows were loaded, not the business day."

    return {
        "recommended_column": rec_col,
        "recommended_expression": (f"to_date({rec_col})" if rec_col and rec_col != _NO_DATE_COL_VALUE else ""),
        "confidence": "MEDIUM",
        "reason": reason,
        "columns": columns,
        "source": "rule-based",
    }


def _recommend_date_column_llm(
    fqn: str,
    all_columns: list,
    candidates: list,
    profile: dict,
    forced_column: str = None,
) -> dict:
    host = (os.environ.get("DATABRICKS_HOST") or "").rstrip("/")
    token = os.environ.get("DATABRICKS_TOKEN") or ""
    if not host or not token:
        raise RuntimeError("Missing DATABRICKS_HOST or DATABRICKS_TOKEN")

    url = f"{host}/serving-endpoints/{_LLM_ENDPOINT_NAME}/invocations"
    candidate_names = [c.get("name") for c in candidates if c.get("name")]
    compact_profile = _compact_for_prompt(profile)

    system_prompt = (
        "You are a data quality assistant. Return JSON only. "
        "Do not include markdown, prose, or extra keys. "
        "Use exactly this schema: "
        "{\"recommended_column\":\"<name or __NONE__>\","
        "\"recommended_expression\":\"<e.g. to_date(updated)>\","
        "\"confidence\":\"HIGH|MEDIUM|LOW\","
        "\"reason\":\"<2-3 sentences citing profile numbers>\","
        "\"columns\":{\"<candidate>\":{\"verdict\":\"RECOMMENDED|ACCEPTABLE|NOT_RECOMMENDED\",\"why\":\"<1-2 sentences citing numbers>\"}}}"
    )
    user_prompt = (
        "Select the best date column for DAILY GRAIN baselines/partitions. "
        "The selected date column defines DAILY GRAIN only and is NOT the unique key/candidate key. "
        "Prefer steady daily volume, low nulls, low parse failures, and recent max_date. "
        "Never recommend a column whose days_with_zero_rows_30d > 10 when another candidate has fewer empty days. "
        "Reject sparse columns and SCD2 bookkeeping columns where appropriate "
        "(never __END_AT; it is NULL on current rows). Prefer a true business-date column (e.g. date) when it has "
        "steady daily volume. If there is none and updated duplicates __START_AT, choose __START_AT, not updated.\n\n"
        f"Table: {fqn}\n"
        f"Candidates: {json.dumps(candidate_names)}\n"
        f"All columns (name,type): {json.dumps(all_columns)}\n"
        f"Profile JSON: {json.dumps(compact_profile, default=str)}"
    )
    if forced_column and forced_column in set(candidate_names):
        user_prompt += (
            f"\n\nExplain why `{forced_column}` is the date column; do not choose a different column. "
            f"Set recommended_column to `{forced_column}`."
        )

    payload = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 2000,
    }

    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=90,
    )
    resp.raise_for_status()

    content = _extract_llm_content(resp.json())
    advice = _extract_json_obj(content)
    rec = advice.get("recommended_column")
    if rec not in set(candidate_names) and rec != _NO_DATE_COL_VALUE:
        raise ValueError("LLM returned invalid recommended_column")
    return advice


def _profile_candidate_keys(
    fqn: str,
    all_columns: list,
    date_candidate_names: list,
    recommended_date_col: str,
    has_end_at: bool,
) -> dict:
    date_set = {str(c).lower() for c in (date_candidate_names or []) if c}
    col_map = {}
    for col in all_columns or []:
        name = str(col.get("name") or "").strip()
        dtype = str(col.get("dtype") or "").strip()
        if name:
            col_map[name] = dtype

    def _dtype_base(dtype: str) -> str:
        return (dtype or "").upper().split("<")[0].split("(")[0].strip()

    has_rescued = "_rescued_data" in col_map
    has_run_id_col = "_run_id" in col_map
    has_start_at = "__START_AT" in col_map

    single_cols = []
    for name, dtype in col_map.items():
        base = _dtype_base(dtype)
        if base in COMPLEX_TYPES:
            continue
        if name == "_rescued_data":
            continue
        if name.lower() in date_set:
            continue
        try:
            validate_identifier(name)
            single_cols.append(name)
        except Exception:
            continue

    row_count_info = {
        "rows_all": 0,
        "rows_current": 0,
        "candidates": [],
    }
    if not single_cols:
        return row_count_info

    id_like = [c for c in single_cols if re.search(ID_NAME_REGEX, _rule_name_segment(c))]
    if id_like:
        id_like.sort(key=lambda x: (0 if x.lower() == "id" else 1, len(x), x.lower()))
        best_id = id_like[0]
    else:
        best_id = None

    composite_defs = []
    if best_id and has_start_at and best_id != "__START_AT":
        composite_defs.append((f"{best_id} + __START_AT", [best_id, "__START_AT"]))
    if best_id:
        if has_run_id_col and best_id != "_run_id":
            composite_defs.append((f"{best_id} + _run_id", [best_id, "_run_id"]))
        elif has_rescued:
            composite_defs.append((f"{best_id} + _run_id", [best_id, "__run_id_extracted"]))
    if best_id and recommended_date_col and recommended_date_col in col_map and recommended_date_col != best_id:
        composite_defs.append((f"{best_id} + {recommended_date_col}", [best_id, recommended_date_col]))

    select_cols = []
    alias_by_name = {}
    for i, name in enumerate(single_cols):
        alias = f"s{i}"
        alias_by_name[name] = alias
        select_cols.append(f"{_bt(name)} AS {_bt(alias)}")

    if has_end_at:
        select_cols.append(f"{_bt('__END_AT')} AS {_bt('__ds_end_at')}")
    if has_rescued and not has_run_id_col:
        select_cols.append("get_json_object(`_rescued_data`, '$._run_id') AS `__run_id_extracted`")
    # Composite keys may reference columns excluded from single_cols (for
    # example __START_AT, which is treated as a date candidate). Ensure these
    # columns exist in base/select so key expressions are resolvable.
    for _label, _cols in composite_defs:
        for _c in _cols:
            if _c != "__run_id_extracted" and _c not in alias_by_name:
                alias_by_name[_c] = _c
                select_cols.append(f"{_bt(_c)} AS {_bt(_c)}")

    current_pred = f"{_bt('__ds_end_at')} IS NULL" if has_end_at else "TRUE"

    agg_exprs = []
    single_metric_aliases = {}
    for name in single_cols:
        a = _bt(alias_by_name[name])
        n = re.sub(r"[^a-zA-Z0-9_]", "_", alias_by_name[name])
        names = {
            "all_distinct": f"{n}_all_distinct",
            "all_null": f"{n}_all_null",
            "cur_distinct": f"{n}_cur_distinct",
            "cur_null": f"{n}_cur_null",
        }
        single_metric_aliases[name] = names
        agg_exprs.extend([
            f"COUNT(DISTINCT {a}) AS {names['all_distinct']}",
            f"SUM(CASE WHEN {a} IS NULL THEN 1 ELSE 0 END) AS {names['all_null']}",
            f"COUNT(DISTINCT CASE WHEN {current_pred} THEN {a} END) AS {names['cur_distinct']}",
            f"SUM(CASE WHEN {current_pred} AND {a} IS NULL THEN 1 ELSE 0 END) AS {names['cur_null']}",
        ])

    composite_metric_aliases = {}
    for i, (label, cols) in enumerate(composite_defs):
        parts = []
        null_checks = []
        for j, col_name in enumerate(cols):
            if col_name == "__run_id_extracted":
                expr = _bt("__run_id_extracted")
                out_name = "_run_id"
            else:
                expr = _bt(alias_by_name[col_name]) if col_name in alias_by_name else _bt(col_name)
                out_name = col_name
            parts.append(f"'k{j}', CAST({expr} AS STRING)")
            null_checks.append(f"{expr} IS NULL")

        key_expr = f"TO_JSON(NAMED_STRUCT({', '.join(parts)}))"
        null_expr = " OR ".join(null_checks) if null_checks else "FALSE"
        names = {
            "all_distinct": f"comp_{i}_all_distinct",
            "all_null": f"comp_{i}_all_null",
            "cur_distinct": f"comp_{i}_cur_distinct",
            "cur_null": f"comp_{i}_cur_null",
            "columns": ["_run_id" if c == "__run_id_extracted" else c for c in cols],
            "label": label,
        }
        composite_metric_aliases[label] = names
        agg_exprs.extend([
            f"COUNT(DISTINCT {key_expr}) AS {names['all_distinct']}",
            f"SUM(CASE WHEN {null_expr} THEN 1 ELSE 0 END) AS {names['all_null']}",
            f"COUNT(DISTINCT CASE WHEN {current_pred} THEN {key_expr} END) AS {names['cur_distinct']}",
            f"SUM(CASE WHEN {current_pred} AND ({null_expr}) THEN 1 ELSE 0 END) AS {names['cur_null']}",
        ])

    row_sql = []
    for name in single_cols:
        m = single_metric_aliases[name]
        row_sql.append(
            f"""
            SELECT
                'single' AS row_type,
                {json.dumps(name)} AS candidate,
                {json.dumps(json.dumps([name]))} AS columns_json,
                a.row_count AS rows_all,
                a.row_count_current AS rows_current,
                a.{m['all_distinct']} AS distinct_all,
                a.{m['all_null']} AS null_all,
                a.{m['cur_distinct']} AS distinct_current,
                a.{m['cur_null']} AS null_current
            FROM agg a
            """
        )

    for label, m in composite_metric_aliases.items():
        row_sql.append(
            f"""
            SELECT
                'composite' AS row_type,
                {json.dumps(label)} AS candidate,
                {json.dumps(json.dumps(m['columns']))} AS columns_json,
                a.row_count AS rows_all,
                a.row_count_current AS rows_current,
                a.{m['all_distinct']} AS distinct_all,
                a.{m['all_null']} AS null_all,
                a.{m['cur_distinct']} AS distinct_current,
                a.{m['cur_null']} AS null_current
            FROM agg a
            """
        )

    sql = f"""
        WITH base AS (
            SELECT
                {', '.join(select_cols)}
            FROM {fqn}
        ),
        agg AS (
            SELECT
                COUNT(*) AS row_count,
                SUM(CASE WHEN {current_pred} THEN 1 ELSE 0 END) AS row_count_current,
                {', '.join(agg_exprs)}
            FROM base
        )
        {' UNION ALL '.join(row_sql)}
    """

    _set_statement_timeout_seconds(60)
    df = execute_query(sql)
    if df is None or df.empty:
        return row_count_info

    rows_all = int(df.iloc[0].get("rows_all") or 0)
    rows_current = int(df.iloc[0].get("rows_current") or 0)
    row_count_info["rows_all"] = rows_all
    row_count_info["rows_current"] = rows_current

    candidates_out = []
    for _, r in df.iterrows():
        cols = []
        try:
            cols = json.loads(str(r.get("columns_json") or "[]"))
        except Exception:
            cols = []
        distinct_all = int(r.get("distinct_all") or 0)
        null_all = int(r.get("null_all") or 0)
        distinct_current = int(r.get("distinct_current") or 0)
        null_current = int(r.get("null_current") or 0)
        rows_all_local = int(r.get("rows_all") or 0)
        rows_current_local = int(r.get("rows_current") or 0)
        candidates_out.append({
            "name": str(r.get("candidate") or ""),
            "type": str(r.get("row_type") or "single"),
            "columns": cols,
            "all": {
                "rows": rows_all_local,
                "distinct": distinct_all,
                "nulls": null_all,
                "is_unique": rows_all_local > 0 and distinct_all == rows_all_local and null_all == 0,
            },
            "current": {
                "rows": rows_current_local,
                "distinct": distinct_current,
                "nulls": null_current,
                "is_unique": rows_current_local > 0 and distinct_current == rows_current_local and null_current == 0,
            },
        })

    row_count_info["candidates"] = candidates_out
    return row_count_info


def _rule_based_key_advice(profile: dict) -> dict:
    candidates = list((profile or {}).get("candidates") or [])
    cols_why = {}

    for c in candidates:
        name = c.get("name") or ""
        all_stats = c.get("all") or {}
        cur_stats = c.get("current") or {}
        bits = [
            f"current {cur_stats.get('distinct', 0)}/{cur_stats.get('rows', 0)} distinct",
            f"all {all_stats.get('distinct', 0)}/{all_stats.get('rows', 0)} distinct",
        ]
        if cur_stats.get("nulls", 0) > 0 or all_stats.get("nulls", 0) > 0:
            bits.append(f"nulls current/all {cur_stats.get('nulls', 0)}/{all_stats.get('nulls', 0)}")
        cols_why[name] = {"why": "; ".join(bits)}

    unique_current_single = [
        c for c in candidates
        if c.get("type") == "single" and (c.get("current") or {}).get("is_unique")
    ]
    unique_all_any = [c for c in candidates if (c.get("all") or {}).get("is_unique")]

    def _score(c):
        all_stats = c.get("all") or {}
        cur_stats = c.get("current") or {}
        return (
            0 if c.get("type") == "single" else 1,
            (all_stats.get("rows", 0) - all_stats.get("distinct", 0)),
            (cur_stats.get("rows", 0) - cur_stats.get("distinct", 0)),
            len(c.get("columns") or []),
        )

    unique_current_single.sort(key=_score)
    unique_all_any.sort(key=_score)

    recommended_key = []
    scope = "ALL"
    all_history_key = []
    reason = "No reliable key could be inferred."

    if unique_current_single:
        cur = unique_current_single[0]
        recommended_key = list(cur.get("columns") or [])
        scope = "CURRENT"
        cur_rows = (cur.get("current") or {}).get("rows", 0)
        reason = f"{' + '.join(recommended_key)} is unique on current rows ({cur_rows}/{cur_rows})."

        all_diff = [
            c for c in unique_all_any
            if list(c.get("columns") or []) != recommended_key
        ]
        if all_diff:
            hist = all_diff[0]
            all_history_key = list(hist.get("columns") or [])
            reason += f" Across full history use {' + '.join(all_history_key)}."
    elif unique_all_any:
        best = unique_all_any[0]
        recommended_key = list(best.get("columns") or [])
        scope = "ALL"
        all_rows = (best.get("all") or {}).get("rows", 0)
        reason = f"{' + '.join(recommended_key)} is unique across full history ({all_rows}/{all_rows})."
    else:
        ranked = sorted(candidates, key=_score)
        if ranked:
            best = ranked[0]
            recommended_key = list(best.get("columns") or [])
            scope = "CURRENT"
            cur = best.get("current") or {}
            reason = (
                f"No perfectly unique key found; best candidate is {' + '.join(recommended_key)} "
                f"({cur.get('distinct', 0)}/{cur.get('rows', 0)} distinct on current rows)."
            )

    return {
        "recommended_key": recommended_key,
        "scope": scope,
        "reason": reason,
        "columns": cols_why,
        "all_history_key": all_history_key,
        "confidence": "MEDIUM",
        "source": "rule-based",
    }


def _recommend_key_llm(fqn: str, key_profile: dict, date_recommendation: dict) -> dict:
    host = (os.environ.get("DATABRICKS_HOST") or "").rstrip("/")
    token = os.environ.get("DATABRICKS_TOKEN") or ""
    if not host or not token:
        raise RuntimeError("Missing DATABRICKS_HOST or DATABRICKS_TOKEN")

    url = f"{host}/serving-endpoints/{_LLM_ENDPOINT_NAME}/invocations"
    payload = {
        "messages": [
            {
                "role": "system",
                "content": (
                    "Return JSON only. "
                    "Schema: {\"recommended_key\":[\"col1\"],\"scope\":\"CURRENT|ALL\","
                    "\"reason\":\"...\",\"columns\":{\"candidate\":{\"why\":\"...\"}},"
                    "\"all_history_key\":[\"colA\",\"colB\"]}."
                ),
            },
            {
                "role": "user",
                "content": (
                    "Suggest a candidate key. This is separate from the date column used for DAILY GRAIN. "
                    f"Table: {fqn}\n"
                    f"Date recommendation: {json.dumps(_compact_for_prompt(date_recommendation), default=str)}\n"
                    f"Key profile: {json.dumps(_compact_for_prompt(key_profile), default=str)}"
                ),
            },
        ],
        "temperature": 0.2,
        "max_tokens": 2000,
    }

    resp = requests.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=90,
    )
    resp.raise_for_status()

    content = _extract_llm_content(resp.json())
    advice = _extract_json_obj(content)
    rec = advice.get("recommended_key") or []
    if not isinstance(rec, list):
        raise ValueError("LLM key recommendation returned invalid recommended_key")
    return advice


def _resolve_key_advice(
    fqn: str,
    all_columns: list,
    date_candidate_names: list,
    recommended_date_col: str,
    has_end_at: bool,
    date_recommendation: dict,
) -> dict:
    cached = _get_cached_key_advice(fqn)
    if cached:
        return dict(cached)

    key_profile = _profile_candidate_keys(
        fqn=fqn,
        all_columns=all_columns,
        date_candidate_names=date_candidate_names,
        recommended_date_col=recommended_date_col,
        has_end_at=has_end_at,
    )
    rule_advice = _rule_based_key_advice(key_profile)
    rule_advice.update({"source": "rule-based", "fallback_used": False})

    try:
        llm = _recommend_key_llm(fqn, key_profile, date_recommendation)
        rec = [str(c) for c in (llm.get("recommended_key") or []) if str(c).strip()]
        valid_names = {str(c.get("name") or "") for c in (all_columns or [])}
        if any(c not in valid_names for c in rec):
            raise ValueError("LLM key recommendation returned unknown column(s)")

        advice = {
            "recommended_key": rec,
            "scope": str(llm.get("scope") or "ALL").upper(),
            "reason": str(llm.get("reason") or rule_advice.get("reason") or ""),
            "columns": llm.get("columns") or {},
            "all_history_key": llm.get("all_history_key") or [],
            "confidence": str(llm.get("confidence") or "MEDIUM"),
            "source": "ai",
            "fallback_used": False,
        }
    except Exception as llm_err:
        logger.exception("Key recommendation failed for %s", fqn)
        advice = dict(rule_advice)
        advice.update({
            "fallback_used": True,
            "fallback_reason": str(llm_err),
            "source": "rule-based",
        })

    if advice.get("scope") not in {"CURRENT", "ALL"}:
        advice["scope"] = "ALL"
    _set_cached_key_advice(fqn, advice)
    return advice


# ── Date column options ────────────────────────────────────────────────────

def load_date_columns(table, catalog, schema, table_meta=None, force=False):
    if not table or not catalog or not schema:
        return [], None, {}
    advice = date_advisor.request_advice(
        f"{catalog}.{schema}.{table}", table_meta, force, enrich=_background_key_advice
    )
    return date_advisor.dropdown_options(advice), advice.get("recommended_column"), advice


def _background_key_advice(fqn, meta, candidates, advice):
    key_advice = _resolve_key_advice(
        fqn=fqn,
        all_columns=[{"name": n, "dtype": t} for n, t in meta.columns.items()],
        date_candidate_names=[c["name"] for c in candidates],
        recommended_date_col=advice["recommended_column"],
        has_end_at=bool(meta.end_column),
        date_recommendation=advice,
    )
    date_names = {c["name"] for c in candidates}
    # On an SCD2 table the version-start column must stay in the key (versions of one row
    # differ by __START_AT), even when a different column is the recommended date column.
    version_cols = {"__start_at"} if meta.end_column else set()
    key_advice["recommended_key"] = list(dict.fromkeys(
        advice["recommended_column"] if (n in date_names and n.lower() not in version_cols) else n
        for n in key_advice.get("recommended_key", [])
    ))
    return key_advice


@callback(
    Output("ob-date-col-advice", "data"),
    Output("ob-date-col-poll", "disabled"),
    Input("ob-table", "value"),
    Input("ob-catalog", "value"),
    Input("ob-schema", "value"),
    Input("ob-date-col-check-again", "n_clicks"),
    Input("ob-date-col-poll", "n_intervals"),
    State("ob-table-meta", "data"),
    State("ob-date-col-advice", "data"),
)
def update_date_advice(table, catalog, schema, clicks, intervals, table_meta, advice):
    del clicks, intervals
    if not all((table, catalog, schema)):
        return {}, True
    fqn = f"{catalog}.{schema}.{table}"
    triggered_id = ctx.triggered_id
    is_recheck = triggered_id == "ob-date-col-check-again"
    if ctx.triggered_id == "ob-date-col-poll":
        if not advice or advice.get("fqn") != fqn or not advice.get("pending"):
            raise dash.exceptions.PreventUpdate
        result = date_advisor.poll_advice(advice["request_id"])
        if result.get("pending", False):
            raise dash.exceptions.PreventUpdate
    else:
        _, _, result = load_date_columns(
            table, catalog, schema, table_meta, is_recheck
        )
    meta = table_meta or {}
    if str(meta.get("mode") or "").strip().lower() == "modify":
        saved_fqn = str(meta.get("fqn") or "").strip()
        if saved_fqn and saved_fqn == fqn:
            saved_col = meta.get("date_column") or date_advisor.NO_DATE
            result["modify"] = True
            result["saved_column"] = saved_col
    result["recheck"] = bool(is_recheck)
    if result.get("pending", False):
        return result, False
    result["options"] = date_advisor.dropdown_options(result)
    return result, True


dash.clientside_callback(
    dash.ClientsideFunction(namespace="dateAdvice", function_name="apply"),
    Output("ob-date-col", "options"),
    Output("ob-date-col", "value"),
    Output("ob-date-col-selection", "data"),
    Input("ob-date-col-advice", "data"),
    Input("ob-date-col", "value"),
    Input("ob-table", "value"),
    Input("ob-catalog", "value"),
    Input("ob-schema", "value"),
    State("ob-date-col-selection", "data"),
)


@callback(
    Output("ob-date-col-note", "children"),
    Output("ob-date-col-checking", "style"),
    Input("ob-date-col", "value"),
    Input("ob-date-col-advice", "data"),
    prevent_initial_call=False,
)
def render_date_col_note(selected_col, advice):
    advice = advice or {}
    if not advice:
        return html.Div(), {"display": "none", "minHeight": "22px", "alignItems": "center"}
    if advice.get("pending"):
        return html.Div(), {"display": "flex", "minHeight": "22px", "alignItems": "center"}

    def _summary(name: str) -> str:
        stats = (advice.get("columns") or {}).get(name) or {}
        if not stats or "days_with_rows" not in stats:
            return ""
        return (
            f"{name}: rows on {int(stats.get('days_with_rows') or 0)} of 60 days, "
            f"about {date_advisor._rows(float(stats.get('rows_per_day') or 0))} per day, "
            f"{float(stats.get('null_pct') or 0):.1f}% empty."
        )

    key_advice = advice.get("key_advice") or {}
    rec = str(advice.get("recommended_column") or date_advisor.NO_DATE)
    also = [str(n) for n in (advice.get("recommended_also") or []) if str(n).strip()]
    group = [rec] + also
    modify_mode = bool(advice.get("modify"))
    saved = str(advice.get("saved_column") or selected_col or rec)
    selected = str(selected_col or (saved if modify_mode else rec))
    source = str(advice.get("source") or "rules")
    confidence = str(advice.get("confidence") or "MEDIUM").upper()
    confidence_line = str(advice.get("confidence_line") or "").strip()
    reason = str(advice.get("reason") or "")
    pill = {
        "HIGH": {"color": "success", "label": "HIGH"},
        "MEDIUM": {"color": "warning", "label": "MEDIUM"},
        "LOW": {"color": "danger", "label": "LOW"},
    }.get(confidence, {"color": "secondary", "label": confidence or "MEDIUM"})
    blocks = []
    if selected == date_advisor.NO_DATE:
        blocks.append(dbc.Alert("No date column selected: every run checks the whole table, so there is no day-by-day baseline.", color="secondary", className="py-2 mb-2"))
    elif modify_mode and rec != saved and saved not in also:
        body = [confidence_line or _summary(rec)]
        if reason:
            body.append(f"Why: {reason}")
        blocks.append(
            dbc.Alert(
                [
                    html.Div([
                        html.Strong(f"Recommended: {rec} (currently saved: {saved})"),
                        dbc.Badge(pill["label"], color=pill["color"], className="ms-2"),
                    ], className="d-flex align-items-center gap-2"),
                    html.Div(" ".join([p for p in body if p])),
                ],
                color="warning",
                className="py-2 mb-2",
            )
        )
    elif selected == rec or selected in also:
        # Describe only the selected column, even when other columns tie with it.
        is_top = selected == rec
        line = f"AI-recommended: {selected}" if (is_top and source == "AI") else f"Recommended: {selected}"
        if is_top:
            body = [confidence_line or _summary(selected)]
            if reason:
                body.append(f"Why: {reason}")
        else:
            kind_note = date_advisor.kind_note_for(advice, selected)
            body = [_summary(selected)] + ([f"Why: {kind_note}"] if kind_note else [])
        header = [html.Strong(line)]
        if is_top:
            header.append(dbc.Badge(pill["label"], color=pill["color"], className="ms-2"))
        blocks.append(
            dbc.Alert(
                [
                    html.Div(header, className="d-flex align-items-center gap-2"),
                    html.Div(" ".join([p for p in body if p])),
                ],
                color="success",
                className="py-2 mb-2",
            )
        )
    else:
        detail = date_advisor.selected_column_detail(advice, selected)
        status = detail["status"]
        verdict_line = (
            "Not recommended because: " + "; ".join(detail["problems"]) + "."
            if detail["problems"]
            else "Acceptable: no hard problems found, so it can be used."
        )
        lines = [detail["facts"], verdict_line, detail["comparison"], detail["note"]]
        blocks.append(
            dbc.Alert(
                [html.Strong(f"{status}: {selected}")] + [html.Div(line) for line in lines if line],
                color="warning" if status == "Acceptable" else "danger",
                className="py-2 mb-2",
            )
        )
    if key_advice:
        names = key_advice.get("recommended_key") or []
        scope = "current rows" if key_advice.get("scope") == "CURRENT" else "all rows"
        text = f"{' + '.join(names)} ({scope})" if names else key_advice.get("message", "unavailable")
        blocks.append(html.Small(f"Recommended key (read-only): {text}", style=MUTED_STYLE))
    return html.Div(blocks), {"display": "none", "minHeight": "22px", "alignItems": "center"}


# ── Baseline warning (reads from visible pickers) ─────────────────────────

# ══════════════════════════════════════════════════════════════════════════
# BRIDGE CALLBACKS — sync visible → hidden persistent components
# ══════════════════════════════════════════════════════════════════════════

@callback(
    Output("ob-next-1", "n_clicks"),
    Input("ob-next-1-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_next1(n):
    return n or 0

@callback(
    Output("ob-next-2", "n_clicks"),
    Input("ob-next-2-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_next2(n):
    return n or 0

@callback(
    Output("ob-next-3", "n_clicks"),
    Input("ob-next-3-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_next3(n):
    return n or 0

@callback(
    Output("ob-next-4", "n_clicks"),
    Input("ob-next-4-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_next4(n):
    return n or 0

@callback(
    Output("ob-next-5", "n_clicks"),
    Input("ob-next-5-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_next5(n):
    return n or 0

@callback(
    Output("ob-back-2", "n_clicks"),
    Input("ob-back-2-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_back2(n):
    return n or 0

@callback(
    Output("ob-back-3", "n_clicks"),
    Input("ob-back-3-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_back3(n):
    return n or 0

@callback(
    Output("ob-back-4", "n_clicks"),
    Input("ob-back-4-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_back4(n):
    return n or 0

@callback(
    Output("ob-back-5", "n_clicks"),
    Input("ob-back-5-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_back5(n):
    return n or 0

@callback(
    Output("ob-back-6", "n_clicks"),
    Input("ob-back-6-visible", "n_clicks"),
    prevent_initial_call=True,
)
def sync_back6(n):
    return n or 0

@callback(
    Output("ob-baseline-mode", "value"),
    Input("ob-baseline-mode-visible", "value"),
    State("ob-table-meta", "data"),
)
def sync_baseline_mode(mode, table_meta):
    return _normalize_baseline_mode(mode, _is_no_date_table(table_meta))


@callback(
    Output("ob-baseline-range", "start_date"),
    Output("ob-baseline-range", "end_date"),
    Input("ob-baseline-range-visible", "start_date"),
    Input("ob-baseline-range-visible", "end_date"),
)
def sync_baseline_range(start_date, end_date):
    return start_date, end_date


@callback(
    Output("ob-baseline-automatic-card", "style"),
    Output("ob-baseline-custom-card", "style"),
    Output("ob-baseline-custom-days", "children"),
    Output("ob-baseline-custom-errors", "children"),
    Input("ob-baseline-mode-visible", "value"),
    Input("ob-baseline-range-visible", "start_date"),
    Input("ob-baseline-range-visible", "end_date"),
    State("ob-table-meta", "data"),
)
def update_step4_baseline_preview(mode, start_date, end_date, table_meta):
    no_date_table = _is_no_date_table(table_meta)
    mode_norm = _normalize_baseline_mode(mode, no_date_table)

    automatic_style = {
        "display": "block" if mode_norm == "AUTOMATIC" else "none",
        "fontSize": "13px",
    }
    custom_style = {
        "display": "none" if mode_norm == "AUTOMATIC" else "block",
        "marginTop": "14px",
    }
    if mode_norm == "AUTOMATIC":
        return automatic_style, custom_style, dash.no_update, []

    try:
        errors, days = validate_custom_baseline_window(start_date, end_date, run_date=date.today())
    except Exception:
        errors, days = (["Start date must be on or before the end date."], None)
    days_label = f"{days} days selected" if days is not None else "0 days selected"
    errors_ui = [
        html.Small(
            err,
            style={"color": "#dc3545", "display": "block", "marginTop": "6px"},
        )
        for err in errors
    ]
    return automatic_style, custom_style, days_label, errors_ui

# ══════════════════════════════════════════════════════════════════════════
# STEP NAVIGATION CALLBACKS
# ══════════════════════════════════════════════════════════════════════════

# ── Next 1 → 2 ────────────────────────────────────────────────────────────

@callback(
    Output("ob-step",       "data",     allow_duplicate=True),
    Output("ob-table-meta", "data",     allow_duplicate=True),
    Output("ob-col-config", "data",     allow_duplicate=True),
    Output("ob-alert",      "children", allow_duplicate=True),
    Output("ob-registered-modal", "is_open", allow_duplicate=True),
    Output("ob-registered-modal-body", "children", allow_duplicate=True),
    Output("ob-registered-modal-go", "href", allow_duplicate=True),
    Input("ob-next-1",          "n_clicks"),
    State("ob-catalog",         "value"),
    State("ob-schema",          "value"),
    State("ob-table",           "value"),
    State("ob-layer",           "value"),
    State("ob-ingestion-type",  "value"),
    State("ob-frequency",       "value"),
    State("ob-date-col",        "value"),
    State("ob-date-col-advice", "data"),
    State("ob-owner",           "value"),
    State("ob-validation-lag-days", "value"),
    State("ob-table-meta",      "data"),
    State("ob-col-config",      "data"),
    State("ob-table-checks",    "data"),
    State("ob-baseline",        "data"),
    prevent_initial_call=True,
)
def next_step1(
    n_clicks,
    catalog, schema, table, layer, ing_type, freq, date_col, date_advice, owner, validation_lag_days,
    table_meta,
    col_config, table_checks, baseline,
):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate

    if not all([catalog, schema, table, layer, ing_type, freq]):
        return (
            dash.no_update, dash.no_update,
            dash.no_update,
            error_alert("Please fill in all required fields."),
            False, dash.no_update, dash.no_update,
        )

    # Normalize "no date column" sentinel
    if not date_col or date_col == _NO_DATE_COL_VALUE:
        date_col = _NO_DATE_COL_VALUE

    try:
        lag_days = max(0, int(validation_lag_days or 1))
    except Exception:
        lag_days = 1

    new_meta = {
        "catalog"            : catalog,
        "schema"             : schema,
        "table_name"         : table,
        "layer"              : layer,
        "ingestion_type"     : ing_type,
        "ingestion_frequency": freq,
        "date_column"        : date_col,
        "owner_email"        : owner or "",
        "validation_lag_days": lag_days,
        "fqn"                : f"{catalog}.{schema}.{table}",
    }
    new_meta.update(_schedule_meta(table_meta))
    key_advice = (date_advice or {}).get("key_advice") or {}
    rec_key = [str(c) for c in (key_advice.get("recommended_key") or []) if str(c).strip()]
    key_scope = str(key_advice.get("scope") or "ALL").upper()
    if key_scope not in {"CURRENT", "ALL"}:
        key_scope = "ALL"
    is_modify_mode = str((table_meta or {}).get("mode") or "").lower() == "modify"
    saved_rec_key = [str(c) for c in ((table_meta or {}).get("recommended_key") or []) if str(c).strip()]
    saved_scope = str((table_meta or {}).get("recommended_key_scope") or "ALL").upper()
    if saved_scope not in {"CURRENT", "ALL"}:
        saved_scope = "ALL"
    key_user_changed = bool((table_meta or {}).get("_key_user_changed", False))
    if is_modify_mode and saved_rec_key and not key_user_changed:
        new_meta["recommended_key"] = saved_rec_key
        new_meta["recommended_key_scope"] = saved_scope
    else:
        new_meta["recommended_key"] = rec_key
        new_meta["recommended_key_scope"] = key_scope

    if is_modify_mode and str((table_meta or {}).get("fqn") or "").strip():
        new_meta["mode"] = "modify"
        new_meta["table_id"] = (table_meta or {}).get("table_id")
        for k in (
            "_original_date_column",
            "_original_baseline_mode",
            "_original_baseline_window_start",
            "_original_baseline_window_end",
        ):
            if k in (table_meta or {}):
                new_meta[k] = (table_meta or {}).get(k)

    try:
        # Check if already registered (by FQN, not bare table name)
        df_ex = execute_query(
            f"""
            SELECT
                t.table_name,
                t.fully_qualified_name,
                t.source_type,
                t.ingestion_pattern,
                t.ingestion_frequency,
                t.business_date_column,
                t.registered_by,
                t.registered_timestamp,
                COUNT(DISTINCT c.column_name)      AS col_count,
                COUNT(DISTINCT cv.column_name)     AS val_count,
                COUNT(DISTINCT tv.validation_name) AS tval_count,
                COUNT(DISTINCT b.metric_name)      AS bl_count
            FROM {PREFIX}uc1_table_registry_b t
            LEFT JOIN {PREFIX}uc1_column_registry_b c
                   ON c.fully_qualified_name = t.fully_qualified_name
            LEFT JOIN {PREFIX}uc1_column_validation_registry_b cv
                   ON cv.fully_qualified_name = t.fully_qualified_name
            LEFT JOIN {PREFIX}uc1_table_validation_registry_b tv
                   ON tv.fully_qualified_name = t.fully_qualified_name
            LEFT JOIN {PREFIX}uc1_baseline_metrics_b b
                   ON b.fully_qualified_name = t.fully_qualified_name
                 WHERE LOWER(TRIM(t.fully_qualified_name)) = LOWER(TRIM(:fully_qualified_name))
                AND COALESCE(t.is_active, true) = true
            GROUP BY 1,2,3,4,5,6,7,8
                 ORDER BY t.registered_timestamp DESC
                 LIMIT 1
        """,
                 {"fully_qualified_name": new_meta["fqn"]},
        )

        if not df_ex.empty and not is_modify_mode:
            try:
                df_desc_existing = execute_query(f"DESCRIBE TABLE {catalog}.{schema}.{table}")
                top_level_schema_existing = {}
                for _, row in df_desc_existing.iterrows():
                    cname = str(row.iloc[0]).strip()
                    if not cname or cname.startswith("#"):
                        continue
                    dtype = _strip_type_suffix(str(row.iloc[1]).strip()) if len(df_desc_existing.columns) > 1 else "STRING"
                    top_level_schema_existing[cname] = dtype
                new_meta["top_level_schema"] = top_level_schema_existing
            except Exception:
                new_meta["top_level_schema"] = {}
            r  = df_ex.iloc[0]
            reg_by = str(r.get("registered_by", "unknown"))
            reg_dt = str(r.get("registered_timestamp", "unknown"))[:19]
            modal_body = html.Div([
                html.P(
                    f"{new_meta['fqn']} is already registered in DataSentinel "
                    f"(registered by {reg_by} on {reg_dt}). "
                    "You can't register it again. To change its configuration or unregister it, go to Onboarding History.",
                    className="mb-0",
                )
            ])
            history_href = f"/onboarding-history?fqn={quote(new_meta['fqn'], safe='')}"
            return 1, new_meta, col_config, html.Div(), True, modal_body, history_href

        if is_modify_mode:
            new_meta["top_level_schema"] = dict((table_meta or {}).get("top_level_schema") or {})
            return 2, new_meta, (col_config or {}), html.Div(), False, dash.no_update, dash.no_update

        # DESCRIBE TABLE to get columns
        df_desc = execute_query(
            f"DESCRIBE TABLE {catalog}.{schema}.{table}"
        )
        new_col_config = {}
        top_level_schema = {}
        for _, row in df_desc.iterrows():
            cname = str(row.iloc[0]).strip()
            dtype = _strip_type_suffix(str(row.iloc[1]).strip()) \
                    if len(df_desc.columns) > 1 else "STRING"
            if not cname or cname.startswith("#") or cname == "":
                continue
            top_level_schema[cname] = dtype
            is_cplx = is_complex_dtype(dtype)
            default_warn, default_crit = _column_default_thresholds(
                dtype=dtype,
                column_name=cname,
                selected_date_col=date_col,
            )
            new_col_config[cname] = {
                "dtype"          : dtype,
                "nullable"       : True,
                "enabled"        : False if is_cplx else True,
                "is_complex"     : is_cplx,
                "checks"         : get_default_checks_for_dtype(dtype, cname, selected_date_col=date_col),
                "check_parameters": {},
                "warn_threshold" : default_warn,
                "crit_threshold" : default_crit,
                "sql_path"       : cname,
                "parent_column"  : None,
                "nest_depth"     : 0,
                "is_nested"      : False,
                "profile_note"   : "",
                "profile_domain_values": [],
                "profile_range_params": {},
                "checks_source": "default",
                "unsupported_checks": [],
                "profile_excluded_checks": [],
                "step1_date_column": date_col,
            }

            # For complex parents, expose nested selectable child fields
            # in Step 2 as independent rows with their own thresholds.
            for nested in expand_nested_columns(cname, dtype):
                child_name = nested["name"]
                child_dtype = nested["dtype"]
                if child_name in new_col_config:
                    continue
                child_warn, child_crit = _column_default_thresholds(
                    dtype=child_dtype,
                    column_name=child_name,
                    selected_date_col=date_col,
                )
                new_col_config[child_name] = {
                    "dtype"          : child_dtype,
                    "nullable"       : True,
                    "enabled"        : False,
                    "is_complex"     : is_complex_dtype(child_dtype),
                    "checks"         : get_default_checks_for_dtype(child_dtype, child_name, selected_date_col=date_col),
                    "check_parameters": {},
                    "warn_threshold" : child_warn,
                    "crit_threshold" : child_crit,
                    "sql_path"       : nested.get("sql_path", child_name),
                    "parent_column"  : nested.get("parent_column"),
                    "nest_depth"     : int(nested.get("nest_depth", 1)),
                    "is_nested"      : bool(nested.get("is_nested", True)),
                    "profile_note"   : "",
                    "profile_domain_values": [],
                    "profile_range_params": {},
                    "checks_source": "default",
                    "unsupported_checks": [],
                    "profile_excluded_checks": [],
                    "step1_date_column": date_col,
                }

        profile_error = ""
        if date_col and date_col != _NO_DATE_COL_VALUE:
            try:
                profile_map, profile_error = _profile_step2_columns(
                    fqn=new_meta["fqn"],
                    date_col=date_col,
                    top_level_schema=top_level_schema,
                    col_config=new_col_config,
                )
                for cname, cfg in new_col_config.items():
                    if bool(cfg.get("is_complex")):
                        continue
                    _apply_profile_suggestion_to_column(
                        cname,
                        cfg,
                        profile_map.get(cname, {}) if profile_map else {},
                        selected_date_col=date_col,
                        table_meta=new_meta,
                        fqn=new_meta.get("fqn", ""),
                        top_level_schema=top_level_schema,
                    )
            except Exception as e:
                profile_error = str(e)
                logger.warning("Step 2 profile suggestion fallback for %s: %s", new_meta["fqn"], str(e))
        new_meta["column_profile_fallback"] = bool(profile_error)
        if profile_error:
            new_meta["column_profile_error"] = _truncate_text(profile_error, 200)
        else:
            new_meta.pop("column_profile_error", None)
        new_meta["top_level_schema"] = top_level_schema
        return 2, new_meta, new_col_config, html.Div(), False, dash.no_update, dash.no_update

    except Exception as e:
        logger.error(f"next_step1 failed: {e}")
        return (
            dash.no_update, dash.no_update,
            dash.no_update,
            error_alert(f"Error loading table: {e}"),
            False, dash.no_update, dash.no_update,
        )


# ── Next 2 → 3 ────────────────────────────────────────────────────────────

@callback(
    Output("ob-step",       "data",     allow_duplicate=True),
    Output("ob-col-config", "data",     allow_duplicate=True),
    Output("ob-alert",      "children", allow_duplicate=True),
    Input("ob-next-2",      "n_clicks"),
    State({"type": "ob-col-enabled", "index": ALL}, "value"),
    State({"type": "ob-col-enabled", "index": ALL}, "id"),
    State({"type": "ob-col-checks",  "index": ALL}, "value"),
    State({"type": "ob-col-warn",    "index": ALL}, "value"),
    State({"type": "ob-col-crit",    "index": ALL}, "value"),
    State("ob-col-config",           "data"),
    State("ob-table-meta",           "data"),
    prevent_initial_call=True,
)
def next_step2(
    n_clicks,
    col_en_vals, col_en_ids, col_ch_vals, col_warn_vals, col_crit_vals,
    col_config, table_meta,
):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate

    new_col = {
        cname: dict(cfg)
        for cname, cfg in (col_config or {}).items()
        if not (
            cfg.get("parent_column") and
            is_complex_dtype(cfg.get("dtype", "STRING"))
        )
    }
    fqn = str((table_meta or {}).get("fqn") or "").strip()
    if not fqn:
        catalog = str((table_meta or {}).get("catalog") or "").strip()
        schema = str((table_meta or {}).get("schema") or "").strip()
        table_name = str((table_meta or {}).get("table_name") or "").strip()
        fqn = ".".join([p for p in [catalog, schema, table_name] if p])
    top_level_schema = dict((table_meta or {}).get("top_level_schema") or {})
    date_col = str((table_meta or {}).get("date_column") or "")
    range_compute_failures = []
    domain_compute_failures = []
    pattern_compute_failures = []
    date_compute_failures = []
    ref_compute_failures = []
    distribution_compute_failures = []

    for i, id_dict in enumerate(col_en_ids):
        cname = id_dict["index"]
        if cname in new_col:
            dtype = new_col[cname].get("dtype", "STRING")
            excluded_checks = set(new_col[cname].get("profile_excluded_checks") or [])
            selected_date_col = new_col[cname].get("step1_date_column")
            allowed = set(
                get_available_checks_for_dtype(
                    dtype,
                    cname,
                    profile={
                        "approx_distinct": new_col[cname].get("profile_approx_distinct"),
                        "distinct_values": new_col[cname].get("profile_domain_values"),
                        "min_value": new_col[cname].get("profile_min_value"),
                        "max_value": new_col[cname].get("profile_max_value"),
                    },
                    selected_date_col=selected_date_col,
                )
            ) - excluded_checks
            selected = (col_ch_vals[i] if i < len(col_ch_vals) else []) or []
            previous_checks = list(new_col[cname].get("checks") or [])
            system_col = is_system_column(cname)
            new_col[cname]["enabled"] = False if system_col else (col_en_vals[i] if i < len(col_en_vals) else True)
            new_col[cname]["checks"] = [] if system_col else [c for c in selected if c in allowed]
            if set(new_col[cname]["checks"]) != set(previous_checks):
                new_col[cname]["checks_source"] = "user"
            else:
                new_col[cname]["checks_source"] = str(new_col[cname].get("checks_source") or "default")
            if (
                str(new_col[cname].get("profile_note_level") or "").lower() == "error"
                and "Could not compute NumericRange limits" in str(new_col[cname].get("profile_note") or "")
            ):
                new_col[cname]["profile_note"] = ""
                new_col[cname]["profile_note_level"] = ""
            params_map = {}
            if new_col[cname]["enabled"]:
                if "NUMERIC_RANGE" in new_col[cname]["checks"]:
                    saved_range = dict(((new_col[cname].get("check_parameters") or {}).get("NUMERIC_RANGE") or {}))
                    auto_range = dict(new_col[cname].get("profile_range_params") or {})
                    range_params = auto_range or saved_range
                    if range_params:
                        params_map["NUMERIC_RANGE"] = {
                            "min_value": _safe_float(range_params.get("min_value")),
                            "max_value": _safe_float(range_params.get("max_value")),
                        }
                    else:
                        computed_range, range_err = _compute_numeric_range_from_table(
                            fqn=fqn,
                            date_col=date_col,
                            top_level_schema=top_level_schema,
                            column_name=cname,
                            dtype=dtype,
                        )
                        if computed_range:
                            params_map["NUMERIC_RANGE"] = {
                                "min_value": _safe_float(computed_range.get("min_value")),
                                "max_value": _safe_float(computed_range.get("max_value")),
                            }
                            new_col[cname]["profile_range_params"] = dict(params_map["NUMERIC_RANGE"])
                        else:
                            new_col[cname]["profile_note"] = "Could not compute NumericRange limits"
                            new_col[cname]["profile_note_level"] = "error"
                            range_compute_failures.append((cname, range_err))
                if "CATEGORICAL_DOMAIN" in new_col[cname]["checks"]:
                    saved_domain = dict(((new_col[cname].get("check_parameters") or {}).get("CATEGORICAL_DOMAIN") or {}))
                    saved_values = _normalize_domain_values(saved_domain.get("valid_values") or [])
                    auto_values = _normalize_domain_values(new_col[cname].get("profile_domain_values") or [])
                    values = auto_values or saved_values
                    if values:
                        params_map["CATEGORICAL_DOMAIN"] = {"valid_values": values}
                    else:
                        domain_compute_failures.append(cname)
                if "FORMAT_PATTERN" in new_col[cname]["checks"]:
                    saved_pattern = dict(((new_col[cname].get("check_parameters") or {}).get("FORMAT_PATTERN") or {}))
                    auto_pattern = dict(new_col[cname].get("profile_format_params") or {})
                    pattern_params = auto_pattern or saved_pattern
                    if not pattern_params:
                        sample_values = _normalize_domain_values(new_col[cname].get("profile_sample_values") or [])
                        if not sample_values:
                            sample_values = _fetch_distinct_sample_values(
                                fqn=fqn,
                                date_col=date_col,
                                top_level_schema=top_level_schema,
                                column_name=cname,
                                limit=1000,
                            )
                        pattern_params = _infer_format_pattern_params(cname, sample_values)
                    if pattern_params:
                        params_map["FORMAT_PATTERN"] = {
                            "pattern_name": str(pattern_params.get("pattern_name") or "").strip(),
                            "regex": str(pattern_params.get("regex") or "").strip(),
                        }
                        new_col[cname]["profile_format_params"] = dict(params_map["FORMAT_PATTERN"])
                    else:
                        pattern_compute_failures.append(cname)
                if "DATE_VALIDITY" in new_col[cname]["checks"]:
                    saved_date = dict(((new_col[cname].get("check_parameters") or {}).get("DATE_VALIDITY") or {}))
                    auto_date = dict(new_col[cname].get("profile_date_params") or {})
                    date_params = auto_date or saved_date
                    if not date_params:
                        sample_values = _normalize_domain_values(new_col[cname].get("profile_sample_values") or [])
                        date_params = _infer_date_validity_params(dtype, sample_values)
                    if date_params:
                        params_map["DATE_VALIDITY"] = {"format": str(date_params.get("format") or "AUTO")}
                        new_col[cname]["profile_date_params"] = dict(params_map["DATE_VALIDITY"])
                    else:
                        date_compute_failures.append(cname)
                if "REFERENTIAL_INTEGRITY" in new_col[cname]["checks"]:
                    saved_ref = dict(((new_col[cname].get("check_parameters") or {}).get("REFERENTIAL_INTEGRITY") or {}))
                    auto_ref = dict(new_col[cname].get("profile_ref_params") or {})
                    ref_params = auto_ref or saved_ref or _infer_referential_integrity_params(cname, table_meta or {})
                    if ref_params:
                        params_map["REFERENTIAL_INTEGRITY"] = {
                            "ref_table": str(ref_params.get("ref_table") or "").strip(),
                            "ref_column": str(ref_params.get("ref_column") or "").strip(),
                        }
                        new_col[cname]["profile_ref_params"] = dict(params_map["REFERENTIAL_INTEGRITY"])
                    else:
                        ref_compute_failures.append(cname)
                if "DISTRIBUTION_DRIFT" in new_col[cname]["checks"]:
                    saved_dist = dict(((new_col[cname].get("check_parameters") or {}).get("DISTRIBUTION_DRIFT") or {}))
                    auto_dist = dict(new_col[cname].get("profile_distribution_params") or {})
                    dist_params = auto_dist or saved_dist
                    if not dist_params:
                        dist_params = _auto_distribution_params(
                            cname,
                            {
                                "min_value": new_col[cname].get("profile_min_value"),
                                "max_value": new_col[cname].get("profile_max_value"),
                                "approx_distinct": new_col[cname].get("profile_approx_distinct"),
                            },
                        )
                    bins = dist_params.get("bins") if isinstance(dist_params, dict) else None
                    if isinstance(bins, list) and len(bins) >= 3:
                        params_map["DISTRIBUTION_DRIFT"] = {"bins": [float(x) for x in bins]}
                        new_col[cname]["profile_distribution_params"] = dict(params_map["DISTRIBUTION_DRIFT"])
                    else:
                        distribution_compute_failures.append(cname)
            new_col[cname]["check_parameters"] = params_map
            fallback_warn = _safe_float(new_col[cname].get("warn_threshold"))
            fallback_crit = _safe_float(new_col[cname].get("crit_threshold"))
            if fallback_warn is None or fallback_crit is None:
                default_warn, default_crit = _column_default_thresholds(
                    dtype=dtype,
                    column_name=cname,
                    profile={
                        "approx_distinct": new_col[cname].get("profile_approx_distinct"),
                        "distinct_values": new_col[cname].get("profile_domain_values"),
                        "min_value": new_col[cname].get("profile_min_value"),
                        "max_value": new_col[cname].get("profile_max_value"),
                    },
                    selected_date_col=selected_date_col,
                )
                if fallback_warn is None:
                    fallback_warn = default_warn
                if fallback_crit is None:
                    fallback_crit = default_crit
            new_col[cname]["warn_threshold"] = (
                col_warn_vals[i] if i < len(col_warn_vals) else fallback_warn
            )
            new_col[cname]["crit_threshold"] = (
                col_crit_vals[i] if i < len(col_crit_vals) else fallback_crit
            )

    # Child fields inherit parent visibility/enablement:
    # disabling a complex parent disables its exploded child fields.
    for cname, cfg in new_col.items():
        parent = cfg.get("parent_column")
        if not parent:
            continue
        parent_enabled = bool(new_col.get(parent, {}).get("enabled", True))
        if not parent_enabled:
            cfg["enabled"] = False
            cfg["checks"] = []
            cfg["check_parameters"] = {}

    if range_compute_failures:
        cols = ", ".join(sorted({name for name, _err in range_compute_failures}))
        return 2, new_col, error_alert(f"Could not compute NumericRange limits for: {cols}")
    if domain_compute_failures:
        cols = ", ".join(sorted(set(domain_compute_failures)))
        return 2, new_col, error_alert(f"Could not compute Categorical Domain values for: {cols}")
    if pattern_compute_failures:
        cols = ", ".join(sorted(set(pattern_compute_failures)))
        return 2, new_col, error_alert(f"Could not infer Format Pattern for: {cols}")
    if date_compute_failures:
        cols = ", ".join(sorted(set(date_compute_failures)))
        return 2, new_col, error_alert(f"Could not infer Date Validity format for: {cols}")
    if ref_compute_failures:
        cols = ", ".join(sorted(set(ref_compute_failures)))
        return 2, new_col, error_alert(f"Could not infer Referential Integrity target for: {cols}")
    if distribution_compute_failures:
        cols = ", ".join(sorted(set(distribution_compute_failures)))
        return 2, new_col, error_alert(f"Could not infer Distribution Drift bins for: {cols}")

    return 3, new_col, html.Div()


@callback(
    Output({"type": "ob-col-row", "index": ALL,
            "parent": ALL, "depth": ALL}, "style"),
    Output({"type": "ob-nested-group", "index": ALL}, "style"),
    Output({"type": "ob-col-enabled", "index": ALL}, "disabled"),
    Output({"type": "ob-col-checks", "index": ALL}, "disabled"),
    Output({"type": "ob-col-warn",   "index": ALL}, "disabled"),
    Output({"type": "ob-col-crit",   "index": ALL}, "disabled"),
    Input({"type": "ob-col-enabled", "index": ALL}, "value"),
    State({"type": "ob-col-enabled", "index": ALL}, "id"),
    State({"type": "ob-col-row", "index": ALL,
           "parent": ALL, "depth": ALL}, "id"),
    State({"type": "ob-nested-group", "index": ALL}, "id"),
    prevent_initial_call=False,
)
def sync_step2_nested_visibility(col_enabled_vals, col_enabled_ids, row_ids, group_ids):
    if not row_ids:
        return [], [], [], [], [], []

    enabled_map = {}
    for i, id_dict in enumerate(col_enabled_ids or []):
        cname = id_dict.get("index")
        enabled_map[cname] = bool(
            col_enabled_vals[i] if i < len(col_enabled_vals or []) else True
        )

    row_styles = []
    switch_disabled = []
    checks_disabled = []
    warn_disabled = []
    crit_disabled = []

    for row_id in row_ids:
        cname = row_id.get("index")
        system_col = is_system_column(cname)
        parent = row_id.get("parent") or ""
        depth = int(row_id.get("depth", 0) or 0)
        is_child = bool(parent)

        parent_enabled = enabled_map.get(parent, True) if is_child else True
        this_enabled = enabled_map.get(cname, True)

        hidden = is_child and not parent_enabled
        controls_disabled = system_col or hidden or (not this_enabled)
        switch_disabled.append(system_col or hidden)

        row_styles.append({
            "padding"        : "10px 12px",
            "borderBottom"   : f"1px solid {BORDER_COLOR}",
            "backgroundColor": "#fafbfc" if depth > 0 else CARD_BG,
            "display"        : "none" if hidden else "block",
        })
        checks_disabled.append(controls_disabled)
        warn_disabled.append(controls_disabled)
        crit_disabled.append(controls_disabled)

    nested_group_styles = []
    for group_id in group_ids or []:
        parent = group_id.get("index")
        parent_enabled = enabled_map.get(parent, True)
        nested_group_styles.append({
            "margin"         : "0 8px 12px 8px",
            "border"         : f"1px solid {BORDER_COLOR}",
            "borderLeft"     : "4px solid #00c57a",
            "borderRadius"   : "8px",
            "overflow"       : "hidden",
            "display"        : "block" if parent_enabled else "none",
            "backgroundColor": "#1D1F24",
        })

    return (
        row_styles,
        nested_group_styles,
        switch_disabled,
        checks_disabled,
        warn_disabled,
        crit_disabled,
    )


@callback(
    Output({"type": "ob-col-enabled", "index": ALL}, "value", allow_duplicate=True),
    Input({"type": "ob-nested-all-on", "index": ALL}, "n_clicks"),
    Input({"type": "ob-nested-all-off", "index": ALL}, "n_clicks"),
    State({"type": "ob-col-enabled", "index": ALL}, "value"),
    State({"type": "ob-col-enabled", "index": ALL}, "id"),
    State({"type": "ob-col-row", "index": ALL, "parent": ALL, "depth": ALL}, "id"),
    prevent_initial_call=True,
)
def toggle_nested_group(all_on_clicks, all_off_clicks, values, ids, row_ids):
    if not ctx.triggered_id:
        raise dash.exceptions.PreventUpdate

    trig = ctx.triggered_id
    trig_type = trig.get("type")
    parent = trig.get("index")
    if not parent:
        raise dash.exceptions.PreventUpdate

    new_values = list(values or [])
    row_parent_map = {
        rid.get("index"): (rid.get("parent") or "")
        for rid in (row_ids or [])
    }

    set_to = True if trig_type == "ob-nested-all-on" else False
    for i, id_dict in enumerate(ids or []):
        cname = id_dict.get("index")
        if row_parent_map.get(cname) == parent:
            new_values[i] = set_to

    return new_values


# ── Next 3 → 4 ────────────────────────────────────────────────────────────

def _build_cross_rules_from_form(
    cross_enabled_vals,
    cross_name_vals,
    cross_mode_vals,
    cross_left_vals,
    cross_operator_vals,
    cross_right_vals,
    cross_expr_vals,
    cross_warn_vals,
    cross_crit_vals,
    col_config: dict,
    table_meta: dict,
    strict: bool = False,
):
    allowed_cols = _cross_rule_allowed_columns(col_config or {})
    col_lookup = {c["name"]: c for c in allowed_cols}
    fqn = (
        f"{(table_meta or {}).get('catalog', '')}."
        f"{(table_meta or {}).get('schema', '')}."
        f"{(table_meta or {}).get('table_name', '')}"
    ).strip(".")
    table_columns = set(str(k) for k in (table_meta or {}).get("top_level_schema", {}).keys())
    table_columns.update(str(k) for k in (col_config or {}).keys())

    rules = []
    seen_labels = set()
    total_cross = max(
        len(cross_expr_vals or []),
        len(cross_name_vals or []),
        len(cross_enabled_vals or []),
        len(cross_mode_vals or []),
    )
    for i in range(total_cross):
        label = str((cross_name_vals[i] if i < len(cross_name_vals or []) else "") or "").strip()
        mode = str((cross_mode_vals[i] if i < len(cross_mode_vals or []) else "builder") or "builder").strip().lower()
        left = str((cross_left_vals[i] if i < len(cross_left_vals or []) else "") or "").strip()
        op_label = str((cross_operator_vals[i] if i < len(cross_operator_vals or []) else "is less than or equal to") or "is less than or equal to").strip().lower()
        right = str((cross_right_vals[i] if i < len(cross_right_vals or []) else "") or "").strip()
        expression = str((cross_expr_vals[i] if i < len(cross_expr_vals or []) else "") or "").strip()
        enabled = bool(cross_enabled_vals[i] if i < len(cross_enabled_vals or []) else True)
        warn_raw = cross_warn_vals[i] if i < len(cross_warn_vals or []) else 0.1
        crit_raw = cross_crit_vals[i] if i < len(cross_crit_vals or []) else 1.0
        warn_val = _safe_float(warn_raw)
        crit_val = _safe_float(crit_raw)
        errors = []

        if mode not in {"builder", "advanced"}:
            mode = "builder"
        rule_sql = expression
        operator_sql = cross_operator_sql_from_label(op_label) or "<="
        if mode == "builder":
            built_sql, builder_error = _rule_from_builder(left, op_label, right, col_lookup)
            rule_sql = built_sql
            if builder_error and (strict or left or right):
                errors.append(builder_error)

        if strict or label or left or right or expression:
            if not label:
                errors.append("Give this rule a name.")
            label_key = label.strip().lower()
            if label_key and label_key in seen_labels:
                errors.append("Another rule already has this name.")
            if label_key:
                seen_labels.add(label_key)
            if not rule_sql:
                errors.append("Rule condition is required.")
            if warn_val is None:
                errors.append("Warning threshold is required.")
            if crit_val is None:
                errors.append("Critical threshold is required.")
            if warn_val is not None and crit_val is not None and warn_val >= crit_val:
                errors.append("Warning threshold must be less than Critical threshold.")
            if rule_sql:
                ok, err = validate_cross_rule(rule_sql, table_columns, fqn, explain_query_fn=execute_query if strict else None)
                if not ok:
                    errors.append(err)

        if not strict and not any([label, left, right, expression]):
            continue

        rule_label = label
        if not rule_label and rule_sql:
            rule_label = f"{left} {op_label} {right}" if left and right else f"Rule {i + 1}"

        rule_name = _cross_rule_slug(rule_label or rule_sql, i + 1)
        rules.append(
            {
                "rule_name": rule_name,
                "rule_label": rule_label,
                "rule": rule_sql,
                "left": left,
                "operator": operator_sql,
                "right": right,
                "columns": [c for c in [left, right] if c],
                "mode": "advanced" if mode == "advanced" else "builder",
                "source": "user",
                "warn": warn_val if warn_val is not None else 0.1,
                "crit": crit_val if crit_val is not None else 1.0,
                "enabled": enabled,
                "errors": errors,
            }
        )
    return rules


@callback(
    Output("ob-table-checks", "data", allow_duplicate=True),
    Input("ob-cross-rule-add", "n_clicks"),
    Input({"type": "ob-cross-rule-remove", "index": ALL}, "n_clicks"),
    Input({"type": "ob-cross-rule-toggle-advanced", "index": ALL}, "n_clicks"),
    State("ob-table-checks", "data"),
    State("ob-col-config", "data"),
    State("ob-table-meta", "data"),
    State({"type": "ob-cross-rule-enabled", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-name", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-mode", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-left", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-operator", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-right", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-expression", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-warn", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-crit", "index": ALL}, "value"),
    prevent_initial_call=True,
)
def manage_cross_rules(
    add_clicks,
    remove_clicks,
    toggle_clicks,
    table_checks,
    col_config,
    table_meta,
    cross_enabled_vals,
    cross_name_vals,
    cross_mode_vals,
    cross_left_vals,
    cross_operator_vals,
    cross_right_vals,
    cross_expr_vals,
    cross_warn_vals,
    cross_crit_vals,
):
    if not ctx.triggered_id:
        raise dash.exceptions.PreventUpdate

    new_tbl = dict(table_checks or {})
    rules = _build_cross_rules_from_form(
        cross_enabled_vals=cross_enabled_vals,
        cross_name_vals=cross_name_vals,
        cross_mode_vals=cross_mode_vals,
        cross_left_vals=cross_left_vals,
        cross_operator_vals=cross_operator_vals,
        cross_right_vals=cross_right_vals,
        cross_expr_vals=cross_expr_vals,
        cross_warn_vals=cross_warn_vals,
        cross_crit_vals=cross_crit_vals,
        col_config=col_config or {},
        table_meta=table_meta or {},
        strict=False,
    )

    trig = ctx.triggered_id
    if trig == "ob-cross-rule-add":
        rules.append(
            {
                "rule_name": _cross_rule_slug("new_rule", len(rules) + 1),
                "rule_label": "",
                "rule": "",
                "left": "",
                "operator": "<=",
                "right": "",
                "columns": [],
                "mode": "builder",
                "source": "user",
                "warn": 0.1,
                "crit": 1.0,
                "enabled": True,
                "errors": [],
            }
        )
    elif isinstance(trig, dict) and trig.get("type") == "ob-cross-rule-remove":
        idx = int(trig.get("index", -1))
        if 0 <= idx < len(rules):
            rules.pop(idx)
    elif isinstance(trig, dict) and trig.get("type") == "ob-cross-rule-toggle-advanced":
        idx = int(trig.get("index", -1))
        if 0 <= idx < len(rules):
            current = str(rules[idx].get("mode") or "builder").lower()
            rules[idx]["mode"] = "advanced" if current != "advanced" else "builder"

    new_tbl["__cross_column_rules__"] = rules
    return new_tbl


@callback(
    Output("ob-step",         "data",     allow_duplicate=True),
    Output("ob-table-checks", "data",     allow_duplicate=True),
    Output("ob-alert",        "children", allow_duplicate=True),
    Input("ob-next-3",        "n_clicks"),
    State({"type": "ob-tbl-check-enabled", "index": ALL}, "value"),
    State({"type": "ob-tbl-check-enabled", "index": ALL}, "id"),
    State({"type": "ob-tbl-check-warn",    "index": ALL}, "value"),
    State({"type": "ob-tbl-check-warn",    "index": ALL}, "id"),
    State({"type": "ob-tbl-check-crit",    "index": ALL}, "value"),
    State({"type": "ob-tbl-check-crit",    "index": ALL}, "id"),
    State({"type": "ob-cross-rule-enabled", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-name", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-mode", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-left", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-operator", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-right", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-expression", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-warn", "index": ALL}, "value"),
    State({"type": "ob-cross-rule-crit", "index": ALL}, "value"),
    State("ob-table-checks", "data"),
    State("ob-table-meta", "data"),
    State("ob-col-config", "data"),
    prevent_initial_call=True,
)
def next_step3(
    n_clicks,
    tbl_en_vals, tbl_en_ids, tbl_warn_vals, tbl_warn_ids, tbl_crit_vals, tbl_crit_ids,
    cross_enabled_vals, cross_name_vals, cross_mode_vals, cross_left_vals, cross_operator_vals, cross_right_vals, cross_expr_vals, cross_warn_vals, cross_crit_vals,
    table_checks_saved,
    table_meta,
    col_config,
):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate

    new_tbl = {}
    saved_tbl = table_checks_saved if isinstance(table_checks_saved, dict) else {}

    def _normalize_threshold(value):
        try:
            if pd.isna(value):
                return None
        except Exception:
            pass
        return value

    warn_by_check = {}
    for i, id_dict in enumerate(tbl_warn_ids or []):
        chk_id = str((id_dict or {}).get("index") or "").strip()
        if not chk_id:
            continue
        warn_by_check[chk_id] = _normalize_threshold(tbl_warn_vals[i] if i < len(tbl_warn_vals or []) else None)

    crit_by_check = {}
    for i, id_dict in enumerate(tbl_crit_ids or []):
        chk_id = str((id_dict or {}).get("index") or "").strip()
        if not chk_id:
            continue
        crit_by_check[chk_id] = _normalize_threshold(tbl_crit_vals[i] if i < len(tbl_crit_vals or []) else None)

    no_date_table = _is_no_date_table(table_meta or {})
    table_check_defs = _table_check_types_for_meta(table_meta or {})
    for i, id_dict in enumerate(tbl_en_ids):
        chk_id  = id_dict["index"]
        chk_def = next(
            (c for c in table_check_defs if c["id"] == chk_id), {}
        )
        has_threshold = chk_def.get("warn") is not None
        saved_cfg = saved_tbl.get(chk_id) if isinstance(saved_tbl.get(chk_id), dict) else {}
        enabled = tbl_en_vals[i] if i < len(tbl_en_vals) else False
        if no_date_table and chk_id == "PARTITION_FRESHNESS":
            enabled = False
        warn_value = warn_by_check.get(chk_id, _normalize_threshold(saved_cfg.get("warn", chk_def.get("warn")))) if has_threshold else _normalize_threshold(saved_cfg.get("warn", chk_def.get("warn")))
        crit_value = crit_by_check.get(chk_id, _normalize_threshold(saved_cfg.get("crit", chk_def.get("crit")))) if has_threshold else _normalize_threshold(saved_cfg.get("crit", chk_def.get("crit")))
        new_tbl[chk_id] = {
            "enabled": enabled,
            "warn": warn_value,
            "crit": crit_value,
        }

    cross_rules = _build_cross_rules_from_form(
        cross_enabled_vals=cross_enabled_vals,
        cross_name_vals=cross_name_vals,
        cross_mode_vals=cross_mode_vals,
        cross_left_vals=cross_left_vals,
        cross_operator_vals=cross_operator_vals,
        cross_right_vals=cross_right_vals,
        cross_expr_vals=cross_expr_vals,
        cross_warn_vals=cross_warn_vals,
        cross_crit_vals=cross_crit_vals,
        col_config=col_config or {},
        table_meta=table_meta or {},
        strict=True,
    )
    cross_errors = [err for rule in cross_rules for err in (rule.get("errors") or [])]
    new_tbl["__cross_column_rules__"] = cross_rules
    if cross_errors:
        return 3, new_tbl, error_alert("Fix cross-column rule errors before continuing.")

    return 4, new_tbl, html.Div()


# ── Next 4 → 5 ────────────────────────────────────────────────────────────

@callback(
    Output("ob-step",     "data",     allow_duplicate=True),
    Output("ob-baseline", "data",     allow_duplicate=True),
    Output("ob-alert",    "children", allow_duplicate=True),
    Input("ob-next-4",    "n_clicks"),
    State("ob-table-meta", "data"),
    State("ob-baseline-mode", "value"),
    State("ob-baseline-range", "start_date"),
    State("ob-baseline-range", "end_date"),
    prevent_initial_call=True,
)
def next_step4(
    n_clicks,
    table_meta,
    baseline_mode,
    custom_start_date,
    custom_end_date,
):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate

    meta = table_meta or {}
    no_date_table = _is_no_date_table(meta)
    mode = _normalize_baseline_mode(baseline_mode, no_date_table)
    today = date.today()

    fqn = None
    if meta:
        fqn = (
            f"{meta.get('catalog', '')}."
            f"{meta.get('schema', '')}."
            f"{meta.get('table_name', '')}"
        )

    new_bl = {
        "mode": mode,
        "baseline_window_type": _baseline_window_type_for_table(meta),
        "baseline_history_start": None,
    }

    if no_date_table:
        new_bl.update({
            "window_start": None,
            "window_end": None,
            "auto_takeover_date": str(auto_takeover_date(today)),
        })
        return 5, new_bl, html.Div()

    if mode == "CUSTOM":
        try:
            errors, _ = validate_custom_baseline_window(
                custom_start_date,
                custom_end_date,
                run_date=today,
            )
        except Exception:
            return 4, dash.no_update, error_alert("Start date must be on or before the end date.")

        if errors:
            return 4, dash.no_update, error_alert(" ".join(errors))

        new_bl.update({
            "window_start": str(custom_start_date)[:10],
            "window_end": str(custom_end_date)[:10],
            "auto_takeover_date": str(auto_takeover_date(today)),
        })
        return 5, new_bl, html.Div()

    win_start, win_end = window_for(anchor_for(today), fqn)
    new_bl.update({
        "window_start": str(win_start),
        "window_end": str(win_end),
        "auto_takeover_date": str(auto_takeover_date(today)),
    })
    return 5, new_bl, html.Div()


# ── Next 5 → 6 ────────────────────────────────────────────────────────────

@callback(
    Output("ob-step", "data", allow_duplicate=True),
    Output("ob-table-meta", "data", allow_duplicate=True),
    Output("ob-alert", "children", allow_duplicate=True),
    Input("ob-next-5", "n_clicks"),
    State("ob-table-meta", "data"),
    prevent_initial_call=True,
)
def next_step5(
    n_clicks,
    table_meta,
):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate

    try:
        lag_days = int((table_meta or {}).get("validation_lag_days") or 1)
    except Exception:
        lag_days = 1

    if lag_days < 0:
        return 5, dash.no_update, error_alert("Validation lag must be 0 or greater.")

    updated = dict(table_meta or {})
    updated["validation_lag_days"] = lag_days
    updated.update(_schedule_meta(updated))
    return 6, updated, html.Div()


# ── Back buttons ───────────────────────────────────────────────────────────

@callback(
    Output("ob-step",  "data",     allow_duplicate=True),
    Output("ob-alert", "children", allow_duplicate=True),
    Input("ob-back-2",        "n_clicks"),
    Input("ob-back-3",        "n_clicks"),
    Input("ob-back-4",        "n_clicks"),
    Input("ob-back-5",        "n_clicks"),
    Input("ob-back-6",        "n_clicks"),
    prevent_initial_call=True,
)
def handle_back(b2, b3, b4, b5, b6):
    triggered = ctx.triggered_id
    mapping   = {
        "ob-back-2"       : 1,
        "ob-back-3"       : 2,
        "ob-back-4"       : 3,
        "ob-back-5"       : 4,
        "ob-back-6"       : 5,
    }
    step = mapping.get(str(triggered), 1)
    return step, html.Div()


# ── Restart ────────────────────────────────────────────────────────────────

@callback(
    Output("ob-step",         "data",     allow_duplicate=True),
    Output("ob-table-meta",   "data",     allow_duplicate=True),
    Output("ob-col-config",   "data",     allow_duplicate=True),
    Output("ob-table-checks", "data",     allow_duplicate=True),
    Output("ob-baseline",     "data",     allow_duplicate=True),
    Output("ob-original-config", "data",  allow_duplicate=True),
    Output("ob-exec-modal",   "is_open",  allow_duplicate=True),
    Output("ob-exec-status",  "data",     allow_duplicate=True),
    Output("ob-alert",        "children", allow_duplicate=True),
    Input("ob-restart-btn",   "n_clicks"),
    prevent_initial_call=True,
)
def handle_restart(n_clicks):
    if not n_clicks:
        raise dash.exceptions.PreventUpdate
    return 1, {}, {}, {}, {}, {}, False, {}, html.Div()


# ── Step renderer ──────────────────────────────────────────────────────────

@callback(
    Output("ob-step-content", "children"),
    Output("ob-progress-bar", "children"),
    Input("ob-step",          "data"),
    Input("ob-table-meta",    "data"),
    Input("ob-col-config",    "data"),
    Input("ob-table-checks",  "data"),
    State("ob-baseline",      "data"),
    State("ob-original-config", "data"),
)
def render_step(
    step, table_meta, col_config, table_checks, baseline, original_config
):
    def _short_error(exc: Exception, limit: int = 180) -> str:
        message = str(exc).strip() or exc.__class__.__name__
        return message[:limit]

    def _with_step_error(step_number: int, exc: Exception):
        message = (
            f"Couldn't open this step: {_short_error(exc)}. "
            "Please refresh and try again."
        )
        return html.Div([
            error_alert(message),
            html.Div(id=f"ob-step-{step_number}-error-fallback"),
        ]), progress

    display_step = (
        1 if step == 1 else
        6 if step in (6, "executing") else
        int(step) if isinstance(step, int) else 1
    )
    progress = build_progress_bar(display_step)

    if step == 1:
        try:
            return build_step1(table_meta or {}), progress
        except Exception as exc:
            logger.exception("render_step failed while building step 1")
            return _with_step_error(1, exc)

    if step == 2:
        try:
            cols = [
                {
                    "name"    : cname,
                    "dtype"   : cfg.get("dtype", "STRING"),
                    "nullable": cfg.get("nullable", True),
                }
                for cname, cfg in (col_config or {}).items()
            ]
            return build_step2(cols, col_config, table_meta or {}), progress
        except Exception as exc:
            logger.exception("render_step failed while building step 2")
            return _with_step_error(2, exc)

    if step == 3:
        try:
            return build_step3(table_checks, table_meta or {}, col_config or {}), progress
        except Exception as exc:
            logger.exception("render_step failed while building step 3")
            return _with_step_error(3, exc)

    if step == 4:
        try:
            return build_step4(table_meta or {}, baseline), progress
        except Exception as exc:
            logger.exception("render_step failed while building step 4")
            return _with_step_error(4, exc)

    if step == 5:
        try:
            return build_step5_schedule(table_meta or {}), progress
        except Exception as exc:
            logger.exception("render_step failed while building step 5")
            return _with_step_error(5, exc)

    if step == 6:
        try:
            return build_step6(
                table_meta   or {},
                col_config   or {},
                table_checks or {},
                baseline     or {},
                original_config or {},
            ), progress
        except Exception as exc:
            logger.exception("render_step failed while building step 6")
            return _with_step_error(6, exc)

    if step == "executing":
        return html.Div(), progress

    return html.Div("Unknown step."), progress

@callback(
    Output("ob-alert", "children", allow_duplicate=True),
    Input("ob-exec-trigger", "data"),
    prevent_initial_call=True,
)
def debug_trigger(trigger):
    logger.info(f"DEBUG ob-exec-trigger fired: {trigger}")
    if trigger and trigger.get("triggered"):
        return warning_alert("Trigger received — exec-trigger works")
    return dash.no_update