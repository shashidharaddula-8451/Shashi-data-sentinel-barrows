import json
import logging
import math
import time
import uuid
from typing import Any, Dict, List, Optional

from config.settings import TARGET_CATALOG, TARGET_SCHEMA
from db.connection import execute_query, execute_write


PREFIX = f"{TARGET_CATALOG}.{TARGET_SCHEMA}."
logger = logging.getLogger(__name__)
_CHANGE_LOG_AVAILABILITY_CACHE_TTL_SECONDS = 300
_CHANGE_LOG_AVAILABILITY_CACHE = {"checked_at": 0.0, "available": False}


def change_log_available(*, conn=None) -> bool:
    now = time.time()
    checked_at = float(_CHANGE_LOG_AVAILABILITY_CACHE.get("checked_at") or 0.0)
    if now - checked_at < _CHANGE_LOG_AVAILABILITY_CACHE_TTL_SECONDS:
        return bool(_CHANGE_LOG_AVAILABILITY_CACHE.get("available", False))

    available = False
    try:
        df = execute_query(
            f"SHOW TABLES IN {TARGET_CATALOG}.{TARGET_SCHEMA} LIKE 'uc1_config_change_log_b'",
            conn=conn,
        )
        available = bool(df is not None and not df.empty)
    except Exception:
        available = False
    _CHANGE_LOG_AVAILABILITY_CACHE["checked_at"] = now
    _CHANGE_LOG_AVAILABILITY_CACHE["available"] = available
    return available


def _stable_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str)


def _norm_scalar(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _is_empty_like(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and value.strip() == "":
        return True
    if isinstance(value, (list, tuple, set, dict)) and len(value) == 0:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    try:
        if value != value:
            return True
    except Exception:
        pass
    return False


def _canonical_compare_value(value: Any) -> Any:
    if _is_empty_like(value):
        return None
    if isinstance(value, list):
        return [_canonical_compare_value(v) for v in value]
    if isinstance(value, tuple):
        return [_canonical_compare_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _canonical_compare_value(v) for k, v in value.items()}
    return value


def _normalize_schedule_days(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return sorted([str(day) for day in value])
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return sorted([str(day) for day in parsed])
        except Exception:
            pass
        return sorted([part.strip() for part in raw.split(",") if part.strip()])
    return [str(value)]


def _normalize_columns(col_config: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    normalized: Dict[str, Dict[str, Any]] = {}
    for col_name in sorted((col_config or {}).keys()):
        cfg = col_config.get(col_name) or {}
        checks = sorted([str(c) for c in (cfg.get("checks") or []) if str(c).strip()])
        enabled = bool(cfg.get("enabled", True))
        normalized[col_name] = {
            "dtype": _norm_scalar(cfg.get("dtype")),
            "nullable": bool(cfg.get("nullable", True)),
            "enabled": enabled,
            "is_complex": bool(cfg.get("is_complex", False)),
            "warn_threshold": _norm_scalar(cfg.get("warn_threshold")) if enabled else None,
            "crit_threshold": _norm_scalar(cfg.get("crit_threshold")) if enabled else None,
            "checks": checks if enabled else [],
            "sql_path": _norm_scalar(cfg.get("sql_path")),
            "parent_column": _norm_scalar(cfg.get("parent_column")),
            "nest_depth": _norm_scalar(cfg.get("nest_depth")),
            "is_nested": bool(cfg.get("is_nested", False)),
            "lifecycle": _norm_scalar(cfg.get("lifecycle")),
        }
    return normalized


def _normalize_table_checks(table_checks: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    normalized: Dict[str, Dict[str, Any]] = {}
    for check_name in sorted((table_checks or {}).keys()):
        cfg = table_checks.get(check_name)
        if not isinstance(cfg, dict):
            continue
        normalized[check_name] = {
            "enabled": bool(cfg.get("enabled", False)),
            "warn": _norm_scalar(cfg.get("warn")),
            "crit": _norm_scalar(cfg.get("crit")),
        }
    return normalized


def _normalize_cross_column_rules(table_checks: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    normalized: Dict[str, Dict[str, Any]] = {}
    rules = (table_checks or {}).get("__cross_column_rules__", [])
    if not isinstance(rules, list):
        return normalized
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rule_name = str(rule.get("rule_name") or "").strip()
        if not rule_name:
            continue
        normalized[rule_name] = {
            "rule": _norm_scalar(rule.get("rule")),
            "warn": _norm_scalar(rule.get("warn")),
            "crit": _norm_scalar(rule.get("crit")),
            "enabled": bool(rule.get("enabled", True)),
        }
    return normalized


def build_config_snapshot(
    table_meta: Dict[str, Any],
    col_config: Dict[str, Dict[str, Any]],
    table_checks: Dict[str, Dict[str, Any]],
    baseline: Dict[str, Any],
) -> Dict[str, Any]:
    table_checks_raw = table_checks if isinstance(table_checks, dict) else {}
    table_checks_dict_entries = {
        key: value
        for key, value in table_checks_raw.items()
        if isinstance(value, dict)
    }
    table_settings = {
        "table_id": _norm_scalar((table_meta or {}).get("table_id")),
        "catalog": _norm_scalar((table_meta or {}).get("catalog")),
        "schema": _norm_scalar((table_meta or {}).get("schema")),
        "table_name": _norm_scalar((table_meta or {}).get("table_name")),
        "fully_qualified_name": _norm_scalar((table_meta or {}).get("fqn")),
        "layer": _norm_scalar((table_meta or {}).get("layer")),
        "ingestion_type": _norm_scalar((table_meta or {}).get("ingestion_type")),
        "ingestion_frequency": _norm_scalar((table_meta or {}).get("ingestion_frequency")),
        "date_column": _norm_scalar((table_meta or {}).get("date_column")),
        "validation_lag_days": _norm_scalar((table_meta or {}).get("validation_lag_days")),
        "schedule_enabled": _norm_scalar((table_meta or {}).get("schedule_enabled")),
        "schedule_start_hour": _norm_scalar((table_meta or {}).get("schedule_start_hour")),
        "schedule_end_hour": _norm_scalar((table_meta or {}).get("schedule_end_hour")),
        "schedule_interval_mins": _norm_scalar((table_meta or {}).get("schedule_interval_mins")),
        "schedule_time": _norm_scalar((table_meta or {}).get("schedule_time")),
        "schedule_frequency": _norm_scalar((table_meta or {}).get("schedule_frequency")),
        "schedule_days": _normalize_schedule_days((table_meta or {}).get("schedule_days")),
        "schedule_timezone": _norm_scalar((table_meta or {}).get("schedule_timezone")),
        "schedule_notify_on": _norm_scalar((table_meta or {}).get("schedule_notify_on")),
        "recommended_key": sorted(
            [str(c) for c in ((table_meta or {}).get("recommended_key") or []) if str(c).strip()]
        ),
        "recommended_key_scope": _norm_scalar((table_meta or {}).get("recommended_key_scope")),
    }
    baseline_settings = {
        "mode": _norm_scalar((baseline or {}).get("mode")),
        "window_start": _norm_scalar((baseline or {}).get("window_start")),
        "window_end": _norm_scalar((baseline or {}).get("window_end")),
        "auto_takeover_date": _norm_scalar((baseline or {}).get("auto_takeover_date")),
        "baseline_window_type": _norm_scalar((baseline or {}).get("baseline_window_type")),
        "baseline_history_start": _norm_scalar((baseline or {}).get("baseline_history_start")),
    }
    return {
        "table_settings": table_settings,
        "columns": _normalize_columns(col_config or {}),
        "table_checks": _normalize_table_checks(table_checks_dict_entries),
        "cross_column_rules": _normalize_cross_column_rules(table_checks_raw),
        "baseline_settings": baseline_settings,
    }


def build_changes_summary_list(
    config_before: Optional[Dict[str, Any]],
    config_after: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    before = config_before if isinstance(config_before, dict) else {}
    after = config_after if isinstance(config_after, dict) else {}
    changes: List[Dict[str, Any]] = []

    def add_change(area: str, item: str, field: str, old: Any, new: Any) -> None:
        old_norm = _canonical_compare_value(old)
        new_norm = _canonical_compare_value(new)
        if _stable_json(old_norm) == _stable_json(new_norm):
            return
        changes.append({
            "area": area,
            "item": item,
            "field": field,
            "old": old_norm,
            "new": new_norm,
        })

    before_table = before.get("table_settings") if isinstance(before.get("table_settings"), dict) else {}
    after_table = after.get("table_settings") if isinstance(after.get("table_settings"), dict) else {}
    for field in sorted(set(before_table.keys()) | set(after_table.keys())):
        if field == "owner_email":
            continue
        add_change("table_settings", "table", field, before_table.get(field), after_table.get(field))

    def compare_keyed_dict_section(area: str, before_section: Any, after_section: Any) -> None:
        before_map = before_section if isinstance(before_section, dict) else {}
        after_map = after_section if isinstance(after_section, dict) else {}
        for item_name in sorted(set(before_map.keys()) | set(after_map.keys())):
            old_cfg = before_map.get(item_name)
            new_cfg = after_map.get(item_name)
            old_dict = old_cfg if isinstance(old_cfg, dict) else None
            new_dict = new_cfg if isinstance(new_cfg, dict) else None
            if old_dict is None:
                changes.append({"area": area, "item": item_name, "field": "status", "old": None, "new": "added"})
                for field in sorted((new_dict or {}).keys()):
                    add_change(area, item_name, field, None, (new_dict or {}).get(field))
                continue
            if new_dict is None:
                changes.append({"area": area, "item": item_name, "field": "status", "old": "present", "new": "removed"})
                continue
            if area == "columns":
                old_enabled = bool(old_dict.get("enabled", True))
                new_enabled = bool(new_dict.get("enabled", True))
                if old_enabled != new_enabled:
                    changes.append(
                        {
                            "area": area,
                            "item": item_name,
                            "field": "status",
                            "old": "on" if old_enabled else "off",
                            "new": "on" if new_enabled else "off",
                        }
                    )
                    continue
            for field in sorted(set(old_dict.keys()) | set(new_dict.keys())):
                if area == "columns" and field == "enabled":
                    continue
                add_change(area, item_name, field, old_dict.get(field), new_dict.get(field))

    compare_keyed_dict_section("columns", before.get("columns"), after.get("columns"))
    compare_keyed_dict_section("table_checks", before.get("table_checks"), after.get("table_checks"))
    compare_keyed_dict_section("cross_column_rules", before.get("cross_column_rules"), after.get("cross_column_rules"))

    before_bl = before.get("baseline_settings") if isinstance(before.get("baseline_settings"), dict) else {}
    after_bl = after.get("baseline_settings") if isinstance(after.get("baseline_settings"), dict) else {}
    for field in sorted(set(before_bl.keys()) | set(after_bl.keys())):
        add_change("baseline_settings", "baseline", field, before_bl.get(field), after_bl.get(field))

    return changes


def write_config_change_log(
    *,
    conn,
    table_id: str,
    fully_qualified_name: str,
    change_type: str,
    changed_by: str,
    change_reason: str = "",
    config_before: Optional[Dict[str, Any]] = None,
    config_after: Optional[Dict[str, Any]] = None,
    changes_summary: Optional[List[Dict[str, Any]]] = None,
) -> int:
    if not change_log_available(conn=conn):
        logger.warning(
            "Config change log table %suc1_config_change_log_b is unavailable; skipping log write for %s.",
            PREFIX,
            fully_qualified_name,
        )
        return 0

    version_df = execute_query(
        f"""
        SELECT COALESCE(MAX(version), 0) AS max_version
        FROM {PREFIX}uc1_config_change_log_b
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fully_qualified_name))
        """,
        {"fully_qualified_name": fully_qualified_name},
        conn=conn,
    )
    max_version = 0
    if version_df is not None and not version_df.empty:
        try:
            max_version = int(version_df.iloc[0].get("max_version") or 0)
        except Exception:
            max_version = 0
    version = max_version + 1

    execute_write(
        f"""
        INSERT INTO {PREFIX}uc1_config_change_log_b (
            change_id,
            table_id,
            fully_qualified_name,
            change_type,
            changed_by,
            changed_timestamp,
            change_reason,
            config_before,
            config_after,
            changes_summary,
            version
        ) VALUES (
            :change_id,
            :table_id,
            :fully_qualified_name,
            :change_type,
            :changed_by,
            current_timestamp(),
            :change_reason,
            :config_before,
            :config_after,
            :changes_summary,
            :version
        )
        """,
        {
            "change_id": str(uuid.uuid4()),
            "table_id": str(table_id or ""),
            "fully_qualified_name": str(fully_qualified_name or ""),
            "change_type": str(change_type or "").upper(),
            "changed_by": str(changed_by or ""),
            "change_reason": str(change_reason or ""),
            "config_before": None if config_before is None else json.dumps(config_before, default=str),
            "config_after": None if config_after is None else json.dumps(config_after, default=str),
            "changes_summary": json.dumps(changes_summary or [], default=str),
            "version": int(version),
        },
        conn=conn,
    )
    return version
