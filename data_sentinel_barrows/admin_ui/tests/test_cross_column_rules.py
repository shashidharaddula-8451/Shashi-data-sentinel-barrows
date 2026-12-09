from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.cross_column_rules import suggest_rules, validate_rule


def _suggest(schema, sample_df):
    return suggest_rules(
        table_fqn="comms_media_prd.exposure_data_asset.sample_table",
        schema=schema,
        profile_sample_df=sample_df,
    )


def test_name_matching_pairs():
    schema = {
        "startDate": "TIMESTAMP",
        "endDate": "TIMESTAMP",
        "campaign_start": "DATE",
        "campaign_end": "DATE",
        "CreatedAt": "TIMESTAMP",
        "UpdatedAt": "TIMESTAMP",
        "stores.selected": "INT",
        "stores.requested": "INT",
        "min_price": "DOUBLE",
        "max_price": "DOUBLE",
        "__START_AT": "TIMESTAMP",
        "__END_AT": "TIMESTAMP",
        "id": "BIGINT",
        "campaignId": "STRING",
        "a.selected": "INT",
        "b.requested": "INT",
    }
    sample_df = pd.DataFrame(
        {
            "startDate": pd.date_range("2026-01-01", periods=30, freq="D"),
            "endDate": pd.date_range("2026-01-01", periods=30, freq="D"),
            "campaign_start": pd.date_range("2026-01-01", periods=30, freq="D"),
            "campaign_end": pd.date_range("2026-01-01", periods=30, freq="D"),
            "CreatedAt": pd.date_range("2026-01-01", periods=30, freq="D"),
            "UpdatedAt": pd.date_range("2026-01-01", periods=30, freq="D"),
            "stores.selected": [1] * 30,
            "stores.requested": [2] * 30,
            "min_price": [1.0] * 30,
            "max_price": [2.0] * 30,
            "__START_AT": pd.date_range("2026-01-01", periods=30, freq="D"),
            "__END_AT": pd.date_range("2026-01-01", periods=30, freq="D"),
            "id": list(range(30)),
            "campaignId": [f"c{i}" for i in range(30)],
            "a.selected": [1] * 30,
            "b.requested": [2] * 30,
        }
    )
    labels = {r["rule_label"] for r in _suggest(schema, sample_df)}
    assert "startDate is on or before endDate" in labels
    assert "campaign_start is on or before campaign_end" in labels
    assert "CreatedAt is on or before UpdatedAt" in labels
    assert "stores.selected is not more than stores.requested" in labels
    assert "min_price is not more than max_price" in labels
    assert not any("__START_AT" in label or "__END_AT" in label for label in labels)
    assert not any("campaignId" in label or "id " in label for label in labels)
    assert "a.selected is not more than b.requested" not in labels


def test_type_rules_and_try_to_timestamp():
    schema = {
        "start_str": "STRING",
        "end_str": "STRING",
        "reach": "INT",
        "event_date": "STRING",
        "impressions": "INT",
    }
    sample_df = pd.DataFrame(
        {
            "start_str": [f"2026-01-{i:02d}" for i in range(1, 31)],
            "end_str": [f"2026-01-{i:02d}" for i in range(1, 31)],
            "reach": [10] * 30,
            "event_date": [f"2026-01-{i:02d}" for i in range(1, 31)],
            "impressions": [20] * 30,
        }
    )
    rules = _suggest(schema, sample_df)
    date_rule = next(r for r in rules if r["left"] == "start_str" and r["right"] == "end_str")
    assert "try_to_timestamp" in date_rule["rule"]
    assert not any(r["left"] == "reach" and r["right"] == "event_date" for r in rules)


def test_sample_threshold_rules():
    schema = {"reach": "INT", "impressions": "INT"}

    sample_98 = pd.DataFrame({"reach": [1] * 98 + [3, 3], "impressions": [2] * 100})
    assert _suggest(schema, sample_98) == []

    sample_995 = pd.DataFrame({"reach": [1] * 199 + [3], "impressions": [2] * 200})
    labels = [r["rule_label"] for r in _suggest(schema, sample_995)]
    assert "reach is not more than impressions" in labels

    sample_small = pd.DataFrame({"reach": [1] * 19, "impressions": [2] * 19})
    assert _suggest(schema, sample_small) == []


def test_validate_rule_checks():
    ok, err = validate_rule("a <= b; drop table x", ["a", "b"], "c.s.t")
    assert not ok
    assert "unsafe" in err.lower() or "cannot include" in err.lower()

    ok, err = validate_rule("a <= (select 1)", ["a", "b"], "c.s.t")
    assert not ok
    assert "cannot include" in err.lower()

    ok, err = validate_rule("a <= unknown_col", ["a", "b"], "c.s.t")
    assert not ok
    assert "unknown column" in err.lower()

    ok, err = validate_rule(
        "`reach` <= `impressions`",
        ["reach", "impressions"],
        "c.s.t",
        explain_query_fn=lambda _q: None,
    )
    assert ok
    assert err == ""
