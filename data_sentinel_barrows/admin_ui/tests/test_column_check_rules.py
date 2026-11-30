import pathlib
import sys

import pytest

ADMIN_UI_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ADMIN_UI_ROOT) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI_ROOT))

from components import column_check_rules as r  # noqa: E402


CAT_PROFILE = {"non_null": 1000, "distinct": 6, "date_parse_ratio": 0.0}
TEXT_PROFILE = {"non_null": 1000, "distinct": 800, "date_parse_ratio": 0.0}
DATE_PROFILE = {"non_null": 1000, "distinct": 30, "date_parse_ratio": 0.99}


@pytest.mark.parametrize(
    "name,dtype,profile,kind",
    [
        ("_rescued_data", "STRING", None, r.KIND_SYSTEM),
        ("__START_AT", "STRING", None, r.KIND_SYSTEM_TS),
        ("__END_AT", "STRING", None, r.KIND_SYSTEM_TS),
        ("_commit_timestamp", "TIMESTAMP", None, r.KIND_SYSTEM_TS),
        ("_change_type", "STRING", None, r.KIND_SYSTEM),
        ("_commit_version", "BIGINT", None, r.KIND_SYSTEM),
        ("id", "BIGINT", None, r.KIND_ID),
        ("placementId", "STRING", None, r.KIND_ID),
        ("campaign_id", "STRING", None, r.KIND_ID),
        ("category_id", "INT", None, r.KIND_ID),
        ("start_date", "DATE", None, r.KIND_DATE),
        ("created", "TIMESTAMP", None, r.KIND_DATE),
        ("date", "STRING", DATE_PROFILE, r.KIND_DATE_STRING),
        ("created", "STRING", None, r.KIND_DATE_STRING),          # name hint, no profile
        ("start", "STRING", None, r.KIND_DATE_STRING),
        ("test", "BOOLEAN", None, r.KIND_BOOLEAN),
        ("spotPlays", "INT", None, r.KIND_NUMBER),
        ("budget", "DOUBLE", None, r.KIND_NUMBER),
        ("status", "STRING", CAT_PROFILE, r.KIND_CATEGORY),
        ("name", "STRING", TEXT_PROFILE, r.KIND_TEXT),
        ("name", "STRING", None, r.KIND_TEXT_OR_CAT),
        ("stores_requested", "INT", CAT_PROFILE, r.KIND_CATEGORY),
        ("media", "STRUCT<id:STRING>", None, r.KIND_COMPLEX),
        ("tickets", "ARRAY<INT>", None, r.KIND_COMPLEX),
    ],
)
def test_classification(name, dtype, profile, kind):
    assert r.classify_column(name, dtype, profile) == kind


def test_pure_system_columns_offer_no_checks():
    assert r.available_checks("_rescued_data", "STRING") == []
    assert r.available_checks("_change_type", "STRING") == []
    assert r.default_checks("_commit_version", "BIGINT") == []
    assert not r.enabled_by_default("_rescued_data", "STRING")


def test_scd2_timestamps_get_integrity_checks():
    assert r.available_checks("__START_AT", "STRING") == ["NULL_SPIKE", "DATE_VALIDITY"]
    assert r.available_checks("__END_AT", "STRING") == ["DATE_VALIDITY", "CROSS_COLUMN_CONSISTENCY"]
    assert r.available_checks("_commit_timestamp", "TIMESTAMP") == ["DATE_VALIDITY"]
    assert r.default_checks("__END_AT", "STRING") == r.available_checks("__END_AT", "STRING")
    assert r.enabled_by_default("__START_AT", "STRING")
    # a nested field that merely contains the name is a normal column
    assert r.classify_column("x.__start_at", "STRING") != r.KIND_SYSTEM_TS


def test_scd2_defaults_are_zero_tolerance_with_prefilled_rule():
    assert r.default_thresholds("__START_AT") == (0.0, 1.0)
    assert r.default_thresholds("budget") is None
    cols = ["id", "__START_AT", "__END_AT"]
    assert r.default_params("__END_AT", cols) == {
        "CROSS_COLUMN_CONSISTENCY": {"other_column": "__START_AT", "operator": ">="}}
    assert r.default_params("__END_AT", ["id"]) == {}
    assert r.default_params("id", cols) == {}
    # the prefilled rule must itself pass validation
    assert r.validate_check_params(
        "CROSS_COLUMN_CONSISTENCY", r.default_params("__END_AT", cols)["CROSS_COLUMN_CONSISTENCY"],
        own_column="__END_AT") is None


def test_numeric_id_has_no_range_or_format():
    checks = r.available_checks("id", "BIGINT")
    assert "NUMERIC_RANGE" not in checks and "FORMAT_PATTERN" not in checks
    assert "REFERENTIAL_INTEGRITY" in checks


def test_string_id_can_have_format_pattern():
    assert "FORMAT_PATTERN" in r.available_checks("campaign_id", "STRING")


def test_date_string_gets_date_validity_not_domain():
    checks = r.available_checks("date", "STRING", DATE_PROFILE)
    assert "DATE_VALIDITY" in checks
    assert "CATEGORICAL_DOMAIN" not in checks


def test_free_text_has_no_categorical_domain():
    checks = r.available_checks("name", "STRING", TEXT_PROFILE)
    assert "CATEGORICAL_DOMAIN" not in checks
    assert "FORMAT_PATTERN" in checks


def test_category_defaults():
    assert r.default_checks("status", "STRING", CAT_PROFILE) == [
        "NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT"]


def test_number_defaults_and_boolean_defaults():
    assert r.default_checks("uptime", "DOUBLE") == ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT"]
    assert r.available_checks("hasSensor", "BOOLEAN") == ["NULL_SPIKE", "DISTRIBUTION_DRIFT"]


def test_defaults_are_always_available():
    cases = [("id", "BIGINT"), ("date", "STRING"), ("budget", "DOUBLE"),
             ("test", "BOOLEAN"), ("created", "TIMESTAMP"), ("name", "STRING"),
             ("media", "STRUCT<a:INT>")]
    for name, dtype in cases:
        assert set(r.default_checks(name, dtype)) <= set(r.available_checks(name, dtype))


def test_every_check_has_label_and_help():
    for check in r.CHECK_LABELS:
        assert r.CHECK_HELP.get(check)
    for kind_checks in r._BASE_CHECKS.values():
        for check in kind_checks:
            assert check in r.CHECK_LABELS


def test_profile_sql_and_parse_roundtrip():
    cols = [{"name": "status", "dtype": "STRING"}, {"name": "reach", "dtype": "INT"},
            {"name": "budget", "dtype": "DOUBLE"}, {"name": "store.id", "dtype": "STRING"},
            {"name": "_rescued_data", "dtype": "STRING"}]
    cands = r.profile_candidates(cols)
    assert [c[0] for c in cands] == ["status", "reach"]      # no doubles, nested or system
    sql, aliases = r.build_profile_sql("`a`.`b`.`c`", cands)
    assert "try_to_timestamp(`status`)" in sql and "LIMIT" in sql
    assert aliases["reach"][2] is None                        # ints are not date-parsed
    row = {"nn_0": 100, "nd_0": 4, "dt_0": 0, "nn_1": 100, "nd_1": 90}
    parsed = r.parse_profile_row(row, aliases)
    assert parsed["status"] == {"non_null": 100, "distinct": 4, "date_parse_ratio": 0.0}
    assert parsed["reach"]["date_parse_ratio"] is None


def test_profile_sql_quotes_backticks():
    sql, _ = r.build_profile_sql("`a`.`b`.`c`", [("we`ird", "STRING")])
    assert "`we``ird`" in sql


def test_referential_integrity_param_validation():
    ok = {"ref_table": "comms_media_dev.exposure_data_asset.silver_barrows_campaign", "ref_column": "campaign_id"}
    assert r.validate_check_params("REFERENTIAL_INTEGRITY", ok) is None
    assert r.validate_check_params("REFERENTIAL_INTEGRITY", {"ref_table": "x"})
    assert r.validate_check_params("REFERENTIAL_INTEGRITY", {"ref_table": "a.b", "ref_column": "id"})
    assert r.validate_check_params(
        "REFERENTIAL_INTEGRITY", {"ref_table": "a.b.c; DROP TABLE x", "ref_column": "id"})


def test_cross_column_param_validation():
    assert r.validate_check_params(
        "CROSS_COLUMN_CONSISTENCY", {"other_column": "end_date", "operator": "<="}, own_column="start_date") is None
    assert r.validate_check_params("CROSS_COLUMN_CONSISTENCY", {"other_column": "end_date"})
    assert r.validate_check_params(
        "CROSS_COLUMN_CONSISTENCY", {"other_column": "start_date", "operator": "<="}, own_column="start_date")
    assert r.validate_check_params("CROSS_COLUMN_CONSISTENCY", {"other_column": "x", "operator": "~"})


def test_params_json_roundtrip():
    raw = r.params_to_json("CROSS_COLUMN_CONSISTENCY",
                           {"other_column": " end ", "operator": "<=", "junk": 1})
    assert r.params_from_json(raw) == {"other_column": "end", "operator": "<="}
    assert r.params_to_json("NULL_SPIKE", {"a": 1}) is None
    assert r.params_from_json(None) == {} and r.params_from_json("not json") == {}


def test_future_date_rule_and_date_name_hints():
    assert r.future_dates_not_allowed("created") and r.future_dates_not_allowed("media_updated")
    assert not r.future_dates_not_allowed("end_date")
    assert r.looks_like_date_name("start") and not r.looks_like_date_name("name")
