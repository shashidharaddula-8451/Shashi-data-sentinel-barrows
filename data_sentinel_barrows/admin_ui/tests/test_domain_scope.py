"""The Viewing domain scopes the whole app; switched-off agents disappear; domains are edited with ticks."""
import json

import dash
import pandas as pd
import pytest

import app
from common.agent_domains import latest_settings, resolve_domain, validate_patterns
from db import connection
from utils import agent_domain_state as ads

B1 = "comms_media_prd.exposure_data_asset.bronze_barrows_campaign"
B2 = "comms_media_prd.exposure_data_asset.silver_barrows_campaign"
D1 = "learning_dev.s819534.uc1_raw_store_transactions"
WILD = "comms_media_prd.exposure_data_asset.*barrows*"
P = ads.PREFIX


def _state(off=(), domains=None):
    st = ads._empty_state()
    st.update(
        ready=True,
        domains=domains or [
            {"domain_name": "barrows", "description": "b", "table_patterns": json.dumps([WILD]), "is_active": True},
            {"domain_name": "demo", "description": "d", "table_patterns": json.dumps(["learning_dev.s819534.*"]),
             "is_active": True},
        ],
        settings=latest_settings([
            {"domain_name": d, "agent_key": a, "is_enabled": False, "changed_timestamp": "2026-12-09T10:00:00"}
            for d, a in off
        ]),
        tables={"VALIDATION": [B1, D1], "RECONCILIATION": [B1, D1], "TRANSFORMATION_REVIEW": [B2, D1],
                "KPI_ASSURANCE": [D1]},
    )
    return st


@pytest.fixture
def state(monkeypatch):
    s = _state(off=[("barrows", "KPI_ASSURANCE")])
    monkeypatch.setattr(ads, "load_state", lambda force=False: s)
    return s


def _viewing(domain):
    return app.server.test_request_context(headers={"Cookie": f"{ads.SCOPE_COOKIE}={domain}"})


# ── Viewing one domain scopes every query, counts included ────────────────────────────────

def test_barrows_scope_keeps_only_barrows_tables_even_in_counts(state):
    q = f"SELECT COUNT(*) AS n FROM {P}.uc1_validation_run_b WHERE business_date = :d"
    out = ads.scope_sql(q, {"d": "2026-12-07"}, scope="barrows")
    assert f"lower(fully_qualified_name) IN ('{B1}', '{B2}')" in out
    assert D1 not in out
    assert out.endswith("AS uc1_validation_run_b WHERE business_date = :d")


def test_other_domain_shows_only_its_own_tables(state):
    out = ads.scope_sql(f"SELECT * FROM {P}.uc3_review_results_b", scope="demo")
    assert f"lower(target_fully_qualified_name) IN ('{D1}')" in out and B1 not in out


def test_aliases_and_joins_are_kept(state):
    q = (f"SELECT r.x FROM {P}.uc1_validation_run_b r "
         f"JOIN {P}.uc1_validation_results_b AS res ON r.id = res.id LEFT JOIN {P}.uc1_table_registry_b t ON 1=1")
    out = ads.scope_sql(q, scope="barrows")
    assert ") AS r JOIN" in out and ") AS res ON r.id" in out and ") AS t ON 1=1" in out
    assert out.count("SELECT * FROM") == 3


def test_agent_switched_off_for_the_domain_shows_nothing(state):
    out = ads.scope_sql(f"SELECT SUM(total_kpis_critical) FROM {P}.uc4_kpi_validation_run_b", scope="barrows")
    assert "WHERE 1 = 0" in out


def test_all_domains_only_hides_switched_off_rows(state):
    q1 = f"SELECT * FROM {P}.uc1_validation_run_b"
    assert ads.scope_sql(q1, scope=ads.SCOPE_ALL) == q1  # validation is on everywhere
    out = ads.scope_sql(f"SELECT * FROM {P}.uc4_kpi_validation_run_b", scope=ads.SCOPE_ALL)
    assert f"NOT IN ('{B1}', '{B2}')" in out and D1 not in out


def test_lookups_of_one_named_table_and_other_tables_are_left_alone(state):
    q = f"SELECT 1 FROM {P}.uc3_transformation_registry_b WHERE target_fully_qualified_name = :t"
    assert ads.scope_sql(q, {"t": D1}, scope="barrows") == q  # duplicate checks must see everything
    q2 = f"SELECT * FROM {P}.uc0_domain_registry_b"
    assert ads.scope_sql(q2, scope="barrows") == q2
    with ads._unscoped():
        q3 = f"SELECT * FROM {P}.uc1_table_registry_b"
        assert ads.scope_sql(q3, scope="barrows") == q3


def test_scope_comes_from_the_viewing_cookie(state):
    with _viewing("barrows"):
        assert ads.current_scope() == "barrows"
    with _viewing("retired_or_unknown"):
        assert ads.current_scope() == ads.SCOPE_ALL
    assert ads.current_scope() == ads.SCOPE_ALL  # no request (startup threads)


def test_execute_query_runs_the_scoped_sql_and_falls_back_to_a_row_filter(state, monkeypatch):
    seen = []

    def fake_raw(query, params=None, conn=None):
        seen.append(query)
        if "SELECT * FROM" in query and len(seen) == 1:
            raise RuntimeError("warehouse rejected the rewrite")
        return pd.DataFrame({"fully_qualified_name": [B1, D1]})

    monkeypatch.setattr(connection, "_execute_query_raw", fake_raw)
    with _viewing("barrows"):
        df = connection.execute_query(f"SELECT fully_qualified_name FROM {P}.uc1_validation_run_b")
    assert "IN (" in seen[0] and "IN (" not in seen[1]
    assert df["fully_qualified_name"].tolist() == [B1]


# ── Disabled agents disappear from the app ─────────────────────────────────────────────────

def test_pages_of_a_switched_off_agent_show_a_notice(state):
    with _viewing("barrows"):
        notice, style = app.guard_agent_pages("/kpi-validation", 0)
        assert notice is not None and style == {"display": "none"}
        assert app.guard_agent_pages("/validation-results", 0) == (None, None)
        assert app.guard_agent_pages("/", 0) == (None, None)
    with _viewing("demo"):
        assert app.guard_agent_pages("/kpi-validation", 0) == (None, None)


def test_wizards_of_a_switched_off_agent_leave_the_menus(monkeypatch):
    s = _state(off=[("barrows", "TRANSFORMATION_REVIEW")])
    monkeypatch.setattr(ads, "load_state", lambda force=False: s)
    with _viewing("barrows"):
        side, top = app.rebuild_menus("barrows", 1)
    text = json.dumps([side, top], default=lambda o: o.to_plotly_json() if hasattr(o, "to_plotly_json") else str(o))
    assert "/transformation-onboarding" not in text and "/onboarding" in text
    assert ads.agent_for_path("/transformation-onboarding") == "TRANSFORMATION_REVIEW"


def _load_page_privately(monkeypatch, name):
    """Import a page module without registering its page or callbacks in the shared app."""
    import importlib.util
    from pathlib import Path
    monkeypatch.setattr(dash, "register_page", lambda *a, **k: None)
    monkeypatch.setattr(dash, "callback", lambda *a, **k: (lambda f: f))
    path = Path(__file__).resolve().parents[1] / "pages" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_private_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_ai_insights_leaves_hidden_agents_out(monkeypatch):
    mod = _load_page_privately(monkeypatch, "ai_insights")
    build_insights_prompt, build_summary_section = mod.build_insights_prompt, mod.build_summary_section
    gone = {"available": False, "hidden": True, "runs": [], "reviews": []}
    shown = {"available": False}
    text = json.dumps(build_summary_section("2026-12-07", shown, gone, shown, gone).to_plotly_json(),
                      default=lambda o: o.to_plotly_json() if hasattr(o, "to_plotly_json") else str(o))
    assert "Validation Agent" in text and "Transformation Agent" in text
    assert "Reconciliation Agent" not in text and "KPI Assurance Agent" not in text
    prompt = build_insights_prompt("2026-12-07", shown, gone, shown, gone)
    assert "SWITCHED OFF" in prompt


def _run_viewing_callback(side, cookie=None):
    import flask
    from dash._callback_context import context_value
    from dash._utils import AttributeDict
    resp = flask.Response()
    token = context_value.set(AttributeDict(
        triggered_inputs=[{"prop_id": "domain-scope-select-side.value", "value": side}], dash_response=resp))
    try:
        headers = {"Cookie": f"{ads.SCOPE_COOKIE}={cookie}"} if cookie else {}
        with app.server.test_request_context(headers=headers):
            out = app.remember_domain_scope(side, "ALL", "/status", "?date=2026-12-07")
    finally:
        context_value.reset(token)
    return out, resp.headers.get("Set-Cookie", "")


def test_changing_viewing_sets_the_cookie_and_reloads(state):
    (store, href), cookie = _run_viewing_callback("barrows")
    assert f"{ads.SCOPE_COOKIE}=barrows" in cookie
    assert store == "barrows" and href == "/status?date=2026-12-07"  # same page, reloaded


def test_redrawn_picker_with_the_current_domain_does_not_reload(state):
    out, cookie = _run_viewing_callback("barrows", cookie="barrows")
    assert out == (dash.no_update, dash.no_update) and cookie == ""


# ── Domain tables are picked with ticks ─────────────────────────────────────────────────────

def test_unticked_table_leaves_the_domain_even_if_the_pattern_matches():
    domains = [{"domain_name": "barrows", "table_patterns": [WILD, f"!{B2}"], "is_active": True}]
    assert resolve_domain(B1, domains) == "barrows"
    assert resolve_domain(B2, domains) is None
    assert validate_patterns([B1, f"!{B2}"]) is None
    assert validate_patterns([f"!{B2}"])  # only exclusions: rejected


def test_existing_domain_opens_with_its_tables_ticked(state):
    ticked, extra = ads.split_domain_patterns("barrows")
    assert ticked == [B1, B2] and extra == [WILD]


def test_saving_ticks_keeps_the_pattern_and_excludes_unticked_tables(state):
    assert ads.compose_patterns([B1], WILD) == [B1, WILD, f"!{B2}"]
    assert ads.compose_patterns([B1, D1], "") == [B1, D1]


def test_ticking_a_table_of_another_domain_moves_it(monkeypatch):
    s = _state(domains=[
        {"domain_name": "aaa", "description": "a", "table_patterns": json.dumps([D1, "learning_dev.s819534.other"]),
         "is_active": True},
        {"domain_name": "barrows", "description": "b", "table_patterns": json.dumps([WILD]), "is_active": True},
    ])
    monkeypatch.setattr(ads, "load_state", lambda force=False: s)
    saved = []

    def fake_save(name, desc, patterns, user=None, editing=None):
        saved.append((name, list(patterns)))
        for d in s["domains"]:
            if d["domain_name"] == name:
                d["table_patterns"] = json.dumps(list(patterns))
        return True, f"Domain '{name}' updated."

    monkeypatch.setattr(ads, "save_domain", fake_save)
    ok, msg = ads.save_domain_tables("barrows", "b", [B1, B2, D1], WILD, editing="barrows")
    assert ok, msg
    assert saved[0] == ("barrows", [B1, B2, D1, WILD])
    assert saved[1] == ("aaa", ["learning_dev.s819534.other", f"!{D1}"])
    assert resolve_domain(D1, s["domains"]) == "barrows"
    assert "Moved 1 from aaa" in msg


def test_nothing_ticked_is_rejected(state):
    ok, msg = ads.save_domain_tables("x", "", [], "", editing=None)
    assert not ok and "Tick at least one table" in msg
