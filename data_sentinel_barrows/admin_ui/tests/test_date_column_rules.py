import pathlib
import sys

ADMIN_UI_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ADMIN_UI_ROOT) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI_ROOT))

from components.date_column_rules import suggest_date_column  # noqa: E402

BRONZE_MEASUREMENT = [
    {"name": "reachPercent", "dtype": "double"}, {"name": "updated", "dtype": "string"},
    {"name": "_rescued_data", "dtype": "string"}, {"name": "__START_AT", "dtype": "string"},
    {"name": "__END_AT", "dtype": "string"}, {"name": "id", "dtype": "bigint"},
    {"name": "date", "dtype": "string"}, {"name": "store", "dtype": "struct<id:string>"},
    {"name": "uptime", "dtype": "double"},
]
BRONZE_CAMPAIGN = [
    {"name": "id", "dtype": "string"}, {"name": "created", "dtype": "string"},
    {"name": "updated", "dtype": "string"}, {"name": "start", "dtype": "string"},
    {"name": "end", "dtype": "string"}, {"name": "budget", "dtype": "double"},
    {"name": "accounts", "dtype": "array<struct<id:string>>"},
    {"name": "__START_AT", "dtype": "string"}, {"name": "__END_AT", "dtype": "string"},
]
SILVER_MEASUREMENT = [
    {"name": "measurement_id", "dtype": "string"}, {"name": "measurement_date", "dtype": "date"},
    {"name": "updated", "dtype": "timestamp"}, {"name": "_commit_timestamp", "dtype": "timestamp"},
]
GOLD_PLACEMENT = [
    {"name": "placement_id", "dtype": "string"}, {"name": "start_date", "dtype": "date"},
    {"name": "end_date", "dtype": "date"}, {"name": "created", "dtype": "timestamp"},
    {"name": "updated", "dtype": "timestamp"},
]


def test_bronze_measurement_uses_date_by_team_rule():
    a = suggest_date_column("bronze_barrows_measurement", BRONZE_MEASUREMENT)
    assert a["recommended_column"] == "date"
    assert a["recommended_source"] == "rule"
    assert a["is_scd2"] is True and a["use_current_versions_only"] is True


def test_bronze_campaign_and_placement_use_start_at_by_team_rule():
    for table in ("bronze_barrows_campaign", "bronze_barrows_placement"):
        a = suggest_date_column(table, BRONZE_CAMPAIGN)
        assert a["recommended_column"] == "__START_AT", table
        assert a["recommended_source"] == "rule"
        assert a["use_current_versions_only"] is False     # arrival-based: keep all versions


def test_silver_measurement_rule_and_heuristic_fallback():
    a = suggest_date_column("silver_barrows_measurement", SILVER_MEASUREMENT)
    assert (a["recommended_column"], a["recommended_source"]) == ("measurement_date", "rule")
    b = suggest_date_column("gold_barrows_placement", GOLD_PLACEMENT)   # no team rule
    assert b["recommended_source"] == "heuristic"
    assert b["recommended_column"] == "start_date"


def test_rule_is_skipped_when_its_column_is_missing():
    cols = [{"name": "id", "dtype": "string"}, {"name": "updated_at", "dtype": "timestamp"}]
    a = suggest_date_column("bronze_barrows_measurement", cols)         # no 'date' column
    assert a["recommended_source"] == "heuristic" and a["recommended_column"] == "updated_at"


def test_no_date_like_column():
    a = suggest_date_column("some_table", [{"name": "id", "dtype": "bigint"}, {"name": "x", "dtype": "double"}])
    assert a["recommended_column"] is None and a["recommended_source"] == "none"
    assert [c["name"] for c in a["other_columns"]] == ["id", "x"]


def test_user_can_still_pick_any_column_and_complex_columns_are_excluded():
    a = suggest_date_column("bronze_barrows_measurement", BRONZE_MEASUREMENT)
    listed = {c["name"] for c in a["candidates"]} | {c["name"] for c in a["other_columns"]}
    assert "uptime" in listed and "id" in listed
    assert "store" not in listed                                         # struct is never a date


def test_end_at_is_never_preferred_by_heuristic():
    cols = [{"name": "__END_AT", "dtype": "string"}, {"name": "created", "dtype": "string"}]
    a = suggest_date_column("unknown_table", cols)
    assert a["recommended_column"] == "created"
    assert a["candidates"][-1]["name"] == "__END_AT"


def test_response_shape_matches_wizard_store():
    a = suggest_date_column("bronze_barrows_measurement", BRONZE_MEASUREMENT)
    for key in ("recommended_column", "recommended_source", "explanation", "candidates",
                "is_scd2", "use_current_versions_only", "suggested_validation_lag_days", "fast"):
        assert key in a
