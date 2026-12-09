from pathlib import Path
import sys

import dash
import dash_bootstrap_components as dbc
import pytest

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
from pages.onboarding import _date_parse_expr, _get_date_column_options


def _call_parse_like_profile(name: str, dtype: str, parse_mode: str = None):
    dtype_norm = str(dtype or "STRING").upper().split("(")[0].split("<")[0].strip()
    return _date_parse_expr(name, dtype_norm, numeric_mode=parse_mode)


def _query_or_skip(sql: str):
    try:
        return execute_query(sql)
    except Exception as e:
        pytest.skip(f"Databricks query unavailable in this environment: {e}")


def _describe_columns(fqn: str):
    df = _query_or_skip(f"DESCRIBE TABLE {fqn}")
    columns = {}
    for _, row in df.iterrows():
        cname = str(row.iloc[0]).strip()
        if not cname or cname.startswith("#"):
            continue
        columns[cname] = str(row.iloc[1]).strip() if len(df.columns) > 1 else "STRING"
    return columns


def test_date_parse_expr_call_pattern_is_safe():
    assert _call_parse_like_profile("s", "STRING") is not None
    assert _call_parse_like_profile("d", "DATE") is not None
    assert _call_parse_like_profile("t", "TIMESTAMP") is not None
    assert _call_parse_like_profile("i", "INT", parse_mode="yyyymmdd") is not None


@pytest.mark.parametrize(
    "table_name,expected_present",
    [
        ("bronze_barrows_measurement", {"date", "updated", "__START_AT"}),
        ("bronze_barrows_campaign", {"__START_AT"}),
        ("bronze_barrows_placement", {"__START_AT"}),
    ],
)
def test_prd_date_candidates_explain(table_name, expected_present):
    fqn = f"comms_media_prd.exposure_data_asset.{table_name}"
    columns = _describe_columns(fqn)
    if not columns:
        pytest.skip(f"{fqn} could not be described here (needs live Databricks access).")
    _, date_cols, dropped = _get_date_column_options(columns, fqn=fqn)
    candidate_names = {c["name"] for c in date_cols}

    assert "uptime" not in candidate_names
    assert set(d.get("name") for d in dropped) == set()
    assert expected_present.issubset(candidate_names)

    for c in date_cols:
        expr = _call_parse_like_profile(c["name"], c.get("dtype"), parse_mode=c.get("parse_mode"))
        assert expr is not None
        df = _query_or_skip(f"EXPLAIN SELECT {expr} AS __d FROM {fqn} LIMIT 1")
        assert df is not None
        assert not df.empty
