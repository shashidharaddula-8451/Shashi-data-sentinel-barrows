import importlib
import pathlib
import sys
import types

import pytest

ADMIN_UI_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ADMIN_UI_ROOT) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI_ROOT))

# Lightweight stubs so onboarding can be imported in environments
# that do not have Dash/Databricks dependencies installed.
dash_stub = types.ModuleType("dash")

def _dash_component(*args, **kwargs):
    return {"args": args, "kwargs": kwargs}

class _DashNamespace:
    def __getattr__(self, _name):
        return _dash_component

dash_stub.dcc = _DashNamespace()
dash_stub.html = _DashNamespace()
dash_stub.register_page = lambda *args, **kwargs: None
dash_stub.ALL = "ALL"
dash_stub.MATCH = "MATCH"
dash_stub.ctx = types.SimpleNamespace(triggered_id=None)
dash_stub.exceptions = types.SimpleNamespace(PreventUpdate=Exception)
dash_stub.no_update = object()
dash_stub.Input = lambda *args, **kwargs: ("Input", args, kwargs)
dash_stub.Output = lambda *args, **kwargs: ("Output", args, kwargs)
dash_stub.State = lambda *args, **kwargs: ("State", args, kwargs)

def _callback(*args, **kwargs):
    def _decorator(fn):
        return fn
    return _decorator

dash_stub.callback = _callback
sys.modules.setdefault("dash", dash_stub)

dbc_stub = types.ModuleType("dash_bootstrap_components")

def _dbc_component(*args, **kwargs):
    return {"args": args, "kwargs": kwargs}

def _dbc_getattr(_name):
    return _dbc_component

dbc_stub.__getattr__ = _dbc_getattr
sys.modules.setdefault("dash_bootstrap_components", dbc_stub)

dmc_stub = types.ModuleType("dash_mantine_components")
dmc_stub.__getattr__ = _dbc_getattr
sys.modules.setdefault("dash_mantine_components", dmc_stub)

databricks_stub = types.ModuleType("databricks")
databricks_sql_stub = types.ModuleType("databricks.sql")
databricks_stub.sql = databricks_sql_stub
sys.modules.setdefault("databricks", databricks_stub)
sys.modules.setdefault("databricks.sql", databricks_sql_stub)

pandas_stub = types.ModuleType("pandas")
pandas_stub.DataFrame = object
sys.modules.setdefault("pandas", pandas_stub)

onboarding = importlib.import_module("pages.onboarding")
settings = importlib.import_module("config.settings")


@pytest.mark.parametrize(
    "dtype,column_name,expected",
    [
        # no profile: text-like strings may be category or free text
        ("STRING", "name", ["NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT", "FORMAT_PATTERN"]),
        ("STRING", "id", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY", "FORMAT_PATTERN"]),
        ("STRING", "partnerId", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY", "FORMAT_PATTERN"]),
        ("DOUBLE", "budget", ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT", "CROSS_COLUMN_CONSISTENCY"]),
        # numeric ids never get range / distribution / format checks
        ("BIGINT", "accounts.items.id", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY"]),
        ("INT", "stores.selected.items.id", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY"]),
        ("INT", "tickets.items", ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT", "CROSS_COLUMN_CONSISTENCY"]),
        ("BOOLEAN", "accounts.items.agency.billable", ["NULL_SPIKE", "DISTRIBUTION_DRIFT"]),
        ("TIMESTAMP", "x", ["NULL_SPIKE", "DATE_VALIDITY", "CROSS_COLUMN_CONSISTENCY"]),
        ("ARRAY<STRUCT<id:BIGINT>>", "accounts", ["NULL_SPIKE"]),
    ],
)
def test_get_available_checks_for_dtype(dtype, column_name, expected):
    actual = onboarding.get_available_checks_for_dtype(dtype, column_name)
    assert actual == expected


def test_decimal_has_numeric_range_not_format_pattern():
    checks = onboarding.get_available_checks_for_dtype("DOUBLE", "budget")
    assert "NUMERIC_RANGE" in checks
    assert "FORMAT_PATTERN" not in checks


def test_bigint_id_has_no_numeric_range():
    checks = onboarding.get_available_checks_for_dtype("BIGINT", "accounts.items.id")
    assert "NUMERIC_RANGE" not in checks
    assert "FORMAT_PATTERN" not in checks


def test_int_id_defaults_exclude_numeric_and_distribution():
    defaults = onboarding.get_default_checks_for_dtype("INT", "id")
    assert "NUMERIC_RANGE" not in defaults
    assert "DISTRIBUTION_DRIFT" not in defaults


def test_nothing_is_coming_soon():
    assert not onboarding.COMING_SOON_CHECKS


def test_every_offered_table_check_has_a_unit():
    for chk in onboarding.TABLE_CHECK_TYPES:
        assert chk.get("unit") is not None
        assert chk.get("unit_code")


def test_table_check_threshold_validation():
    ok = {"VOLUME_ANOMALY": {"enabled": True, "warn": 20, "crit": 50}}
    assert onboarding._validate_table_check_thresholds(ok) == []
    bad_order = {"VOLUME_ANOMALY": {"enabled": True, "warn": 60, "crit": 50}}
    assert onboarding._validate_table_check_thresholds(bad_order)
    blank = {"VOLUME_ANOMALY": {"enabled": True, "warn": None, "crit": 50}}
    assert onboarding._validate_table_check_thresholds(blank)
    off = {"VOLUME_ANOMALY": {"enabled": False, "warn": None, "crit": None}}
    assert onboarding._validate_table_check_thresholds(off) == []
    no_thr = {"SCHEMA_DRIFT": {"enabled": True, "warn": None, "crit": None}}
    assert onboarding._validate_table_check_thresholds(no_thr) == []


def test_step1_defaults():
    assert onboarding.DEFAULT_ONBOARD_CATALOG == "comms_media_prd"
    assert onboarding.DEFAULT_ONBOARD_SCHEMA == "exposure_data_asset"
    assert onboarding.DEFAULT_ONBOARD_LAYER == "BRONZE"
    assert onboarding.DEFAULT_ONBOARD_INGESTION == "FILE"
    assert onboarding.DEFAULT_ONBOARD_FREQUENCY == "DAILY"
