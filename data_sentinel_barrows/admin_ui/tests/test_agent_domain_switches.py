import json
from pathlib import Path

import pandas as pd

from common.agent_domains import latest_settings
from utils import agent_domain_state as ads


def _state():
    state = ads._empty_state()
    state.update(
        ready=True,
        domains=[
            {
                "domain_name": "barrows",
                "table_patterns": json.dumps(["comms_media_prd.exposure_data_asset.*barrows*"]),
                "is_active": True,
            },
            {
                "domain_name": "demo",
                "table_patterns": json.dumps(["learning_dev.s819534.*"]),
                "is_active": True,
            },
        ],
        settings=latest_settings(
            [
                {
                    "domain_name": "barrows",
                    "agent_key": "VALIDATION",
                    "is_enabled": False,
                    "changed_timestamp": "2026-12-08T10:00:00",
                }
            ]
        ),
        tables={
            "VALIDATION": [
                "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
                "learning_dev.s819534.uc1_raw_store_transactions",
            ],
            "RECONCILIATION": [
                "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
                "learning_dev.s819534.uc1_raw_store_transactions",
            ],
            "TRANSFORMATION_REVIEW": [],
            "KPI_ASSURANCE": [],
        },
    )
    return state


def test_filter_visible_isolated_by_named_agent():
    df = pd.DataFrame(
        {
            "fully_qualified_name": [
                "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
                "learning_dev.s819534.uc1_raw_store_transactions",
            ],
            "source_fully_qualified_name": [
                "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
                "learning_dev.s819534.uc1_raw_store_transactions",
            ],
        }
    )
    state = _state()

    validation_df = ads.filter_visible(df, "VALIDATION", state)
    recon_df = ads.filter_visible(df, "RECONCILIATION", state)

    assert list(validation_df["fully_qualified_name"]) == [
        "learning_dev.s819534.uc1_raw_store_transactions"
    ]
    assert list(recon_df["source_fully_qualified_name"]) == [
        "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
        "learning_dev.s819534.uc1_raw_store_transactions",
    ]


def test_filter_visible_leaves_aggregates_unchanged():
    df = pd.DataFrame({"check_status": ["PASS"], "cnt": [3]})
    filtered = ads.filter_visible(df, "VALIDATION", _state())
    assert filtered.to_dict("records") == [{"check_status": "PASS", "cnt": 3}]


def test_admin_emails_default_is_the_three_developers(monkeypatch):
    monkeypatch.delenv("DATA_SENTINEL_ADMINS", raising=False)
    assert ads.admin_emails() == ["s819534@8451.com", "t371193@8451.com", "r543435@8451.com"]
    assert ads.can_edit("s819534@8451.com") is True
    assert ads.can_edit("t371193@8451.com") is True
    assert ads.can_edit("r543435@8451.com") is True
    assert ads.can_edit("other@8451.com") is False
    assert ads.can_edit(None) is False


def test_query_for_filters_through_db_connection(monkeypatch):
    state = _state()
    monkeypatch.setattr(ads, "load_state", lambda force=False: state)

    df = pd.DataFrame(
        {
            "fully_qualified_name": [
                "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
                "learning_dev.s819534.uc1_raw_store_transactions",
            ]
        }
    )
    monkeypatch.setattr(ads._conn, "execute_query", lambda *args, **kwargs: df)

    execute_query = ads.query_for("VALIDATION")
    filtered = execute_query("select 1")
    assert list(filtered["fully_qualified_name"]) == [
        "learning_dev.s819534.uc1_raw_store_transactions"
    ]


def test_all_four_agent_notebooks_use_domain_switch_helper():
    root = Path(__file__).resolve().parents[2]
    notebooks = [
        root / "agent1/pipeline/02_validation_agent.ipynb",
        root / "agent2/pipeline/01_reconciliation_agent.ipynb",
        root / "agent3/pipeline/01_sql_review_agent.ipynb",
        root / "agent4/pipeline/02_kpi_validation_agent.ipynb",
    ]
    for path in notebooks:
        src = path.read_text()
        assert "apply_domain_switches" in src, f"Missing apply_domain_switches in {path.name}"
