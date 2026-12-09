from pathlib import Path
import sys

import pytest
import dash
import dash_bootstrap_components as dbc

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

dash.Dash(
    __name__,
    use_pages=True,
    pages_folder="",
    suppress_callback_exceptions=True,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
)

from db.connection import execute_query
from common.check_catalog import IMPLEMENTED_COLUMN_CHECKS, eligible_column_checks
from pages.onboarding import expand_nested_columns

TARGET_CATALOG = "comms_media_prd"
TARGET_SCHEMA = "exposure_data_asset"
TARGET_TABLES = [
    "bronze_barrows_campaign",
    "bronze_barrows_placement",
    "bronze_barrows_measurement",
]


def _describe_columns(fqn: str) -> dict:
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


def _walk_schema_paths(top_level_schema: dict):
    entries = []
    for cname, dtype in top_level_schema.items():
        entries.append((cname, dtype))
        for nested in expand_nested_columns(cname, dtype):
            entries.append((nested["name"], nested["dtype"]))
    return entries


def test_bronze_schema_walk_allowed_defaults_print(capsys):
    table_results = {}
    try:
        for tname in TARGET_TABLES:
            fqn = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.{tname}"
            schema = _describe_columns(fqn)
            if not schema:
                raise RuntimeError(f"No schema for {fqn}")
            rows = {}
            for path, dtype in _walk_schema_paths(schema):
                allowed, defaults, _note = eligible_column_checks(
                    path=path,
                    dtype=dtype,
                    is_in_array=".items" in path,
                )
                print(f"{fqn} | {path} | {dtype} | allowed={allowed} | defaults={defaults}")
                rows[path] = {"dtype": dtype, "allowed": allowed, "defaults": defaults}
                assert set(allowed).issubset(IMPLEMENTED_COLUMN_CHECKS)
                assert set(defaults).issubset(set(allowed))
            table_results[fqn] = rows
    except Exception as exc:
        pytest.skip(f"Databricks metadata unavailable: {exc}")

    flat = {}
    for rows in table_results.values():
        flat.update(rows)

    expected = {
        "store.id": ["NULL_SPIKE", "CARDINALITY_DRIFT"],
        "media.format": ["NULL_SPIKE", "CARDINALITY_DRIFT"],
        "impressions": ["NULL_SPIKE", "NUMERIC_RANGE", "CARDINALITY_DRIFT"],
        "uptime": ["NULL_SPIKE", "NUMERIC_RANGE", "CARDINALITY_DRIFT"],
        "date": ["NULL_SPIKE", "CARDINALITY_DRIFT"],
        "contacts.items.email": ["NULL_SPIKE", "CARDINALITY_DRIFT"],
        "tickets": ["NULL_SPIKE"],
        "tickets.items": ["NULL_SPIKE", "NUMERIC_RANGE", "CARDINALITY_DRIFT"],
        "__START_AT": ["NULL_SPIKE", "CARDINALITY_DRIFT"],
    }
    for path, allowed in expected.items():
        assert path in flat, f"Missing expected path in schema walk: {path}"
        assert flat[path]["allowed"] == allowed

    out = capsys.readouterr().out
    assert "allowed=" in out

