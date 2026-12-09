import json
import re
from pathlib import Path
import sys

import pandas as pd
import pytest

ADMIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
for root in (ADMIN_ROOT, REPO_ROOT):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from db.schema_check import REQUIRED_COLUMNS, check_schema


def _iter_source_texts():
    for base in (REPO_ROOT / "admin_ui", REPO_ROOT / "agent1"):
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ipynb"}:
                continue
            text = path.read_text(encoding="utf-8")
            if path.suffix == ".ipynb":
                nb = json.loads(text)
                text = "\n".join(
                    "".join(cell.get("source", []))
                    for cell in nb.get("cells", [])
                    if cell.get("cell_type") == "code"
                )
            yield path, text


def _sql_blocks(text: str):
    pattern = re.compile(r'(?:f)?"""(.*?)"""|(?:f)?\'\'\'(.*?)\'\'\'', re.S)
    for m in pattern.finditer(text):
        body = m.group(1) if m.group(1) is not None else m.group(2)
        if body and "uc1_" in body:
            yield body


def test_schema_required_columns_cover_uc1_sql_column_references():
    keyword_ignore = {
        "select", "from", "where", "join", "left", "right", "inner", "outer", "full", "on", "and", "or",
        "as", "with", "group", "by", "order", "limit", "offset", "partition", "over", "case", "when",
        "then", "else", "end", "distinct", "is", "not", "null", "true", "false", "in", "into", "update",
        "set", "insert", "values", "delete", "having", "desc", "asc", "coalesce", "lower", "upper", "trim",
        "cast", "count", "max", "min", "sum", "avg", "round", "date_sub", "regexp_extract", "substring_index",
        "row_number", "current_timestamp", "to_date", "printf", "nullif", "json_extract",
        "table_name",
    }

    missing = []
    required_by_table = {table: set(cols) for table, cols in REQUIRED_COLUMNS.items()}
    all_required = set().union(*required_by_table.values())
    uc1_tables = set(REQUIRED_COLUMNS.keys())

    for path, text in _iter_source_texts():
        for sql in _sql_blocks(text):
            all_uc_tables = set(re.findall(r"\b(uc[0-9]_[a-z0-9_]+)\b", sql.lower()))
            if any(not t.startswith("uc1_") for t in all_uc_tables):
                continue
            tables = set(re.findall(r"\b(uc1_[a-z0-9_]+)\b", sql.lower()))
            tables = {t for t in tables if t in uc1_tables}
            if not tables:
                continue
            union_cols = set().union(*(required_by_table[t] for t in tables))

            dotted = re.findall(r"\.\s*([a-z_][a-z0-9_]*)\b", sql.lower())
            for col in dotted:
                if col in keyword_ignore or col in uc1_tables or col.endswith("_b"):
                    continue
                if col not in all_required:
                    continue
                if col not in union_cols:
                    missing.append((str(path), sorted(tables), col))

            insert_lists = re.findall(r"insert\s+into\s+[^\(]+\((.*?)\)\s*values", sql, flags=re.I | re.S)
            for section in insert_lists:
                for raw_col in section.split(","):
                    col = re.sub(r"[^A-Za-z0-9_]", "", raw_col).strip().lower()
                    if not col or col in keyword_ignore or col in uc1_tables:
                        continue
                    if col not in all_required:
                        continue
                    if col not in union_cols:
                        missing.append((str(path), sorted(tables), col))

    assert missing == [], f"Columns missing from REQUIRED_COLUMNS: {missing[:20]}"


def test_schema_check_reports_missing_optional_and_onboarding_history_uses_null(monkeypatch):
    rows = []
    for table, cols in REQUIRED_COLUMNS.items():
        for col in cols:
            if table == "uc1_table_registry_b" and col == "last_modified_timestamp":
                continue
            rows.append({"table_name": table, "column_name": col})

    monkeypatch.setattr("db.schema_check.execute_query", lambda *_a, **_k: pd.DataFrame(rows))
    snapshot = check_schema()
    assert "uc1_table_registry_b" in snapshot["missing"]
    assert "last_modified_timestamp" in snapshot["missing"]["uc1_table_registry_b"]

    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )
    from admin_ui.pages import onboarding_history

    monkeypatch.setattr(onboarding_history, "get_schema_snapshot", lambda: snapshot)
    monkeypatch.setattr(onboarding_history, "change_log_available", lambda: False)
    captured_sql = {}

    def fake_execute_query(sql, *_args, **_kwargs):
        captured_sql["text"] = sql
        return pd.DataFrame([{"table_name": "bronze_barrows_campaign"}])

    monkeypatch.setattr(onboarding_history, "execute_query", fake_execute_query)
    result = onboarding_history._load_history()
    assert result["ok"] is True
    assert "last_modified_timestamp" in captured_sql["text"]
    assert "CAST(NULL AS TIMESTAMP) AS last_modified_timestamp" in captured_sql["text"]
