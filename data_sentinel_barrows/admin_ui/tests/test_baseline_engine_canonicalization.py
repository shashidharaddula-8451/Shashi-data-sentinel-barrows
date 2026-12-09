from datetime import date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.lib import baseline_engine


class _Expr:
    def __and__(self, _other):
        return self

    def __eq__(self, _other):
        return self


class _FakeFunctions:
    @staticmethod
    def col(_name):
        return _Expr()


class _RegistryTable:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, _expr):
        return self

    def collect(self):
        return self._rows


class _DataTable:
    def __init__(self, columns):
        self.columns = columns


class _FakeSpark:
    def table(self, name):
        if name == "tbl_registry":
            return _RegistryTable([{"validation_name": "SCHEMA_DRIFT"}])
        if name == "learning_dev.s819534.sample":
            return _DataTable(["id", "amount", "__START_AT"])
        raise AssertionError(f"Unexpected table lookup: {name}")


def test_baseline_engine_treats_schema_drift_as_schema_conformance(monkeypatch):
    monkeypatch.setattr(baseline_engine, "F", _FakeFunctions())
    spark = _FakeSpark()

    table_validations = baseline_engine.load_table_validations(
        spark,
        "tbl_registry",
        "learning_dev.s819534.sample",
    )
    assert table_validations == {"SCHEMA_CONFORMANCE"}

    records = baseline_engine._compute_records_for_anchor(
        spark=spark,
        table_fqn="learning_dev.s819534.sample",
        business_date_col="__START_AT",
        start_dt=date(2026, 11, 1),
        end_dt=date(2026, 11, 30),
        baseline_date=date(2026, 12, 1),
        baseline_mode="AUTOMATIC",
        table_validations=table_validations,
        column_validation_configs={},
        active_columns=[],
        computed_by="test",
    )

    schema_rows = [r for r in records if r.get("check_type") == "SCHEMA_CONFORMANCE"]
    assert len(schema_rows) == 1
    assert schema_rows[0]["metric_name"] == "column_count"
    assert schema_rows[0]["mean_value"] == 3.0
