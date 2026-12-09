from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from admin_ui.utils.check_detail_summary import summarize_check_detail


def test_volume_anomaly_summary_literal():
    detail = {
        "current_row_count": 24,
        "baseline_mean": 14.1,
        "baseline_min": 10,
        "baseline_max": 19,
        "direction": "lower",
    }
    out = summarize_check_detail("VOLUME_ANOMALY", "WARNING", detail)
    assert out.startswith("24 rows vs avg 14.1")


def test_duplicate_check_summary_literal():
    detail = {
        "rows": 24,
        "duplicate_rows": 0,
        "key_columns": ["id", "__START_AT"],
        "duplicate_examples": [],
    }
    out = summarize_check_detail("DUPLICATE_CHECK", "PASS", detail)
    assert out == "24 rows, 0 duplicates · key: id, __START_AT"


def test_cardinality_drift_summary_contains_reason():
    detail = {
        "current_distinct": 18,
        "baseline_mean": 24.7,
        "baseline_min": 22,
        "baseline_max": 27,
        "direction": "lower",
        "reason": "distinct count dropped after source change",
    }
    out = summarize_check_detail("CARDINALITY_DRIFT", "WARNING", detail)
    assert "distinct count dropped after source change" in out


def test_error_status_reason_message():
    detail = {"reason": "FAILED_QUERY", "message": "column not found"}
    out = summarize_check_detail("VOLUME_ANOMALY", "ERROR", detail)
    assert out == "FAILED_QUERY: column not found"


def test_partition_freshness_recent_arrival_summary():
    detail = {
        "reason": "DATA_STILL_ARRIVING",
        "minutes_since_latest_arrival": 18.4,
        "settle_minutes": 120,
    }
    out = summarize_check_detail("PARTITION_FRESHNESS", "WARNING", detail)
    assert "latest arrival" in out
    assert "settle window" in out


def test_invalid_or_empty_detail_returns_blank():
    assert summarize_check_detail("VOLUME_ANOMALY", "PASS", {}) == ""
    assert summarize_check_detail("VOLUME_ANOMALY", "PASS", "not-json") == ""


def test_grid_column_defs_have_only_details_column_for_check_detail():
    page_path = ROOT / "admin_ui" / "pages" / "validations_results.py"
    text = page_path.read_text()
    headers = [
        "Rule name", "Rule", "Rows checked", "Rows broken", "Empty rows", "Examples",
        "Ref table", "Pattern", "PSI", "Message",
    ]
    removed = {
        *headers
    }
    for header in removed:
        assert f'"headerName": "{header}"' not in text
    assert '"headerName": "Details"' in text
