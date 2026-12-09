"""The left and top menus rebuild from the agent switches and the chosen domain."""
import json

import app
from common.agent_domains import latest_settings
from utils import agent_domain_state as ads


def _state():
    st = ads._empty_state()
    b = "comms_media_prd.exposure_data_asset.bronze_barrows_campaign"
    d = "learning_dev.s819534.uc1_raw_store_transactions"
    st.update(
        ready=True,
        domains=[
            {"domain_name": "barrows", "table_patterns": json.dumps(["comms_media_prd.exposure_data_asset.*barrows*"]), "is_active": True},
            {"domain_name": "demo", "table_patterns": json.dumps(["learning_dev.s819534.*"]), "is_active": True},
        ],
        settings=latest_settings([
            {"domain_name": "barrows", "agent_key": a, "is_enabled": False, "changed_timestamp": "2026-12-08T10:00:00"}
            for a in ("RECONCILIATION", "KPI_ASSURANCE")
        ]),
        tables={"VALIDATION": [b, d], "RECONCILIATION": [b, d], "TRANSFORMATION_REVIEW": [b, d], "KPI_ASSURANCE": [d]},
    )
    return st


def _text(component):
    return json.dumps(component, default=lambda o: o.to_plotly_json() if hasattr(o, "to_plotly_json") else str(o))


def _viewing(domain):
    """A request carrying the Viewing cookie (the scope every query and menu uses)."""
    return app.server.test_request_context(headers={"Cookie": f"{ads.SCOPE_COOKIE}={domain}"})


def test_menus_show_only_agents_on_for_the_chosen_domain(monkeypatch):
    monkeypatch.setattr(ads, "load_state", lambda force=False: _state())
    with _viewing("barrows"):
        side, top = app.rebuild_menus("barrows", 1)
    for menu in (_text(side), _text(top)):
        assert "Validation Agent" in menu and "Transformation Agent" in menu
        assert "Reconciliation Agent" not in menu and "KPI Assurance Agent" not in menu
        assert "domain-scope-select" in menu  # picker shown because there are two domains


def test_all_domains_keeps_every_agent_that_is_on_somewhere(monkeypatch):
    monkeypatch.setattr(ads, "load_state", lambda force=False: _state())
    side, top = app.rebuild_menus("ALL", 1)
    for menu in (_text(side), _text(top)):
        assert "Reconciliation Agent" in menu and "KPI Assurance Agent" in menu


def test_menus_fail_open_when_state_cannot_be_read(monkeypatch):
    def boom(force=False):
        raise RuntimeError("no database")
    monkeypatch.setattr(ads, "load_state", boom)
    side, top = app.rebuild_menus("barrows", 0)
    for menu in (_text(side), _text(top)):
        assert "Reconciliation Agent" in menu and "KPI Assurance Agent" in menu


def test_unknown_saved_domain_falls_back_to_all(monkeypatch):
    monkeypatch.setattr(ads, "load_state", lambda force=False: _state())
    with _viewing("retired_domain"):
        side, _top = app.rebuild_menus("retired_domain", 0)
    assert "KPI Assurance Agent" in _text(side)
