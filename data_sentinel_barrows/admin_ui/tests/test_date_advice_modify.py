from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _init_dash():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )


def test_update_date_advice_returns_modify_payload_for_prefilled_table(monkeypatch):
    _init_dash()
    from admin_ui.pages import onboarding

    monkeypatch.setattr(onboarding, "ctx", SimpleNamespace(triggered_id="ob-catalog"))
    monkeypatch.setattr(
        onboarding,
        "load_date_columns",
        lambda *_args, **_kwargs: (
            [],
            None,
            {"fqn": "c.s.t", "recommended_column": "event_date", "pending": False, "request_id": "r1"},
        ),
    )
    monkeypatch.setattr(
        onboarding.date_advisor,
        "dropdown_options",
        lambda _advice: [{"label": "event_date", "value": "event_date"}],
    )

    advice, poll_disabled = onboarding.update_date_advice(
        "t",
        "c",
        "s",
        0,
        0,
        {"mode": "modify", "fqn": "c.s.t", "date_column": "__START_AT"},
        {},
    )

    assert poll_disabled is True
    assert advice != {}
    assert advice["modify"] is True
    assert advice["saved_column"] == "__START_AT"
    assert advice["recheck"] is False
    assert advice["options"] == [{"label": "event_date", "value": "event_date"}]


def test_update_date_advice_empty_table_returns_empty_advice(monkeypatch):
    _init_dash()
    from admin_ui.pages import onboarding

    monkeypatch.setattr(onboarding, "ctx", SimpleNamespace(triggered_id="ob-catalog"))

    advice, poll_disabled = onboarding.update_date_advice(
        "",
        "c",
        "s",
        0,
        0,
        {"mode": "modify", "fqn": "c.s.t", "date_column": "__START_AT"},
        {},
    )

    assert advice == {}
    assert poll_disabled is True


def test_date_advice_apply_logic_cases():
    js_test = ROOT / "admin_ui/tests/js/test_date_advice.js"
    node = shutil.which("node")
    if node:
        completed = subprocess.run(
            [node, str(js_test)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, (completed.stdout or "") + (completed.stderr or "")
        return

    # Fallback when Node is unavailable: Python port of dateAdvice.apply.
    sentinel = object()

    def apply(advice, selected, table, catalog, schema, previous, triggered):
        no_update = sentinel
        fqn = ".".join([catalog, schema, table])
        value_changed = "ob-date-col.value" in triggered
        state = dict(previous or {})
        had_fqn = isinstance(state.get("fqn"), str) and bool(state.get("fqn"))
        table_changed = had_fqn and state.get("fqn") != fqn
        if not had_fqn:
            state = {"fqn": fqn, "userChanged": False, "applied": selected}
        elif table_changed:
            state = {"fqn": fqn, "userChanged": False, "applied": selected}
        if value_changed and not table_changed and selected is not None and selected != state.get("applied"):
            state["userChanged"] = True
            state["applied"] = selected
        if not advice or advice.get("fqn") != fqn:
            if table_changed:
                state["applied"] = None
                state["optionsHash"] = None
                state["appliedRequestId"] = None
                return ([], None, state)
            return (no_update, no_update, state)
        if advice.get("pending"):
            return (no_update, no_update, state)
        state["requestId"] = advice.get("request_id")
        if state.get("appliedRequestId") == advice.get("request_id"):
            return (no_update, no_update, state)
        options = list(advice.get("options") or [])
        if advice.get("modify") and advice.get("saved_column"):
            if not any((o or {}).get("value") == advice["saved_column"] for o in options):
                options.append({"label": advice["saved_column"], "value": advice["saved_column"]})
        options_hash = str(options)
        options_update = no_update if state.get("optionsHash") == options_hash else options
        state["optionsHash"] = options_hash
        value = no_update
        if not advice.get("modify") and not state.get("userChanged"):
            pick = advice.get("recommended_column")
            if pick is not None and pick != selected:
                state["applied"] = pick
                value = pick
        if advice.get("modify") and selected is not None:
            state["applied"] = selected
        state["appliedRequestId"] = advice.get("request_id")
        return (options_update, value, state)

    out_a = apply({}, "__START_AT", "t", "c", "s", {}, [])
    assert out_a[0] is sentinel and out_a[1] is sentinel

    out_b = apply(
        {
            "fqn": "c.s.t",
            "request_id": "r2",
            "modify": True,
            "recheck": True,
            "saved_column": "__START_AT",
            "recommended_column": "event_date",
            "options": [{"label": "event_date", "value": "event_date"}],
        },
        "__START_AT",
        "t",
        "c",
        "s",
        out_a[2],
        [],
    )
    assert out_b[1] is sentinel

    out_c = apply(
        {
            "fqn": "c.s.t",
            "request_id": "r3",
            "modify": False,
            "recommended_column": "event_date",
            "options": [{"label": "event_date", "value": "event_date"}],
        },
        None,
        "t",
        "c",
        "s",
        {"fqn": "c.s.t", "userChanged": False, "applied": None},
        [],
    )
    assert out_c[1] == "event_date"

    out_d = apply({}, "event_date", "t2", "c", "s", {"fqn": "c.s.t", "userChanged": False, "applied": "event_date"}, [])
    assert out_d[0] == [] and out_d[1] is None
