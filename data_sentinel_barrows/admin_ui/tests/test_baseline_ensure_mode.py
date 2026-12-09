from datetime import date
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.lib import baseline_engine as be


@pytest.fixture(autouse=True)
def _skip_spark_import_check(monkeypatch):
    monkeypatch.setattr(be, "_ensure_spark_imports", lambda: None)


class _DummySpark:
    class _DummyDF:
        columns = ["registered_timestamp"]

    def table(self, _name):
        return self._DummyDF()


def test_ensure_baseline_for_date_skips_when_available(monkeypatch):
    spark = _DummySpark()
    monkeypatch.setattr(
        be,
        "_latest_registry_rows",
        lambda *_a, **_k: [{"fully_qualified_name": "learning_dev.s819534.sample_table"}],
    )
    monkeypatch.setattr(
        be,
        "_latest_available_baseline_date",
        lambda **kwargs: date(2026, 11, 1),
    )
    monkeypatch.setattr(be, "_checks_missing_baseline", lambda **kwargs: [])

    called = {"run": False}

    def _fail_run_baselines(**kwargs):
        called["run"] = True
        return []

    monkeypatch.setattr(be, "run_baselines", _fail_run_baselines)

    result = be.ensure_baseline_for_date(
        spark=spark,
        catalog="learning_dev",
        schema="s819534",
        fqn="learning_dev.s819534.sample_table",
        business_date="2026-11-14",
    )

    assert result["action"] == "skipped"
    assert result["baseline_date"] == "2026-11-01"
    assert called["run"] is False


def test_ensure_baseline_for_date_recomputes_when_checks_added_later(monkeypatch):
    # A baseline exists for the anchor, but checks added later (e.g. in Modify)
    # have no row yet: the same anchor must be recomputed.
    spark = _DummySpark()
    monkeypatch.setattr(
        be,
        "_latest_registry_rows",
        lambda *_a, **_k: [{"fully_qualified_name": "learning_dev.s819534.sample_table"}],
    )
    monkeypatch.setattr(be, "_latest_available_baseline_date", lambda **kwargs: date(2026, 11, 1))
    monkeypatch.setattr(
        be,
        "_checks_missing_baseline",
        lambda **kwargs: [("NULL_SPIKE", "store")],
    )
    seen = {}

    def _run_baselines(**kwargs):
        seen.update(kwargs)
        return [{"status": "SUCCESS", "anchor": "2026-11-01"}]

    monkeypatch.setattr(be, "run_baselines", _run_baselines)

    result = be.ensure_baseline_for_date(
        spark=spark,
        catalog="learning_dev",
        schema="s819534",
        fqn="learning_dev.s819534.sample_table",
        business_date="2026-11-14",
    )

    assert result["action"] == "computed"
    assert seen["anchor"] == date(2026, 11, 1)
    assert seen["catch_up"] is False


def test_ensure_baseline_for_date_computes_when_missing(monkeypatch):
    spark = _DummySpark()
    monkeypatch.setattr(
        be,
        "_latest_registry_rows",
        lambda *_a, **_k: [{"fully_qualified_name": "learning_dev.s819534.sample_table"}],
    )
    monkeypatch.setattr(be, "_latest_available_baseline_date", lambda **kwargs: None)
    monkeypatch.setattr(
        be,
        "run_baselines",
        lambda **kwargs: [
            {
                "status": "SUCCESS",
                "anchor": "2026-11-01",
                "window_start": "2026-10-01",
                "window_end": "2026-10-31",
            }
        ],
    )

    result = be.ensure_baseline_for_date(
        spark=spark,
        catalog="learning_dev",
        schema="s819534",
        fqn="learning_dev.s819534.sample_table",
        business_date="2026-11-14",
    )

    assert result["action"] == "computed"
    assert result["baseline_date"] == "2026-11-01"
    assert result["window_start"] == "2026-10-01"
    assert result["window_end"] == "2026-10-31"


def test_run_baselines_errors_when_business_date_is_scd_end(monkeypatch):
    spark = _DummySpark()
    monkeypatch.setattr(
        be,
        "_latest_registry_rows",
        lambda *_args, **_kwargs: [
            {
                "fully_qualified_name": "learning_dev.s819534.sample_table",
                "business_date_column": "__END_AT",
                "baseline_mode": "AUTOMATIC",
            }
        ],
    )

    summary = be.run_baselines(
        spark=spark,
        catalog="learning_dev",
        schema="s819534",
        anchor="2026-11-15",
        fqn="learning_dev.s819534.sample_table",
        mode="AUTOMATIC",
        catch_up=False,
        dry_run=True,
    )

    assert len(summary) == 1
    assert summary[0]["status"] == "ERROR"
    assert "business_date_column '__END_AT'" in summary[0]["error"]


def test_ensure_baseline_for_date_recomputes_insufficient_zero_sample(monkeypatch):
    spark = _DummySpark()
    monkeypatch.setattr(be, "_latest_registry_rows", lambda *_a, **_k: [{
        "fully_qualified_name": "learning_dev.s819534.sample_table",
    }])
    monkeypatch.setattr(be, "_latest_available_baseline_date", lambda **_k: None)
    monkeypatch.setattr(be, "run_baselines", lambda **_k: [{
        "status": "SUCCESS",
        "anchor": "2026-11-15",
        "window_start": "2026-10-15",
        "window_end": "2026-11-14",
    }])

    result = be.ensure_baseline_for_date(
        spark=spark,
        catalog="learning_dev",
        schema="s819534",
        fqn="",
        business_date="2026-11-19",
    )
    assert result["action"] == "computed"
    assert result["tables_computed"] == "1"


def test_yesterday_ist_is_one_day_before_ist_now():
    expected = be.datetime.now(be.IST_ZONE).date() - be.timedelta(days=1)
    assert be.yesterday_ist() == expected


def test_window_for_table_rolling(monkeypatch):
    monkeypatch.setattr(be, "_earliest_business_date", lambda *_a, **_k: None)
    monkeypatch.setattr(be, "_has_data_on_or_before_end", lambda *_a, **_k: False)

    start_dt, end_dt, window_type = be._window_for_table(
        spark=_DummySpark(),
        table_row={
            "fully_qualified_name": "learning_dev.s819534.sample_table",
            "business_date_column": "date",
            "baseline_window_type": "ROLLING",
        },
        anchor_dt=date(2026, 11, 15),
    )

    assert window_type == be.WINDOW_ROLLING
    assert start_dt == date(2026, 10, 15)
    assert end_dt == date(2026, 11, 14)


def test_window_for_table_full_history_registry_value_treated_as_rolling(monkeypatch):
    monkeypatch.setattr(be, "_earliest_business_date", lambda *_a, **_k: date(2026, 1, 5))
    monkeypatch.setattr(be, "_has_data_on_or_before_end", lambda *_a, **_k: True)

    start_dt, end_dt, window_type = be._window_for_table(
        spark=_DummySpark(),
        table_row={
            "fully_qualified_name": "learning_dev.s819534.sample_table",
            "business_date_column": "date",
            "baseline_window_type": "FULL_HISTORY",
            "baseline_history_start": "2026-05-01",
        },
        anchor_dt=date(2026, 11, 15),
    )

    assert window_type == be.WINDOW_ROLLING
    assert start_dt == date(2026, 10, 15)
    assert end_dt == date(2026, 11, 14)


def test_window_for_table_missing_registry_columns_defaults_rolling(monkeypatch):
    monkeypatch.setattr(be, "_earliest_business_date", lambda *_a, **_k: date(2026, 1, 1))
    monkeypatch.setattr(be, "_has_data_on_or_before_end", lambda *_a, **_k: True)

    start_dt, end_dt, window_type = be._window_for_table(
        spark=_DummySpark(),
        table_row={
            "fully_qualified_name": "learning_dev.s819534.sample_table",
            "business_date_column": "date",
        },
        anchor_dt=date(2026, 11, 15),
    )

    assert window_type == be.WINDOW_ROLLING
    assert start_dt == date(2026, 10, 15)
    assert end_dt == date(2026, 11, 14)
