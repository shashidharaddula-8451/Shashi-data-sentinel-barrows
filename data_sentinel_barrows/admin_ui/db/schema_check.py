from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
import sys
from typing import Dict, List, Optional, Set

from config.settings import TARGET_CATALOG, TARGET_SCHEMA
from db.connection import execute_query

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from common.schema_guard import MIGRATION_HINTS, REQUIRED_COLUMNS
except Exception:
    from admin_ui.common.schema_guard import MIGRATION_HINTS, REQUIRED_COLUMNS


DEFAULT_SCHEMA_DDL = "agent1/admin/ddl_scripts.ipynb"
_CACHE_LOCK = threading.Lock()
_CACHE = {"expires_at": 0.0, "snapshot": None}


def _migration_for(table_name: str, column_name: str) -> str:
    table_map = MIGRATION_HINTS.get(table_name, {})
    return table_map.get(column_name, DEFAULT_SCHEMA_DDL)


def check_schema(catalog: str = TARGET_CATALOG, schema: str = TARGET_SCHEMA) -> Dict[str, object]:
    tables = sorted(REQUIRED_COLUMNS.keys())
    table_list_sql = ", ".join(f"'{t}'" for t in tables)
    df = execute_query(
        f"""
        SELECT table_name, column_name
        FROM {catalog}.information_schema.columns
        WHERE table_schema = :table_schema
          AND table_name IN ({table_list_sql})
        """,
        {"table_schema": schema},
    )

    available: Dict[str, Set[str]] = {table: set() for table in tables}
    for _, row in df.iterrows():
        table_name = str(row.get("table_name") or "").strip().lower()
        column_name = str(row.get("column_name") or "").strip().lower()
        if table_name in available and column_name:
            available[table_name].add(column_name)

    missing: Dict[str, List[str]] = {}
    details = []
    for table, required in REQUIRED_COLUMNS.items():
        missing_cols = sorted(
            col for col in required if col.lower() not in available.get(table.lower(), set())
        )
        if missing_cols:
            missing[table] = missing_cols
            for col in missing_cols:
                details.append(
                    {
                        "table": table,
                        "column": col,
                        "migration": _migration_for(table, col),
                    }
                )

    return {
        "catalog": catalog,
        "schema": schema,
        "available": available,
        "missing": missing,
        "details": details,
    }


def get_schema_snapshot(force: bool = False, ttl_seconds: int = 300) -> Dict[str, object]:
    now = time.time()
    with _CACHE_LOCK:
        cached = _CACHE.get("snapshot")
        if not force and cached is not None and float(_CACHE.get("expires_at") or 0) > now:
            return cached
    try:
        snapshot = check_schema()
    except Exception as exc:
        logger.exception("Schema check failed.")
        snapshot = {
            "catalog": TARGET_CATALOG,
            "schema": TARGET_SCHEMA,
            "available": {},
            "missing": {},
            "details": [],
            "error": str(exc),
        }
    with _CACHE_LOCK:
        _CACHE["snapshot"] = snapshot
        _CACHE["expires_at"] = now + max(30, int(ttl_seconds))
    return snapshot


def table_has_column(table_name: str, column_name: str, snapshot: Optional[Dict[str, object]] = None) -> bool:
    snap = snapshot or get_schema_snapshot()
    available = snap.get("available") or {}
    cols = available.get(str(table_name).lower(), set())
    return str(column_name).lower() in cols
