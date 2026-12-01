import pathlib
import sys

ADMIN_UI_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ADMIN_UI_ROOT) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI_ROOT))

from components.date_column_rules import (  # noqa: E402
    suggest_date_column, build_date_stats_sql, evaluate_date_column,
)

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


def test_bronze_measurement_uses_arrival_time_because_date_keeps_filling_in():
    a = suggest_date_column("bronze_barrows_measurement", BRONZE_MEASUREMENT)
    assert a["recommended_column"] == "__START_AT"
    assert a["recommended_source"] == "rule"
    assert a["is_scd2"] is True and a["use_current_versions_only"] is False
    assert "team rule" not in a["explanation"].lower()          # the reason is shown to users as is


def test_bronze_campaign_and_placement_use_start_at():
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
    a = suggest_date_column("bronze_barrows_measurement", cols)         # no '__START_AT' column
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


def test_stats_sql_is_one_aggregate_and_quotes_the_column():
    sql = build_date_stats_sql("`c`.`s`.`t`", "we`ird")
    assert sql.count("SELECT") == 1 and "`we``ird`" in sql and "WHERE" not in sql
    assert "WHERE `__END_AT` IS NULL" in build_date_stats_sql("`c`.`s`.`t`", "date", True)


def test_good_date_column_is_justified_like_the_reference_screen():
    v = evaluate_date_column("end", {"total_rows": 1656, "valid_dates": 1656, "days": 59,
                                    "first_day": "2026-01-01", "last_day": "2026-11-27"})
    assert v["ok"] and v["headline"] == "end splits the data into days"
    assert v["detail"] == "1,656 rows fall on 59 different days (about 28.1 rows per day)."
    assert v["warnings"] == [] and "2026-11-27" in v["range"]


def test_bad_date_columns_get_specific_warnings():
    thin = evaluate_date_column("d", {"total_rows": 100, "valid_dates": 100, "days": 50})
    assert not thin["ok"] and any("rows per day" in w for w in thin["warnings"])
    few_days = evaluate_date_column("d", {"total_rows": 5000, "valid_dates": 5000, "days": 3})
    assert any("different days" in w for w in few_days["warnings"])
    unparsed = evaluate_date_column("d", {"total_rows": 1000, "valid_dates": 400, "days": 40})
    assert any("valid date" in w for w in unparsed["warnings"])
    end_at = evaluate_date_column("__END_AT", {"total_rows": 1000, "valid_dates": 1000, "days": 40})
    assert any("NULL for current rows" in w for w in end_at["warnings"])
    empty = evaluate_date_column("d", {})
    assert not empty["ok"] and empty["detail"] == "No valid dates found."
