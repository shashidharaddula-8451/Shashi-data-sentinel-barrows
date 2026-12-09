import json
from types import SimpleNamespace

import pandas as pd

from admin_ui.utils.transformation_registration import (
    RegistrationRequest,
    date_column_options,
    find_active_duplicate,
    function_is_defined,
    normalize_notebook_path,
    normalize_survival_rate,
    parse_checks_enabled,
    signed_in_user,
    suggest_date_column,
    validate_registration,
)


def test_normalize_notebook_path_accepts_workspace_paths_and_strips_prefixes():
    assert normalize_notebook_path("/Users/me@8451.com/test_nb")[0] == "/Users/me@8451.com/test_nb"
    assert normalize_notebook_path("/Workspace/Users/me@8451.com/test_nb.ipynb")[0] == "/Users/me@8451.com/test_nb"


def test_normalize_notebook_path_rejects_browser_links():
    path, err = normalize_notebook_path(
        "https://adb-123.azuredatabricks.net/editor/notebooks/123?o=999#command/1"
    )
    assert path is None
    assert "browser link" in err.lower()


def test_normalize_survival_rate_accepts_percent_or_fraction():
    assert normalize_survival_rate(92)[0] == 0.92
    assert normalize_survival_rate("0.92")[0] == 0.92
    assert normalize_survival_rate("92%")[0] == 0.92


def test_normalize_survival_rate_rejects_out_of_range():
    _, err = normalize_survival_rate(0)
    assert "greater than 0%" in err
    _, err = normalize_survival_rate(180)
    assert "at most 100%" in err


def test_suggest_date_column_prefers_business_names_over_audit_timestamps():
    cols = [
        ("updated", "TIMESTAMP"),
        ("measurement_date", "DATE"),
        ("created_at", "TIMESTAMP"),
    ]
    assert suggest_date_column(cols) == "measurement_date"


def test_date_column_options_put_likely_columns_first():
    opts = date_column_options([
        ("updated", "TIMESTAMP"),
        ("measurement_date", "DATE"),
        ("business_date", "DATE"),
        ("id", "STRING"),
    ])
    assert [o["value"] for o in opts[:2]] == ["business_date", "measurement_date"]


def test_parse_checks_enabled_accepts_json_or_text():
    assert parse_checks_enabled('["ROW_COUNT_RATIO", "JOIN_FANOUT"]') == ["JOIN_FANOUT", "ROW_COUNT_RATIO"]
    assert parse_checks_enabled("NULL_FILTER, ROW_COUNT_RATIO") == ["NULL_FILTER", "ROW_COUNT_RATIO"]


def test_function_is_defined_for_python_and_whole_notebook_default():
    source = "def transform_raw_to_silver_transactions(df):\n    return df\n"
    assert function_is_defined(source, "transform_raw_to_silver_transactions", "PYTHON")
    assert function_is_defined(source, "", "PYTHON")
    assert not function_is_defined(source, "missing_fn", "PYTHON")


def test_signed_in_user_reads_forwarded_headers():
    hdrs = {"X-Forwarded-Email": "revathi@8451.com"}
    assert signed_in_user(hdrs) == "revathi@8451.com"


def test_find_active_duplicate_uses_normalized_paths():
    dup = find_active_duplicate(
        rows=[{
            "transformation_id": "abc123",
            "target_fully_qualified_name": "cat.sch.target",
            "source_fully_qualified_name": "cat.sch.source",
            "notebook_path": "/Users/me/test.ipynb",
            "function_name": "transform_fn",
            "is_active": True,
        }],
        target_fqn="cat.sch.target",
        source_fqn="cat.sch.source",
        notebook_path="/Workspace/Users/me/test",
        function_name="transform_fn",
    )
    assert dup == "abc123"


def _fake_execute_query(sql, params=None):
    sql = " ".join(str(sql).split())
    params = params or {}
    if "FROM `learning_dev`.information_schema.columns" in sql:
        table = params.get("table")
        if table == "source_table":
            return pd.DataFrame([
                {"column_name": "id", "data_type": "STRING"},
                {"column_name": "date", "data_type": "STRING"},
                {"column_name": "updated", "data_type": "TIMESTAMP"},
            ])
        if table == "target_table":
            return pd.DataFrame([
                {"column_name": "measurement_date", "data_type": "DATE"},
                {"column_name": "updated", "data_type": "TIMESTAMP"},
            ])
        if table == "uc3_transformation_registry_b":
            return pd.DataFrame([
                {"column_name": "transformation_id", "data_type": "STRING"},
                {"column_name": "source_date_column", "data_type": "STRING"},
                {"column_name": "target_date_column", "data_type": "STRING"},
            ])
    if "SELECT business_date_column" in sql:
        fqn = params["fqn"]
        if fqn.endswith("source_table"):
            return pd.DataFrame([{"business_date_column": None}])
        return pd.DataFrame([{"business_date_column": None}])
    if "FROM learning_dev.s819534.uc3_transformation_registry_b" in sql:
        return pd.DataFrame([])
    raise AssertionError(f"Unexpected query: {sql} | params={params}")


def _fake_http_get(url, headers=None, params=None, timeout=30):
    if url.endswith("/api/2.0/workspace/get-status"):
        return SimpleNamespace(status_code=200, json=lambda: {"object_type": "NOTEBOOK", "language": "PYTHON"})
    if url.endswith("/api/2.0/workspace/export"):
        src = "def transform_raw_to_silver_transactions(df):\n    return df\n"
        import base64
        return SimpleNamespace(status_code=200, json=lambda: {"content": base64.b64encode(src.encode()).decode()})
    raise AssertionError(url)


def test_validate_registration_resolves_barrows_date_columns_and_normalizes_survival_rate():
    result = validate_registration(
        RegistrationRequest(
            target_fqn="learning_dev.s819534.target_table",
            source_fqn="learning_dev.s819534.source_table",
            notebook_path="/Workspace/Users/me/test_nb.ipynb",
            checks_enabled=["ROW_COUNT_RATIO", "NULL_FILTER"],
            expected_survival_rate="92",
            target_layer="SILVER",
            function_name="transform_raw_to_silver_transactions",
            registered_by_hint="manual_entry",
        ),
        execute_query=_fake_execute_query,
        registry_table="learning_dev.s819534.uc3_transformation_registry_b",
        layer_registry_table="learning_dev.s819534.uc2_layer_registry_b",
        host="https://adb.example.databricks.net",
        token="dapi...",
        signed_in="revathi@8451.com",
        http_get=_fake_http_get,
    )
    assert result.ok
    assert result.record["notebook_path"] == "/Users/me/test_nb"
    assert result.record["expected_survival_rate"] == 0.92
    assert json.loads(result.record["checks_enabled"]) == ["NULL_FILTER", "ROW_COUNT_RATIO"]
    assert result.record["source_date_column"] == "date"
    assert result.record["target_date_column"] == "measurement_date"
    assert result.record["registered_by"] == "revathi@8451.com"


def test_validate_registration_rejects_missing_function_or_duplicates():
    bad_fn = validate_registration(
        RegistrationRequest(
            target_fqn="learning_dev.s819534.target_table",
            source_fqn="learning_dev.s819534.source_table",
            notebook_path="/Users/me/test_nb",
            checks_enabled=["ROW_COUNT_RATIO"],
            expected_survival_rate=92,
            function_name="missing_fn",
        ),
        execute_query=_fake_execute_query,
        registry_table="learning_dev.s819534.uc3_transformation_registry_b",
        layer_registry_table="learning_dev.s819534.uc2_layer_registry_b",
        host="https://adb.example.databricks.net",
        token="dapi...",
        signed_in="revathi@8451.com",
        http_get=_fake_http_get,
    )
    assert not bad_fn.ok and "not defined" in bad_fn.message

    def dup_query(sql, params=None):
        sql = " ".join(str(sql).split())
        if "FROM learning_dev.s819534.uc3_transformation_registry_b" in sql:
            return pd.DataFrame([{
                "transformation_id": "dup1",
                "target_fully_qualified_name": "learning_dev.s819534.target_table",
                "source_fully_qualified_name": "learning_dev.s819534.source_table",
                "notebook_path": "/Users/me/test_nb",
                "function_name": "transform_raw_to_silver_transactions",
                "is_active": True,
            }])
        return _fake_execute_query(sql, params)

    dup = validate_registration(
        RegistrationRequest(
            target_fqn="learning_dev.s819534.target_table",
            source_fqn="learning_dev.s819534.source_table",
            notebook_path="/Users/me/test_nb",
            checks_enabled=["NULL_FILTER"],
            expected_survival_rate=92,
            function_name="transform_raw_to_silver_transactions",
        ),
        execute_query=dup_query,
        registry_table="learning_dev.s819534.uc3_transformation_registry_b",
        layer_registry_table="learning_dev.s819534.uc2_layer_registry_b",
        host="https://adb.example.databricks.net",
        token="dapi...",
        signed_in="revathi@8451.com",
        http_get=_fake_http_get,
    )
    assert not dup.ok and "already registered" in dup.message


# ── Typed (manual) tables: tables / notebooks the app cannot read ─────────────────

PRIVATE_TARGET = "learning_dev.t371193.agent3_test_silver"
PRIVATE_SOURCE = "learning_dev.s819534.source_table"


def _query_private_target(sql, params=None):
    """The app sees no columns for a schema it has no access to."""
    flat = " ".join(str(sql).split())
    if "information_schema.columns" in flat and (params or {}).get("schema") == "t371193":
        return pd.DataFrame([])
    return _fake_execute_query(sql, params)


def _http_forbidden(url, headers=None, params=None, timeout=30):
    return SimpleNamespace(status_code=403, json=lambda: {})


def _http_missing(url, headers=None, params=None, timeout=30):
    return SimpleNamespace(status_code=404, json=lambda: {})


def _validate(req, query=_query_private_target, http=_fake_http_get):
    return validate_registration(
        req, execute_query=query,
        registry_table="learning_dev.s819534.uc3_transformation_registry_b",
        layer_registry_table="learning_dev.s819534.uc2_layer_registry_b",
        host="https://adb.example.databricks.net", token="dapi...",
        signed_in="t371193@8451.com", http_get=http,
    )


def _typed(**overrides):
    base = dict(
        target_fqn=PRIVATE_TARGET, source_fqn=PRIVATE_SOURCE,
        notebook_path="/Users/t371193@8451.com/agent3_test/agent3_test_silver_transform",
        checks_enabled=["JOIN_FANOUT", "ROW_COUNT_RATIO"], expected_survival_rate=95,
        function_name="transform_raw_to_silver_transactions",
        source_date_column="date", target_date_column="transaction_date",
        manual_entry=True,
    )
    base.update(overrides)
    return RegistrationRequest(**base)


def test_typed_entry_accepts_table_the_app_cannot_read_with_warning():
    result = _validate(_typed())
    assert result.ok, result.message
    assert result.record["target_fully_qualified_name"] == PRIVATE_TARGET
    assert result.record["target_date_column"] == "transaction_date"  # kept as typed
    assert result.record["source_date_column"] == "date"              # readable table: checked
    assert any("cannot read" in w and PRIVATE_TARGET in w for w in result.warnings)


def test_typed_entry_still_checks_columns_of_tables_the_app_can_read():
    result = _validate(_typed(source_date_column="no_such_column"))
    assert not result.ok and "does not exist" in result.message


def test_typed_entry_needs_a_date_column_for_an_unreadable_table():
    result = _validate(_typed(target_date_column=None))
    assert not result.ok and "Type the business-date column of the target table" in result.message
    bad = _validate(_typed(target_date_column="drop table x"))
    assert not bad.ok and "not a valid column name" in bad.message


def test_registry_mode_is_unchanged_for_unreadable_tables():
    result = _validate(_typed(manual_entry=False))
    assert not result.ok and "Cannot read the columns" in result.message


def test_typed_entry_tolerates_private_notebook_but_not_a_wrong_path():
    private = _validate(_typed(), http=_http_forbidden)
    assert private.ok, private.message
    assert any("cannot open" in w for w in private.warnings)
    missing = _validate(_typed(), http=_http_missing)
    assert not missing.ok and "No notebook found" in missing.message
    registry_mode = _validate(_typed(manual_entry=False), http=_http_forbidden)
    assert not registry_mode.ok and "not allowed to read" in registry_mode.message


def test_typed_entry_source_message_does_not_mention_layer_registry():
    result = _validate(_typed(source_fqn="not_a_table"))
    assert not result.ok and result.message == "Enter the source table as catalog.schema.table."
