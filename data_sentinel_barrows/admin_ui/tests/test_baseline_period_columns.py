from datetime import date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.lib import baseline_engine


def test_automatic_window_period_for_2026_12_01():
    anchor_dt = baseline_engine.anchor_for(date(2026, 12, 1))
    start_dt, end_dt = baseline_engine.window_for(anchor_dt)
    assert start_dt == date(2026, 11, 1)
    assert end_dt == date(2026, 11, 30)


def test_automatic_window_period_for_2026_11_15():
    anchor_dt = baseline_engine.anchor_for(date(2026, 11, 15))
    start_dt, end_dt = baseline_engine.window_for(anchor_dt)
    assert start_dt == date(2026, 10, 15)
    assert end_dt == date(2026, 11, 14)


def test_custom_baseline_uses_registry_window_values_in_record():
    stats = {
        "mean_value": 1.0,
        "stddev_value": 0.0,
        "min_value": 1.0,
        "max_value": 1.0,
        "p25_value": 1.0,
        "p50_value": 1.0,
        "p75_value": 1.0,
        "p95_value": 1.0,
        "sample_count": 30,
    }
    record = baseline_engine.build_baseline_record(
        fqn="comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
        column_name="__table__",
        check_type="VOLUME_ANOMALY",
        metric_name="daily_row_count",
        stats=stats,
        window_days=30,
        baseline_date=date(2026, 12, 1),
        baseline_window_start=date(2026, 11, 1),
        baseline_window_end=date(2026, 11, 30),
        baseline_mode="CUSTOM",
        computed_by=baseline_engine.COMPUTED_BY_CUSTOM,
    )
    assert record["baseline_window_start"] == date(2026, 11, 1)
    assert record["baseline_window_end"] == date(2026, 11, 30)
    assert record["baseline_mode"] == "CUSTOM"


def test_engine_record_contains_baseline_period_columns():
    stats = {
        "mean_value": 2.0,
        "stddev_value": 0.1,
        "min_value": 1.0,
        "max_value": 3.0,
        "p25_value": 1.5,
        "p50_value": 2.0,
        "p75_value": 2.5,
        "p95_value": 2.9,
        "sample_count": 30,
    }
    record = baseline_engine.build_baseline_record(
        fqn="learning_dev.s819534.sample",
        column_name="id",
        check_type="CARDINALITY_DRIFT",
        metric_name="distinct_value_count",
        stats=stats,
        window_days=30,
        baseline_date=date(2026, 12, 1),
        baseline_window_start=date(2026, 11, 1),
        baseline_window_end=date(2026, 11, 30),
        baseline_mode="AUTOMATIC",
    )
    assert "baseline_window_start" in record
    assert "baseline_window_end" in record
    assert "baseline_mode" in record


def test_baseline_period_migration_backfills_custom_and_automatic():
    sql_path = ROOT / "migration" / "add_baseline_period_columns.sql"
    text = sql_path.read_text()
    assert "ADD COLUMNS" in text
    assert "baseline_window_start DATE" in text
    assert "baseline_window_end DATE" in text
    assert "baseline_mode STRING" in text
    assert "uc1_table_registry_b" in text
    assert "baseline_mode = 'CUSTOM'" in text
    assert "date_sub(baseline_date, baseline_window_days)" in text
    assert "date_sub(baseline_date, 1)" in text
