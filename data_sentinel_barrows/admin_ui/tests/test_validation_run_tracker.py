from datetime import date, timedelta
from pathlib import Path
import importlib
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _FakeResponse:
    def __init__(self, payload, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _schema_is_up_to_date(monkeypatch):
    """These tests are about the page logic, not the live schema: report no missing columns."""
    import db.schema_check as schema_check

    snapshot = {"missing": {}, "available": {}, "details": []}
    monkeypatch.setattr(schema_check, "get_schema_snapshot", lambda *a, **k: snapshot)
    page = sys.modules.get("admin_ui.pages.validations_results")
    if page is not None:
        monkeypatch.setattr(page, "get_schema_snapshot", lambda *a, **k: snapshot, raising=False)


def _import_page():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )
    return importlib.import_module("admin_ui.pages.validations_results")


def _component_text(node):
    if node is None:
        return ""
    if isinstance(node, (str, int, float)):
        return str(node)
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        return " ".join(_component_text(ch) for ch in children)
    return _component_text(children)


def _find_component_by_id(node, target_id):
    if node is None:
        return None
    if getattr(node, "id", None) == target_id:
        return node
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            found = _find_component_by_id(child, target_id)
            if found is not None:
                return found
    elif children is not None:
        return _find_component_by_id(children, target_id)
    return None


def test_business_date_validation_rules():
    page = _import_page()
    today = date(2026, 11, 20)
    yesterday = today - timedelta(days=1)

    assert page.validate_run_business_date(yesterday.isoformat(), today=today) == yesterday

    with pytest.raises(ValueError, match="yesterday"):
        page.validate_run_business_date(today.isoformat(), today=today)

    with pytest.raises(ValueError, match="yesterday"):
        page.validate_run_business_date((today + timedelta(days=1)).isoformat(), today=today)


def test_duplicate_guard_attaches_existing_run(monkeypatch):
    page = _import_page()

    def fake_get(url, headers, params, timeout):
        assert url.endswith("/api/2.1/jobs/runs/list")
        assert params["active_only"] == "true"
        assert params["limit"] == 25
        return _FakeResponse(
            {
                "runs": [
                    {
                        "run_id": 999,
                        "job_parameters": {
                            "fqn": "learning_dev.s819534.sample_table",
                            "business_date": "2026-11-19",
                        },
                    }
                ],
                "has_more": False,
            }
        )

    monkeypatch.setattr(page.requests, "get", fake_get)

    duplicate = page.find_duplicate_active_run(
        host="https://example",
        token="token",
        job_id=101,
        fqn="learning_dev.s819534.sample_table",
        business_date="2026-11-19",
    )
    assert duplicate is not None
    assert duplicate["run_id"] == 999


def test_duplicate_guard_matches_all_table_active_run(monkeypatch):
    page = _import_page()

    def fake_get(url, headers, params, timeout):
        return _FakeResponse(
            {
                "runs": [
                    {
                        "run_id": 333,
                        "job_parameters": {
                            "fqn": "",
                            "business_date": "2026-11-19",
                        },
                    }
                ],
                "has_more": False,
            }
        )

    monkeypatch.setattr(page.requests, "get", fake_get)
    duplicate = page.find_duplicate_active_run(
        host="https://example",
        token="token",
        job_id=101,
        fqn="learning_dev.s819534.sample_table",
        business_date="2026-11-19",
    )
    assert duplicate is not None
    assert duplicate["run_id"] == 333


def test_duplicate_guard_surfaces_runs_list_error(monkeypatch):
    page = _import_page()

    def fake_get(url, headers, params, timeout):
        return _FakeResponse({}, status_code=400, text="limit must be <= 25")

    monkeypatch.setattr(page.requests, "get", fake_get)

    with pytest.raises(RuntimeError, match="limit must be <= 25"):
        page.find_duplicate_active_run(
            host="https://example",
            token="token",
            job_id=101,
            fqn="learning_dev.s819534.sample_table",
            business_date="2026-11-19",
        )


def test_stage_state_mapping_from_run_payload():
    page = _import_page()

    sample = [
        ("PENDING", "", "waiting"),
        ("RUNNING", "", "running"),
        ("TERMINATED", "SUCCESS", "done"),
        ("TERMINATED", "FAILED", "failed"),
        ("TERMINATED", "SKIPPED", "skipped"),
    ]
    for life_cycle, result_state, expected in sample:
        assert page.map_task_state(life_cycle, result_state) == expected


def test_validation_results_page_renders_in_dash_app():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")

    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )
    page = importlib.import_module("admin_ui.pages.validations_results")
    assert page.layout is not None

    tracker, disabled, alerts, cancel_style = page.render_run_tracker(None, 0)
    assert tracker is not None
    assert disabled is True
    assert alerts is None
    assert cancel_style == {"display": "none"}
    assert "Recent runs" in _component_text(page.layout)


def test_render_tracker_shows_alert_without_run_id():
    page = _import_page()
    tracker, disabled, alerts, cancel_style = page.render_run_tracker(
        {"alert": {"kind": "danger", "message": "Could not look up validation job"}},
        0,
    )
    assert tracker is not None
    assert disabled is True
    assert alerts is not None
    assert cancel_style == {"display": "none"}


def test_render_tracker_shows_plan_dates_failure(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://workspace")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")

    def fake_get(url, headers=None, params=None, timeout=None):
        del headers, timeout
        if url.endswith("/api/2.1/jobs/runs/get"):
            return _FakeResponse(
                {
                    "run_id": 321,
                    "state": {"life_cycle_state": "RUNNING"},
                    "tasks": [
                        {
                            "task_key": "plan_dates",
                            "run_id": 654,
                            "state": {
                                "life_cycle_state": "TERMINATED",
                                "result_state": "FAILED",
                                "state_message": "",
                            },
                        }
                    ],
                }
            )
        if url.endswith("/api/2.1/jobs/runs/get-output"):
            assert params and int(params.get("run_id")) == 654
            return _FakeResponse({"error": "UNRESOLVED_COLUMN is_superseded\nstack trace..."})
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(page.requests, "get", fake_get)

    content, disabled, alerts, cancel_style = page.render_run_tracker(
        {"run_id": 321, "job_id": 111, "fqn": "learning_dev.s819534.tbl", "mode": "range"},
        0,
    )
    text = _component_text(content)
    assert "Planning failed: UNRESOLVED_COLUMN is_superseded" in text
    assert "View job run" in text
    assert disabled is True
    assert alerts in (None, [])
    assert cancel_style == {"display": "none"}


def test_recent_runs_card_shows_scheduled_and_manual_rows(monkeypatch):
    page = _import_page()
    monkeypatch.setattr(
        page,
        "_load_recent_runs_page",
        lambda **_kwargs: (
            pd.DataFrame(
                [
                    {
                        "validation_run_id": "run-1",
                        "table_name": "campaign",
                        "business_date": "2026-11-10",
                        "run_type": "SCHEDULED",
                        "overall_status": "PASS",
                        "created_timestamp": "2026-11-11 00:01:00",
                        "validation_duration_seconds": 30,
                        "open_job_id": 11,
                        "open_job_run_id": 111,
                    },
                    {
                        "validation_run_id": "run-2",
                        "table_name": "placement",
                        "business_date": "2026-11-10",
                        "run_type": "MANUAL",
                        "overall_status": "WARNING",
                        "created_timestamp": "2026-11-11 00:02:00",
                        "validation_duration_seconds": 45,
                        "open_job_id": 12,
                        "open_job_run_id": 112,
                    },
                ]
            ),
            2,
        ),
    )
    monkeypatch.setattr(
        page,
        "_recent_runs_table_options",
        lambda: [{"label": "All tables", "value": "ALL"}],
    )
    content, _options, prev_disabled, next_disabled, page_label, poll_disabled = page.load_recent_runs_card(
        0, 0, 0, "ALL", "ALL", "ALL"
    )
    text = _component_text(content)
    assert "campaign" in text
    assert "placement" in text
    assert "Scheduled" in text
    assert "Manual" in text
    assert prev_disabled is True
    assert next_disabled is True
    assert page_label == "Showing 1-2 of 2"
    assert poll_disabled is True


def test_recent_runs_table_filter_narrows_list(monkeypatch):
    page = _import_page()

    def fake_load_recent_runs_page(**kwargs):
        assert kwargs["table_fqn"] == "learning_dev.s819534.bronze_barrows_campaign"
        return (
            pd.DataFrame(
                [
                    {
                        "validation_run_id": "run-1",
                        "table_name": "campaign",
                        "business_date": "2026-11-10",
                        "run_type": "SCHEDULED",
                        "overall_status": "PASS",
                        "created_timestamp": "2026-11-11 00:01:00",
                        "validation_duration_seconds": 30,
                        "open_job_id": 11,
                        "open_job_run_id": 111,
                    }
                ]
            ),
            1,
        )

    monkeypatch.setattr(page, "_load_recent_runs_page", fake_load_recent_runs_page)
    monkeypatch.setattr(
        page,
        "_recent_runs_table_options",
        lambda: [{"label": "All tables", "value": "ALL"}],
    )
    content, *_rest = page.load_recent_runs_card(
        0, 0, 0, "learning_dev.s819534.bronze_barrows_campaign", "ALL", "ALL"
    )
    text = _component_text(content)
    assert "campaign" in text
    assert "placement" not in text


def test_recent_runs_old_rows_without_job_ids_show_not_available(monkeypatch):
    page = _import_page()
    monkeypatch.setattr(
        page,
        "_load_recent_runs_page",
        lambda **_kwargs: (
            pd.DataFrame(
                [
                    {
                        "validation_run_id": "run-old",
                        "table_name": "campaign",
                        "business_date": "2026-11-10",
                        "run_type": "SCHEDULED",
                        "overall_status": "PASS",
                        "created_timestamp": "2026-11-11 00:01:00",
                        "validation_duration_seconds": 30,
                        "open_job_id": None,
                        "open_job_run_id": None,
                    }
                ]
            ),
            1,
        ),
    )
    monkeypatch.setattr(page, "_recent_runs_table_options", lambda: [{"label": "All tables", "value": "ALL"}])
    content, *_rest = page.load_recent_runs_card(0, 0, 0, "ALL", "ALL", "ALL")
    assert "Not available" in _component_text(content)


def test_recent_runs_shows_skipped_badge_and_reason(monkeypatch):
    page = _import_page()
    monkeypatch.setattr(
        page,
        "_load_recent_runs_page",
        lambda **_kwargs: (
            pd.DataFrame(
                [
                    {
                        "validation_run_id": "run-skip",
                        "table_name": "measurement",
                        "business_date": "2026-11-30",
                        "run_type": "SCHEDULED",
                        "overall_status": "SKIPPED",
                        "created_timestamp": "2026-12-01 14:31:00",
                        "validation_duration_seconds": 0,
                        "skipped_reason": "Skipped: 2026-11-27 to 2026-11-30 already validated",
                        "open_job_id": None,
                        "open_job_run_id": None,
                    }
                ]
            ),
            1,
        ),
    )
    monkeypatch.setattr(page, "_recent_runs_table_options", lambda: [{"label": "All tables", "value": "ALL"}])
    content, *_rest = page.load_recent_runs_card(0, 0, 0, "ALL", "ALL", "ALL")
    text = _component_text(content)
    assert "Skipped" in text
    assert "already validated" in text


def test_recent_runs_page_shows_five_rows(monkeypatch):
    page = _import_page()
    assert page.RECENT_RUNS_PAGE_SIZE == 5
    rows = []
    for i in range(5):
        rows.append(
            {
                "validation_run_id": f"run-{i+21}",
                "table_name": f"table_{i+21}",
                "business_date": "2026-11-10",
                "run_type": "SCHEDULED",
                "overall_status": "PASS",
                "created_timestamp": "2026-11-11 00:01:00",
                "validation_duration_seconds": 30,
                "open_job_id": 11,
                "open_job_run_id": 111,
            }
        )
    asked = {}
    monkeypatch.setattr(
        page,
        "_load_recent_runs_page",
        lambda **kwargs: asked.update(kwargs) or (pd.DataFrame(rows), 12),
    )
    monkeypatch.setattr(page, "_recent_runs_table_options", lambda: [{"label": "All tables", "value": "ALL"}])
    _content, _options, prev_disabled, next_disabled, page_label, _poll_disabled = page.load_recent_runs_card(
        1, 0, 0, "ALL", "ALL", "ALL"
    )
    assert asked["page"] == 1 and asked["page_size"] == 5
    assert prev_disabled is False
    assert next_disabled is False
    assert page_label == "Showing 6-10 of 12"


def test_trigger_badge_mapping():
    page = _import_page()
    badge = page._trigger_pill("SCHEDULE")
    assert getattr(badge, "children", "") == "Scheduled"


def test_check_type_label_mapping():
    page = _import_page()
    assert page._check_type_label("SCHEMA_DRIFT") == "Schema drift"
    assert page._check_type_label("DUPLICATE_CHECK") == "Duplicate check"
    assert page._check_type_label("PARTITION_FRESHNESS") == "Partition freshness"


def test_filters_show_active_tables_when_runs_are_empty(monkeypatch):
    page = _import_page()
    monkeypatch.setattr(
        page,
        "_load_active_table_options",
        lambda: [
            {"label": "learning_dev.s819534.bronze_barrows_campaign", "value": "learning_dev.s819534.bronze_barrows_campaign"},
            {"label": "learning_dev.s819534.bronze_barrows_placement", "value": "learning_dev.s819534.bronze_barrows_placement"},
        ],
    )
    monkeypatch.setattr(page, "execute_query", lambda *_args, **_kwargs: pd.DataFrame(columns=["table_name", "fully_qualified_name"]))

    run_table_opts = page.load_run_table_options(0)
    recent_opts = page._recent_runs_table_options()
    history_opts = page.load_validation_table_filter_options(0)

    assert [o["label"] for o in run_table_opts] == [
        "learning_dev.s819534.bronze_barrows_campaign",
        "learning_dev.s819534.bronze_barrows_placement",
    ]
    full = [
        "learning_dev.s819534.bronze_barrows_campaign",
        "learning_dev.s819534.bronze_barrows_placement",
    ]
    for opts in ([o for o in recent_opts if o["value"] != "ALL"], history_opts):
        # Short name shown; full name kept as value, hover text and search text.
        assert [o["value"] for o in opts] == full
        assert [o["label"] for o in opts] == ["bronze_barrows_campaign", "bronze_barrows_placement"]
        assert [o["title"] for o in opts] == full
        assert [o["search"] for o in opts] == full


def test_table_option_labels_fall_back_to_schema_when_names_collide():
    page = _import_page()
    opts = page._disambiguate_table_labels(
        [
            {"label": "All tables", "value": "ALL"},
            page._table_option("cat.a.events"),
            page._table_option("cat.b.events", inactive=True),
            page._table_option("cat.a.orders"),
        ]
    )
    assert [o["label"] for o in opts] == ["All tables", "a.events", "b.events (inactive)", "orders"]
    assert [o["value"] for o in opts] == ["ALL", "cat.a.events", "cat.b.events", "cat.a.orders"]


def test_run_date_limit_is_recomputed_on_page_load(monkeypatch):
    page = _import_page()
    from datetime import date
    monkeypatch.setattr(page, "_yesterday_ist", lambda: date(2026, 12, 1))
    assert page.refresh_run_date_limits(None) == ("2026-12-01", "2026-12-01")


def test_history_date_filter_uses_selected_date():
    page = _import_page()
    rows = pd.DataFrame(
        [
            {
                "validation_run_id": "run-1",
                "business_date": "2026-11-29",
                "table_name": "campaign",
                "fully_qualified_name": "learning_dev.s819534.campaign",
                "run_type": "MANUAL",
                "overall_status": "PASS",
                "total_checks_run": 1,
                "total_checks_passed": 1,
                "total_checks_warned": 0,
                "total_checks_critical": 0,
                "total_checks_errored": 0,
                "ai_enrichment_status": "COMPLETED",
                "alert_fired": "NO",
            },
            {
                "validation_run_id": "run-2",
                "business_date": "2026-11-30",
                "table_name": "campaign",
                "fully_qualified_name": "learning_dev.s819534.campaign",
                "run_type": "MANUAL",
                "overall_status": "PASS",
                "total_checks_run": 1,
                "total_checks_passed": 1,
                "total_checks_warned": 0,
                "total_checks_critical": 0,
                "total_checks_errored": 0,
                "ai_enrichment_status": "COMPLETED",
                "alert_fired": "NO",
            },
        ]
    )
    page.execute_query = lambda *_args, **_kwargs: rows.copy()
    out_rows, _note = page.load_validation_runs(0, 0, "ALL", None, "2026-11-30", "", False)
    assert len(out_rows) == 1
    assert out_rows[0]["business_date"].startswith("2026-11-30")


def test_recent_date_range_removed_from_layout_and_source():
    page = _import_page()
    source = Path(page.__file__).read_text(encoding="utf-8")
    assert "val-recent-date-range" not in source
    assert "val-recent-date-range" not in _component_text(page.layout)


def test_history_grid_empty_message_when_no_runs():
    page = _import_page()
    page.execute_query = lambda *_args, **_kwargs: pd.DataFrame()
    rows, note = page.load_validation_runs(0, 0, "ALL", None, None, "", False)
    assert rows == []
    assert note == "No validation runs yet for the selected filters."


def test_history_grid_empty_message_for_selected_filters_when_no_match():
    page = _import_page()
    page.execute_query = lambda *_args, **_kwargs: pd.DataFrame(
        [
            {
                "validation_run_id": "run-1",
                "business_date": "2026-11-09",
                "table_name": "bronze_barrows_campaign",
                "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
                "run_type": "MANUAL",
                "overall_status": "PASS",
                "total_checks_run": 1,
                "total_checks_passed": 1,
                "total_checks_warned": 0,
                "total_checks_critical": 0,
                "total_checks_errored": 0,
                "ai_enrichment_status": "COMPLETED",
                "alert_fired": "NO",
            }
        ]
    )
    rows, note = page.load_validation_runs(
        0,
        0,
        "ALL",
        "bronze_barrows_placement",
        "2026-11-10",
        "",
        False,
    )
    assert rows == []
    assert note == "No validation runs yet for the selected filters."


def test_history_grid_includes_reason_column():
    page = _import_page()
    source = Path(page.__file__).read_text(encoding="utf-8")
    assert '"field": "status_reason", "headerName": "Reason"' in source
    assert 'id="val-show-earlier-runs"' in source


def test_history_grid_marks_superseded_runs(monkeypatch):
    page = _import_page()
    monkeypatch.setattr(
        page,
        "execute_query",
        lambda *_args, **_kwargs: pd.DataFrame(
            [
                {
                    "validation_run_id": "run-1",
                    "business_date": "2026-11-29",
                    "table_name": "campaign",
                    "fully_qualified_name": "learning_dev.s819534.campaign",
                    "run_type": "MANUAL",
                    "overall_status": "PASS",
                    "total_checks_run": 1,
                    "total_checks_passed": 1,
                    "total_checks_warned": 0,
                    "total_checks_critical": 0,
                    "total_checks_errored": 0,
                    "ai_enrichment_status": "COMPLETED",
                    "status_reason": "",
                    "is_superseded": True,
                    "alert_fired": "NO",
                }
            ]
        ),
    )
    rows, _ = page.load_validation_runs(0, 0, "ALL", None, None, "", True)
    assert rows[0]["overall_status"] == "Replaced by a later run"


def test_clear_run_id_filter_has_only_static_inputs():
    page = _import_page()
    source = Path(page.__file__).read_text(encoding="utf-8")
    block_start = source.index("def clear_run_id_filter(")
    block_text = source[max(0, block_start - 700):block_start]
    assert 'Input("refresh-val-runs-btn", "n_clicks")' in block_text
    assert 'Input("val-status-filter", "value")' in block_text
    assert 'Input("val-table-filter", "value")' in block_text
    assert 'Input("val-date-filter", "date")' in block_text
    assert 'Input("val-run-filter-clear-btn", "n_clicks")' in block_text
    assert 'Input("view-validation-results-btn", "n_clicks")' not in block_text


def test_recent_runs_selected_table_empty_shows_next_scheduled(monkeypatch):
    page = _import_page()
    monkeypatch.setattr(page, "_load_recent_runs_page", lambda **_kwargs: (pd.DataFrame(), 0))
    monkeypatch.setattr(
        page,
        "_recent_runs_table_options",
        lambda: [
            {"label": "All tables", "value": "ALL"},
            {"label": "learning_dev.s819534.bronze_barrows_campaign", "value": "learning_dev.s819534.bronze_barrows_campaign"},
        ],
    )
    monkeypatch.setattr(
        page,
        "execute_query",
        lambda *_args, **_kwargs: pd.DataFrame(
            [
                {
                    "schedule_enabled": True,
                    "schedule_frequency": "DAILY",
                    "schedule_days": "[]",
                    "schedule_time": "14:30",
                    "schedule_timezone": "Asia/Kolkata",
                    "schedule_notify_on": "FAILURES_ONLY",
                    "validation_lag_days": 1,
                    "schedule_start_hour": "12:00",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        page,
        "schedule_next_runs",
        lambda *_args, **_kwargs: [page.datetime(2026, 12, 2, 14, 30, tzinfo=page.IST_ZONE)],
    )
    content, *_rest = page.load_recent_runs_card(
        0,
        0,
        0,
        "learning_dev.s819534.bronze_barrows_campaign",
        "ALL",
        "ALL",
    )
    text = _component_text(content)
    assert "No validation runs yet for learning_dev.s819534.bronze_barrows_campaign." in text
    assert "Next scheduled run: 02 Dec 2026, 2:30 PM." in text


def test_daily_auto_validation_schedule_label(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    page._SCHEDULE_LOOKUP_CACHE.update({"text": "", "expires_at": 0.0})

    def fake_get(url, headers, params, timeout):
        assert url.endswith("/api/2.1/jobs/list")
        assert params["name"] == "agent1-validation"
        return _FakeResponse(
            {
                "jobs": [
                    {
                        "job_id": 101,
                        "settings": {
                            "name": "agent1-validation",
                            "schedule": {
                                "quartz_cron_expression": "0 0 2 * * ?",
                                "timezone_id": "America/New_York",
                                "pause_status": "UNPAUSED",
                            },
                        },
                    }
                ]
            }
        )

    monkeypatch.setattr(page.requests, "get", fake_get)
    assert page._daily_auto_validation_text() == "Daily auto-validation: 02:00 ET (each table uses its own lag)."


def test_daily_auto_validation_schedule_paused(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    page._SCHEDULE_LOOKUP_CACHE.update({"text": "", "expires_at": 0.0})

    monkeypatch.setattr(
        page.requests,
        "get",
        lambda *_args, **_kwargs: _FakeResponse(
            {
                "jobs": [
                    {
                        "settings": {
                            "name": "agent1-validation",
                            "schedule": {"pause_status": "PAUSED"},
                        }
                    }
                ]
            }
        ),
    )
    assert page._daily_auto_validation_text() == "Daily auto-validation: paused"


def test_daily_auto_validation_schedule_not_setup(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    page._SCHEDULE_LOOKUP_CACHE.update({"text": "", "expires_at": 0.0})
    monkeypatch.setattr(page.requests, "get", lambda *_args, **_kwargs: _FakeResponse({"jobs": []}))
    assert page._daily_auto_validation_text() == "Daily auto-validation: not set up"


def test_history_series_merges_schema_names():
    page = _import_page()
    merged = page._merge_check_type_history_series(
        [
            {"business_date": "2026-11-28", "check_type": "SCHEMA_DRIFT", "count": 2},
            {"business_date": "2026-11-28", "check_type": "SCHEMA_CONFORMANCE", "count": 3},
            {"business_date": "2026-11-29", "check_type": "SCHEMA_DRIFT", "count": 1},
        ]
    )
    assert merged == [
        {"business_date": "2026-11-28", "check_type": "SCHEMA_CONFORMANCE", "count": 5},
        {"business_date": "2026-11-29", "check_type": "SCHEMA_CONFORMANCE", "count": 1},
    ]


def test_load_check_details_ai_panel_failed_state(monkeypatch):
    page = _import_page()
    row = {
        "validation_run_id": "run-1",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-11-10",
        "overall_status": "CRITICAL",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 4,
        "total_checks_passed": 2,
        "total_checks_warned": 0,
        "total_checks_critical": 2,
        "ai_enrichment_status": "FAILED",
    }

    monkeypatch.setattr(page, "_load_ai_failure_message", lambda _rid: "Model timeout")
    monkeypatch.setattr(
        page,
        "execute_query",
        lambda *_args, **_kwargs: pd.DataFrame(
            [
                {
                    "check_type": "CARDINALITY_DRIFT",
                    "check_level": "COLUMN",
                    "column_name": "partnerId",
                    "check_status": "CRITICAL",
                    "observed_value": 0,
                    "baseline_value": 10,
                    "threshold_warning": 20,
                    "threshold_critical": 40,
                    "check_detail": '{"reason":"X","message":"Y"}',
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                }
            ]
        ),
    )

    _header, _detail, ai_panel, _style, _store = page.load_check_details([row])
    panel_text = _component_text(ai_panel)
    assert "AI summary failed: Model timeout" in panel_text
    assert "Retry AI summary" in panel_text


@pytest.mark.parametrize("ai_status", ["PENDING", "RUNNING"])
def test_load_check_details_ai_panel_pending_running(ai_status, monkeypatch):
    page = _import_page()
    row = {
        "validation_run_id": "run-2",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-11-10",
        "overall_status": "CRITICAL",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 4,
        "total_checks_passed": 2,
        "total_checks_warned": 1,
        "total_checks_critical": 1,
        "ai_enrichment_status": ai_status,
    }
    monkeypatch.setattr(
        page,
        "execute_query",
        lambda *_args, **_kwargs: pd.DataFrame(
            [
                {
                    "check_type": "NULL_SPIKE",
                    "check_level": "COLUMN",
                    "column_name": "status",
                    "check_status": "WARNING",
                    "observed_value": 10,
                    "baseline_value": 2,
                    "threshold_warning": 5,
                    "threshold_critical": 10,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                }
            ]
        ),
    )
    _header, detail, ai_panel, _style, _store = page.load_check_details([row])
    assert detail is not None
    assert "AI summary is being generated…" in _component_text(ai_panel)


def test_load_check_details_ai_panel_skipped(monkeypatch):
    page = _import_page()
    row = {
        "validation_run_id": "run-3",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-11-10",
        "overall_status": "WARNING",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 4,
        "total_checks_passed": 3,
        "total_checks_warned": 1,
        "total_checks_critical": 0,
        "ai_enrichment_status": "SKIPPED",
    }
    monkeypatch.setattr(
        page,
        "execute_query",
        lambda *_args, **_kwargs: pd.DataFrame(
            [
                {
                    "check_type": "NULL_SPIKE",
                    "check_level": "COLUMN",
                    "column_name": "status",
                    "check_status": "WARNING",
                    "observed_value": 10,
                    "baseline_value": 2,
                    "threshold_warning": 5,
                    "threshold_critical": 10,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                }
            ]
        ),
    )
    _header, detail, ai_panel, _style, _store = page.load_check_details([row])
    assert detail is not None
    assert "No AI enrichment for this run." in _component_text(ai_panel)


def _registered_table(page, monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    monkeypatch.setattr(
        page, "execute_query",
        lambda *_a, **_k: pd.DataFrame([{"fully_qualified_name": "learning_dev.s819534.tbl"}]),
    )


def test_single_date_run_starts_the_validation_job(monkeypatch):
    page = _import_page()
    _registered_table(page, monkeypatch)
    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (777, "validation_job_id=777", None, ""))
    guards = {}
    monkeypatch.setattr(page, "_has_manual_run_for_table", lambda **kwargs: guards.update(kwargs) or False)
    posted = {}

    def fake_post(url, headers, json, timeout):
        posted["url"] = url
        posted["payload"] = json
        return _FakeResponse({"run_id": 5551})

    monkeypatch.setattr(page.requests, "post", fake_post)
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="single", business_date_value="2026-11-10",
        range_start="", range_end="", skip_validated=False,
    )
    assert result["job_id"] == 777 and result["run_id"] == 5551 and result["mode"] == "single"
    assert posted["url"].endswith("/api/2.1/jobs/run-now") and posted["payload"]["job_id"] == 777
    params = posted["payload"]["job_parameters"]
    assert params["fqn"] == "learning_dev.s819534.tbl"
    assert params == {
        "catalog": page.CATALOG, "schema": page.SCHEMA, "fqn": "learning_dev.s819534.tbl",
        "business_date": "2026-11-10", "run_type": "MANUAL", "trigger_source": "APP",
    }
    assert guards["job_ids"] == [777] and guards["fqn"] == "learning_dev.s819534.tbl"


def _range_page(monkeypatch, existing=frozenset()):
    page = _import_page()
    _registered_table(page, monkeypatch)
    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (777, "validation_job_id=777", None, ""))
    monkeypatch.setattr(page, "_has_manual_run_for_table", lambda **_kwargs: False)
    monkeypatch.setattr(page, "_has_active_app_run_for_table", lambda **_kwargs: False)
    monkeypatch.setattr(page, "_existing_success_dates_for_table", lambda fqn: set(existing))
    return page


def test_date_range_starts_one_validation_run_per_date(monkeypatch):
    page = _range_page(monkeypatch)
    posted = []
    ids = iter([6001, 6002, 6003])
    monkeypatch.setattr(
        page.requests, "post",
        lambda url, headers, json, timeout: posted.append(json) or _FakeResponse({"run_id": next(ids)}),
    )
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="range", business_date_value="",
        range_start="2026-11-01", range_end="2026-11-03", skip_validated=False,
    )
    assert [p["job_parameters"]["business_date"] for p in posted] == ["2026-11-01", "2026-11-02", "2026-11-03"]
    assert all(p["job_id"] == 777 and p["job_parameters"]["run_type"] == "RANGE" for p in posted)
    assert all(p["job_parameters"]["trigger_source"] == "APP" for p in posted)
    assert set(posted[0]["job_parameters"]) == {"catalog", "schema", "fqn", "business_date", "run_type", "trigger_source"}
    assert result["run_ids"] == [6001, 6002, 6003] and result["run_id"] == 6001
    assert result["dates"] == ["2026-11-01", "2026-11-02", "2026-11-03"] and result["mode"] == "range"


def test_date_range_skips_dates_already_validated_when_asked(monkeypatch):
    page = _range_page(monkeypatch, existing={"2026-11-02"})
    posted = []
    ids = iter([1, 2])
    monkeypatch.setattr(
        page.requests, "post",
        lambda url, headers, json, timeout: posted.append(json) or _FakeResponse({"run_id": next(ids)}),
    )
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="range", business_date_value="",
        range_start="2026-11-01", range_end="2026-11-03", skip_validated=True,
    )
    assert [p["job_parameters"]["business_date"] for p in posted] == ["2026-11-01", "2026-11-03"]
    assert result["dates"] == ["2026-11-01", "2026-11-03"] and "1 already validated" in result["alert"]["message"]


def test_date_range_with_every_date_already_validated_starts_nothing(monkeypatch):
    page = _range_page(monkeypatch, existing={"2026-11-01", "2026-11-02"})
    monkeypatch.setattr(page.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start a run")))
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="range", business_date_value="",
        range_start="2026-11-01", range_end="2026-11-02", skip_validated=True,
    )
    assert result["alert"]["message"] == "All dates already validated."


def test_date_range_reports_runs_it_could_not_start(monkeypatch):
    page = _range_page(monkeypatch)
    calls = {"n": 0}

    def fake_post(url, headers, json, timeout):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("quota exceeded")
        return _FakeResponse({"run_id": 6000 + calls["n"]})

    monkeypatch.setattr(page.requests, "post", fake_post)
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="range", business_date_value="",
        range_start="2026-11-01", range_end="2026-11-03", skip_validated=False,
    )
    assert result["run_ids"] == [6001] and result["dates"] == ["2026-11-01"]
    assert result["alert"]["kind"] == "warning" and "2026-11-02" in result["alert"]["message"]


def test_date_range_is_blocked_while_an_app_run_is_active(monkeypatch):
    page = _range_page(monkeypatch)
    monkeypatch.setattr(page, "_has_active_app_run_for_table", lambda **_kwargs: True)
    monkeypatch.setattr(page.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start a run")))
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="range", business_date_value="",
        range_start="2026-11-01", range_end="2026-11-02", skip_validated=False,
    )
    assert result["alert"]["kind"] == "warning" and "still running" in result["alert"]["message"]


def test_cancel_range_cancels_every_run(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    cancelled = []
    monkeypatch.setattr(
        page.requests, "post",
        lambda url, headers, json, timeout: cancelled.append(json["run_id"]) or _FakeResponse({}),
    )
    from types import SimpleNamespace
    monkeypatch.setattr(page, "ctx", SimpleNamespace(triggered_id="val-cancel-range-confirm-btn"))
    store = {"mode": "range", "run_id": 1, "run_ids": [1, 2, 3], "host": "https://example"}
    updated, is_open = page.confirm_cancel_range_run(1, 0, store)
    assert cancelled == [1, 2, 3] and is_open is False
    assert "3 of 3" in updated["alert"]["message"]


def _range_tracker_get(job_runs):
    def fake_get(url, headers=None, params=None, timeout=None):
        del headers, timeout
        if url.endswith("/api/2.1/jobs/runs/list"):
            return _FakeResponse({"runs": [
                {"run_id": rid, "start_time": 2_000 + rid, "state": state,
                 "job_parameters": [{"name": "fqn", "value": "learning_dev.s819534.tbl"},
                                    {"name": "business_date", "value": day}]}
                for rid, day, state in job_runs
            ]})
        if url.endswith("/api/2.1/jobs/runs/get"):
            rid = int(params["run_id"])
            _, _, state = next(r for r in job_runs if r[0] == rid)
            return _FakeResponse({"run_id": rid, "start_time": 2_000, "state": state, "tasks": []})
        raise AssertionError(f"Unexpected URL: {url}")
    return fake_get


def test_range_tracker_keeps_polling_until_every_date_has_finished(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://workspace")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (777, "x", None, ""))
    monkeypatch.setattr(page, "execute_query", lambda *a, **k: pd.DataFrame([{"overall_status": "PASS"}]))
    store = {"run_id": 11, "run_ids": [11, 12], "job_id": 777, "fqn": "learning_dev.s819534.tbl", "mode": "range",
             "dates": ["2026-11-01", "2026-11-02"], "range_start": "2026-11-01", "range_end": "2026-11-02"}
    done = {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}

    monkeypatch.setattr(page.requests, "get", _range_tracker_get(
        [(11, "2026-11-01", done), (12, "2026-11-02", {"life_cycle_state": "RUNNING"})]))
    _content, disabled, _alerts, cancel_style = page.render_run_tracker(store, 0)
    assert disabled is False and cancel_style == {"display": "inline-block"}

    monkeypatch.setattr(page.requests, "get", _range_tracker_get(
        [(11, "2026-11-01", done), (12, "2026-11-02", done)]))
    content, disabled, _alerts, cancel_style = page.render_run_tracker(store, 0)
    assert disabled is True and cancel_style == {"display": "none"}
    assert "Completed" in _component_text(content)


def test_start_validation_reports_a_missing_validation_job(monkeypatch):
    page = _import_page()
    _registered_table(page, monkeypatch)
    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (None, "Job not found: agent1-validation", None, ""))
    monkeypatch.setattr(page.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start a run")))
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="single", business_date_value="2026-11-10",
        range_start="", range_end="", skip_validated=False,
    )
    assert result["alert"]["kind"] == "danger" and "Job not found: agent1-validation" in result["alert"]["message"]


def test_manual_run_is_blocked_while_another_manual_run_is_active(monkeypatch):
    page = _import_page()
    _registered_table(page, monkeypatch)
    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (777, "validation_job_id=777", None, ""))
    monkeypatch.setattr(page, "_has_manual_run_for_table", lambda **_kwargs: True)
    monkeypatch.setattr(page.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not start a run")))
    result = page._start_validation_run(
        fqn="learning_dev.s819534.tbl", mode="single", business_date_value="2026-11-10",
        range_start="", range_end="", skip_validated=False,
    )
    assert result["alert"]["kind"] == "warning"


def test_load_check_details_ai_panel_completed(monkeypatch):
    page = _import_page()
    row = {
        "validation_run_id": "run-4",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-11-10",
        "overall_status": "CRITICAL",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 4,
        "total_checks_passed": 2,
        "total_checks_warned": 0,
        "total_checks_critical": 2,
        "ai_enrichment_status": "COMPLETED",
    }
    monkeypatch.setattr(
        page,
        "execute_query",
        lambda *_args, **_kwargs: pd.DataFrame(
            [
                {
                    "check_type": "CARDINALITY_DRIFT",
                    "check_level": "COLUMN",
                    "column_name": "partnerId",
                    "check_status": "CRITICAL",
                    "observed_value": 0,
                    "baseline_value": 10,
                    "threshold_warning": 20,
                    "threshold_critical": 40,
                    "check_detail": "{}",
                    "ai_summary": "Partner IDs dropped to zero.",
                    "ai_recommended_action": "Check ingestion source file.",
                    "ai_failure_category": "PIPELINE_ISSUE",
                    "ai_confidence_score": 0.95,
                }
            ]
        ),
    )
    _header, _detail, ai_panel, _style, _store = page.load_check_details([row])
    panel_text = _component_text(ai_panel)
    assert "Partner IDs dropped to zero." in panel_text
    assert "Check ingestion source file." in panel_text


def test_retry_ai_summary_triggers_run_now(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://example")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (123, "env:VALIDATION_JOB_ID", None, ""))

    seen = {}

    def fake_post(url, headers, json, timeout):
        seen["url"] = url
        seen["payload"] = json
        return _FakeResponse({"run_id": 998877})

    monkeypatch.setattr(page.requests, "post", fake_post)

    out = page.retry_ai_summary(
        1,
        {
            "validation_run_id": "run-99",
            "fully_qualified_name": "learning_dev.s819534.sample_table",
            "business_date": "2026-11-10",
        },
    )

    assert out["run_id"] == 998877
    assert out["job_id"] == 123
    assert seen["url"].endswith("/api/2.1/jobs/run-now")
    assert seen["payload"]["job_parameters"]["validation_run_id"] == "run-99"
    assert seen["payload"]["job_parameters"]["trigger_source"] == "MANUAL_AI_RETRY"


def test_load_check_details_baseline_period_uses_fallback_anchor(monkeypatch):
    page = _import_page()
    row = {
        "validation_run_id": "run-anchor",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-11-24",
        "overall_status": "WARNING",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 1,
        "total_checks_passed": 0,
        "total_checks_warned": 1,
        "total_checks_critical": 0,
        "ai_enrichment_status": "NOT_REQUIRED",
    }

    baseline_calls = {"count": 0}

    def fake_query(sql, params=None):
        if "WHERE validation_run_id = :validation_run_id" in sql:
            return pd.DataFrame([{
                "check_type": "VOLUME_ANOMALY",
                "check_level": "TABLE",
                "column_name": None,
                "check_status": "WARNING",
                "observed_value": 100.0,
                "baseline_value": 90.0,
                "threshold_warning": 10.0,
                "threshold_critical": 20.0,
                "baseline_date": None,
                "baseline_window_start": None,
                "baseline_window_end": None,
                "check_detail": "{}",
                "ai_summary": "",
                "ai_recommended_action": "",
                "ai_failure_category": "",
                "ai_confidence_score": None,
                "duration_sec": 1.0,
            }])
        if page.BASELINE_METRICS in sql:
            baseline_calls["count"] += 1
            return pd.DataFrame([{
                "column_name": "__table__",
                "check_type": "VOLUME_ANOMALY",
                "baseline_date": "2026-11-15",
                "baseline_window_start": "2026-10-15",
                "baseline_window_end": "2026-11-14",
                "baseline_mode": "AUTOMATIC",
                "computed_timestamp": "2026-11-15 01:00:00",
            }])
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(page, "execute_query", fake_query)
    _header, detail, _ai, _style, _store = page.load_check_details([row])
    grid = _find_component_by_id(detail, "val-check-detail-grid")
    assert grid is not None
    rows = getattr(grid, "rowData", [])
    assert rows and rows[0]["baseline_period"] == "15 Oct 2026 - 14 Nov 2026"
    assert baseline_calls["count"] == 1


def test_load_check_details_baseline_period_resolution_variants(monkeypatch):
    page = _import_page()
    row = {
        "validation_run_id": "run-variants",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-12-01",
        "overall_status": "WARNING",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 5,
        "total_checks_passed": 3,
        "total_checks_warned": 2,
        "total_checks_critical": 0,
        "ai_enrichment_status": "NOT_REQUIRED",
    }

    baseline_calls = {"count": 0}

    def fake_query(sql, params=None):
        if "WHERE validation_run_id = :validation_run_id" in sql:
            return pd.DataFrame([
                {
                    "check_type": "VOLUME_ANOMALY",
                    "check_level": "TABLE",
                    "column_name": None,
                    "check_status": "WARNING",
                    "observed_value": 100.0,
                    "baseline_value": 90.0,
                    "threshold_warning": 10.0,
                    "threshold_critical": 20.0,
                    "baseline_date": None,
                    "baseline_window_start": None,
                    "baseline_window_end": None,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                    "duration_sec": 1.0,
                },
                {
                    "check_type": "CARDINALITY_DRIFT",
                    "check_level": "COLUMN",
                    "column_name": "id",
                    "check_status": "WARNING",
                    "observed_value": 40.0,
                    "baseline_value": 42.0,
                    "threshold_warning": 10.0,
                    "threshold_critical": 20.0,
                    "baseline_date": None,
                    "baseline_window_start": None,
                    "baseline_window_end": None,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                    "duration_sec": 1.0,
                },
                {
                    "check_type": "DUPLICATE_CHECK",
                    "check_level": "TABLE",
                    "column_name": None,
                    "check_status": "PASS",
                    "observed_value": 0.0,
                    "baseline_value": None,
                    "threshold_warning": 0.0,
                    "threshold_critical": 0.0,
                    "baseline_date": None,
                    "baseline_window_start": None,
                    "baseline_window_end": None,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                    "duration_sec": 1.0,
                },
                {
                    "check_type": "NULL_SPIKE",
                    "check_level": "COLUMN",
                    "column_name": "missing_col",
                    "check_status": "WARNING",
                    "observed_value": 3.0,
                    "baseline_value": 1.0,
                    "threshold_warning": 2.0,
                    "threshold_critical": 5.0,
                    "baseline_date": None,
                    "baseline_window_start": None,
                    "baseline_window_end": None,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                    "duration_sec": 1.0,
                },
                {
                    "check_type": "VOLUME_ANOMALY",
                    "check_level": "TABLE",
                    "column_name": None,
                    "check_status": "WARNING",
                    "observed_value": 101.0,
                    "baseline_value": 90.0,
                    "threshold_warning": 10.0,
                    "threshold_critical": 20.0,
                    "baseline_date": "2026-11-15",
                    "baseline_window_start": None,
                    "baseline_window_end": None,
                    "check_detail": "{}",
                    "ai_summary": "",
                    "ai_recommended_action": "",
                    "ai_failure_category": "",
                    "ai_confidence_score": None,
                    "duration_sec": 1.0,
                },
            ])
        if page.BASELINE_METRICS in sql:
            baseline_calls["count"] += 1
            return pd.DataFrame([
                {
                    "column_name": "__table__",
                    "check_type": "VOLUME_ANOMALY",
                    "baseline_date": "2026-12-01",
                    "baseline_window_start": "2026-11-01",
                    "baseline_window_end": "2026-11-30",
                    "baseline_mode": "AUTOMATIC",
                    "computed_timestamp": "2026-12-01 01:00:00",
                },
                {
                    "column_name": "__table__",
                    "check_type": "VOLUME_ANOMALY",
                    "baseline_date": "2026-11-15",
                    "baseline_window_start": "2026-10-15",
                    "baseline_window_end": "2026-11-14",
                    "baseline_mode": "AUTOMATIC",
                    "computed_timestamp": "2026-11-15 01:00:00",
                },
                {
                    "column_name": "id",
                    "check_type": "CARDINALITY_DRIFT",
                    "baseline_date": "2026-12-01",
                    "baseline_window_start": "2026-11-01",
                    "baseline_window_end": "2026-11-30",
                    "baseline_mode": "AUTOMATIC",
                    "computed_timestamp": "2026-12-01 01:00:00",
                },
            ])
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(page, "execute_query", fake_query)
    _header, detail, _ai, _style, _store = page.load_check_details([row])
    grid = _find_component_by_id(detail, "val-check-detail-grid")
    assert grid is not None
    rows = getattr(grid, "rowData", [])
    by_type_column = {(r["check_type"], r["column_name"]): r for r in rows if not (r["check_type"] == "Volume anomaly" and r["column_name"] == "table-level")}

    volume_rows = [r for r in rows if r["check_type"] == "Volume anomaly" and r["column_name"] == "table-level"]
    assert len(volume_rows) == 2
    by_observed = {str(r["observed_value"]): r for r in volume_rows}
    assert by_observed["100"]["baseline_period"] == "01 Nov 2026 - 30 Nov 2026"
    assert by_observed["101"]["baseline_period"] == "15 Oct 2026 - 14 Nov 2026"
    assert by_type_column[("Cardinality Drift", "id")]["baseline_period"] == "01 Nov 2026 - 30 Nov 2026"
    assert by_type_column[("Duplicate check", "table-level")]["baseline_period"] == "Not used"
    assert by_type_column[("Null Spike", "missing_col")]["baseline_period"] == "Not recorded"

    assert baseline_calls["count"] == 1


def test_load_check_details_handles_missing_baseline_columns_with_schema_notice(monkeypatch):
    admin_ui_root = ROOT / "admin_ui"
    if str(admin_ui_root) not in sys.path:
        sys.path.insert(0, str(admin_ui_root))
    page = _import_page()
    row = {
        "validation_run_id": "run-missing-cols",
        "table_name": "bronze_barrows_campaign",
        "business_date": "2026-11-24",
        "overall_status": "WARNING",
        "alert_fired": "NO",
        "fully_qualified_name": "learning_dev.s819534.bronze_barrows_campaign",
        "total_checks_run": 1,
        "total_checks_passed": 0,
        "total_checks_warned": 1,
        "total_checks_critical": 0,
        "ai_enrichment_status": "NOT_REQUIRED",
    }

    monkeypatch.setattr(
        page,
        "get_schema_snapshot",
        lambda: {
            "missing": {
                "uc1_validation_results_b": ["baseline_date", "baseline_window_start", "baseline_window_end"]
            }
        },
    )

    def fake_query(sql, params=None):
        if "WHERE validation_run_id = :validation_run_id" in sql:
            assert "CAST(NULL AS DATE) AS baseline_date" in sql
            return pd.DataFrame([{
                "check_type": "VOLUME_ANOMALY",
                "check_level": "TABLE",
                "column_name": None,
                "check_status": "WARNING",
                "observed_value": 24.0,
                "baseline_value": 14.1,
                "threshold_warning": 10.0,
                "threshold_critical": 20.0,
                "baseline_date": None,
                "baseline_window_start": None,
                "baseline_window_end": None,
                "check_detail": '{"current_row_count":24,"baseline_mean":14.1,"baseline_min":10,"baseline_max":19,"direction":"lower"}',
                "ai_summary": "",
                "ai_recommended_action": "",
                "ai_failure_category": "",
                "ai_confidence_score": None,
                "duration_sec": 1.0,
            }])
        if page.BASELINE_METRICS in sql:
            return pd.DataFrame([{
                "column_name": "__table__",
                "check_type": "VOLUME_ANOMALY",
                "baseline_date": "2026-11-15",
                "baseline_window_start": "2026-10-15",
                "baseline_window_end": "2026-11-14",
                "baseline_mode": "AUTOMATIC",
                "computed_timestamp": "2026-11-15 01:00:00",
            }])
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(page, "execute_query", fake_query)
    _header, detail, _ai, _style, _store = page.load_check_details([row])
    text = _component_text(detail)
    assert "Database update needed: run migration/add_baseline_ref_to_validation_results.sql" in text
    grid = _find_component_by_id(detail, "val-check-detail-grid")
    assert grid is not None


def test_render_tracker_follows_a_single_date_worker_run(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://workspace")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")

    def fake_get(url, headers=None, params=None, timeout=None):
        del headers, timeout
        if url.endswith("/api/2.1/jobs/runs/get"):
            return _FakeResponse(
                {
                    "run_id": 5551,
                    "state": {"life_cycle_state": "RUNNING"},
                    "start_time": 1_000,
                    "tasks": [
                        {"task_key": "validate", "run_id": 2,
                         "state": {"life_cycle_state": "RUNNING"}, "start_time": 6_000},
                        {"task_key": "ai_summary", "run_id": 3, "state": {"life_cycle_state": "PENDING"}},
                    ],
                }
            )
        if url.endswith("/api/2.1/jobs/runs/get-output"):
            return _FakeResponse({"notebook_output": {"result": '{"action": "skipped", "baseline_date": "2026-11-15"}'}})
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(page.requests, "get", fake_get)
    content, disabled, _alerts, cancel_style = page.render_run_tracker(
        {"run_id": 5551, "job_id": 777, "fqn": "learning_dev.s819534.tbl", "mode": "single",
         "business_date": "2026-11-10", "dates": []},
        0,
    )
    text = _component_text(content)
    for label in (page.STAGE_KEY_TO_LABEL["validate"], page.STAGE_KEY_TO_LABEL["ai_summary"]):
        assert label in text
    assert "Baseline check" not in text and "Planning" not in text
    assert disabled is False
    assert cancel_style == {"display": "none"}


def test_render_tracker_shows_a_finished_single_date_worker_run(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_HOST", "https://workspace")
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")
    outputs = {
        1: '{"action": "computed", "baseline_date": "2026-11-15", "window_start": "2026-10-15", "window_end": "2026-11-14"}',
        2: '{"validation_run_id": "vr-1", "passed": 30, "warned": 1, "failed": 0, "total": 31, "critical_count": 0}',
        3: '{"summary": "ok"}',
    }

    def fake_get(url, headers=None, params=None, timeout=None):
        del headers, timeout
        if url.endswith("/api/2.1/jobs/runs/get"):
            task = lambda key, rid: {
                "task_key": key, "run_id": rid,
                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                "start_time": 1_000, "end_time": 61_000,
            }
            return _FakeResponse({
                "run_id": 5551, "start_time": 1_000, "end_time": 200_000,
                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                "tasks": [task("ensure_baseline", 1), task("validate", 2), task("ai_summary", 3)],
            })
        if url.endswith("/api/2.1/jobs/runs/get-output"):
            return _FakeResponse({"notebook_output": {"result": outputs[int(params["run_id"])]}})
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(page.requests, "get", fake_get)
    monkeypatch.setattr(page, "_load_ai_status", lambda *_a, **_k: "COMPLETED")
    content, disabled, _alerts, _cancel = page.render_run_tracker(
        {"run_id": 5551, "job_id": 777, "fqn": "learning_dev.s819534.tbl", "mode": "single",
         "business_date": "2026-11-10", "dates": []},
        0,
    )
    text = _component_text(content)
    assert "Succeeded" in text and "Passed: 30" in text and "Warnings: 1" in text
    assert "View results" in text
    assert disabled is True


def test_date_filter_sits_in_a_block_wrapper_below_its_label():
    page = _import_page()

    def find_parent(node, target_id, parent=None):
        if getattr(node, "id", None) == target_id:
            return parent
        children = getattr(node, "children", None)
        if children is None:
            return None
        for child in (children if isinstance(children, (list, tuple)) else [children]):
            found = find_parent(child, target_id, node)
            if found is not None:
                return found
        return None

    wrapper = find_parent(page.layout, "val-date-filter")
    assert wrapper.__class__.__name__ == "Div"  # not the Col: the picker is inline and would sit beside the label
