#!/usr/bin/env python3
import re
import sys

import dash
from db.connection import execute_query

_APP = dash.Dash(__name__, use_pages=True, pages_folder="")
from pages.onboarding import _date_parse_expr, _get_date_column_options


TARGET_CATALOG = "comms_media_prd"
TARGET_SCHEMA = "exposure_data_asset"


def _bt(name: str) -> str:
    return "`" + str(name).replace("`", "``") + "`"


def _validate_ident(name: str):
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", str(name or "")):
        raise ValueError(f"Invalid identifier: {name}")


def _table_names():
    df = execute_query(f"SHOW TABLES IN {TARGET_CATALOG}.{TARGET_SCHEMA}")
    if df is None or df.empty:
        return []
    name_col = None
    for col in df.columns:
        if str(col).lower() in {"tablename", "table_name", "name"}:
            name_col = col
            break
    if name_col is None:
        name_col = df.columns[1] if len(df.columns) > 1 else df.columns[0]
    return [str(v) for v in df[name_col].dropna().tolist()]


def _describe_columns(fqn: str):
    df = execute_query(f"DESCRIBE TABLE {fqn}")
    cols = {}
    if df is None or df.empty:
        return cols
    for _, row in df.iterrows():
        cname = str(row.iloc[0]).strip()
        if not cname or cname.startswith("#"):
            continue
        cols[cname] = str(row.iloc[1]).strip() if len(df.columns) > 1 else "STRING"
    return cols


def _explain_ok(fqn: str, expr_sql: str):
    try:
        execute_query(f"EXPLAIN SELECT {expr_sql} AS __d FROM {fqn} LIMIT 1")
        return True, ""
    except Exception as e:
        return False, str(e)


def main():
    failures = []
    tables = _table_names()
    if not tables:
        print("No tables found.")
        return 0

    for table in sorted(tables):
        _validate_ident(table)
        fqn = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.{table}"
        cols = _describe_columns(fqn)
        _, candidates, dropped = _get_date_column_options(cols, fqn=fqn)
        kept_names = [c.get("name") for c in candidates]

        print(f"\n== {fqn} ==")
        print(f"kept: {kept_names}")
        print(f"dropped: {[{'name': d.get('name'), 'reason': d.get('reason')} for d in dropped]}")

        plan_failed = False
        for cand in candidates:
            name = cand["name"]
            expr = _date_parse_expr(name, str(cand.get("dtype") or "STRING"), numeric_mode=cand.get("parse_mode"))
            if not expr:
                failures.append((fqn, name, "no parse expression"))
                plan_failed = True
                continue
            ok, err = _explain_ok(fqn, expr)
            if not ok:
                failures.append((fqn, name, err))
                plan_failed = True
        print(f"profiling_query_plan: {'FAIL' if plan_failed else 'OK'}")

    if failures:
        print("\nPlanning failures:")
        for fqn, name, err in failures:
            print(f"- {fqn}.{name}: {err}")
        return 1
    print("\nZero planning failures.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
