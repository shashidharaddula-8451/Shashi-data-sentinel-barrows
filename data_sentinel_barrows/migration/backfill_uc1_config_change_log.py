"""
Backfill script for ${catalog}.${schema}.uc1_config_change_log_b.

Run manually in a Databricks notebook or job cluster with Spark available.
This script is intentionally not invoked by the app.
"""

import json
import os
import uuid
from collections import defaultdict


CATALOG = os.environ.get("TARGET_CATALOG", "learning_dev")
SCHEMA = os.environ.get("TARGET_SCHEMA", "s819534")
PREFIX = f"{CATALOG}.{SCHEMA}."
LOG_TABLE = f"{PREFIX}uc1_config_change_log_b"


def _snapshot_for_fqn_at_version(fqn: str, version: int) -> dict:
    reg_df = spark.sql(
        f"""
        SELECT *
        FROM {PREFIX}uc1_table_registry_b VERSION AS OF {version}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM('{fqn}'))
        ORDER BY registered_timestamp DESC
        LIMIT 1
        """
    ).toPandas()
    if reg_df.empty:
        return {}
    reg = reg_df.iloc[0].to_dict()

    col_df = spark.sql(
        f"""
        SELECT *
        FROM {PREFIX}uc1_column_registry_b VERSION AS OF {version}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM('{fqn}'))
        """
    ).toPandas()
    col_val_df = spark.sql(
        f"""
        SELECT *
        FROM {PREFIX}uc1_column_validation_registry_b VERSION AS OF {version}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM('{fqn}'))
        """
    ).toPandas()
    tbl_val_df = spark.sql(
        f"""
        SELECT *
        FROM {PREFIX}uc1_table_validation_registry_b VERSION AS OF {version}
        WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM('{fqn}'))
        """
    ).toPandas()

    checks_by_col = defaultdict(list)
    if not col_val_df.empty:
        for _, row in col_val_df.iterrows():
            checks_by_col[str(row["column_name"])].append(
                {
                    "name": str(row["validation_name"]),
                    "is_active": bool(row.get("is_active", True)),
                    "warn": row.get("warning_threshold"),
                    "crit": row.get("critical_threshold"),
                }
            )

    columns = {}
    if not col_df.empty:
        for _, row in col_df.iterrows():
            cname = str(row["column_name"])
            active_checks = sorted(
                [c["name"] for c in checks_by_col.get(cname, []) if c.get("is_active")]
            )
            first = next((c for c in checks_by_col.get(cname, []) if c.get("is_active")), None)
            columns[cname] = {
                "dtype": str(row.get("expected_data_type", "STRING")),
                "nullable": bool(row.get("is_nullable", True)),
                "enabled": bool(row.get("is_active", True)),
                "checks": active_checks,
                "warn_threshold": first.get("warn") if first else None,
                "crit_threshold": first.get("crit") if first else None,
            }

    table_checks = {}
    if not tbl_val_df.empty:
        for _, row in tbl_val_df.iterrows():
            name = str(row["validation_name"])
            table_checks[name] = {
                "enabled": bool(row.get("is_active", True)),
                "warn": row.get("warning_threshold"),
                "crit": row.get("critical_threshold"),
            }

    return {
        "table_settings": {
            "table_id": str(reg.get("table_id") or ""),
            "catalog": str(reg.get("table_catalog") or ""),
            "schema": str(reg.get("table_schema") or ""),
            "table_name": str(reg.get("table_name") or ""),
            "fully_qualified_name": str(reg.get("fully_qualified_name") or ""),
            "layer": str(reg.get("ingestion_pattern") or ""),
            "ingestion_type": str(reg.get("source_type") or ""),
            "ingestion_frequency": str(reg.get("ingestion_frequency") or ""),
            "date_column": str(reg.get("business_date_column") or ""),
            "validation_lag_days": reg.get("validation_lag_days"),
            "is_active": bool(reg.get("is_active", True)),
        },
        "columns": columns,
        "table_checks": table_checks,
        "baseline_settings": {
            "mode": str(reg.get("baseline_mode") or ""),
            "window_start": str(reg.get("baseline_window_start") or ""),
            "window_end": str(reg.get("baseline_window_end") or ""),
            "baseline_window_type": str(reg.get("baseline_window_type") or ""),
            "baseline_history_start": str(reg.get("baseline_history_start") or ""),
        },
    }


def _change_type(prev_snapshot: dict, curr_snapshot: dict, first: bool) -> str:
    if first:
        return "REGISTER"
    prev_active = bool(((prev_snapshot or {}).get("table_settings") or {}).get("is_active", True))
    curr_active = bool(((curr_snapshot or {}).get("table_settings") or {}).get("is_active", True))
    if prev_active and not curr_active:
        return "UNREGISTER"
    if (not prev_active) and curr_active:
        return "REGISTER"
    return "MODIFY"


def backfill():
    fqns = [
        r["fully_qualified_name"]
        for r in spark.sql(f"SELECT DISTINCT fully_qualified_name FROM {PREFIX}uc1_table_registry_b").collect()
        if r["fully_qualified_name"]
    ]
    for fqn in fqns:
        hist_df = spark.sql(f"DESCRIBE HISTORY {PREFIX}uc1_table_registry_b").toPandas()
        versions = sorted([int(v) for v in hist_df["version"].tolist()])
        prev = None
        existing = spark.sql(
            f"""
            SELECT COALESCE(MAX(version), 0) AS max_version
            FROM {LOG_TABLE}
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM('{fqn}'))
            """
        ).collect()[0]["max_version"]
        out_version = int(existing or 0)
        for v in versions:
            snap = _snapshot_for_fqn_at_version(fqn, v)
            if not snap:
                continue
            if prev is not None and json.dumps(prev, sort_keys=True, default=str) == json.dumps(snap, sort_keys=True, default=str):
                continue
            out_version += 1
            ch_type = _change_type(prev, snap, first=(prev is None))
            reason = f"Backfilled from Delta history version {v}"
            spark.sql(
                f"""
                INSERT INTO {LOG_TABLE}
                VALUES (
                    '{uuid.uuid4()}',
                    '{str((snap.get("table_settings") or {}).get("table_id") or "")}',
                    '{fqn}',
                    '{ch_type}',
                    'backfill_script',
                    current_timestamp(),
                    '{reason}',
                    {('NULL' if prev is None else "'" + json.dumps(prev, default=str).replace("'", "''") + "'")},
                    '{json.dumps(snap, default=str).replace("'", "''")}',
                    '[]',
                    {out_version}
                )
                """
            )
            prev = snap


if __name__ == "__main__":
    backfill()
