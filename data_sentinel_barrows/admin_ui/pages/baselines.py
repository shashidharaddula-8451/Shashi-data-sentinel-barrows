# pages/baselines.py

import dash
from dash import dcc, html, Input, Output, State, callback
import dash_bootstrap_components as dbc
import dash_ag_grid as dag
import logging
from datetime import date, datetime
from config.settings import DATABRICKS_HOST
from db.connection import execute_query
from db.queries import (
    get_all_registered_tables,
    get_baseline_versions_for_table,
    get_baselines_for_table,
)
from components.alerts import (
    error_alert,
    info_alert,
    fmt_number,
    ag_grid_props,
)

logger = logging.getLogger(__name__)

dash.register_page(__name__, path="/baselines", name="Baselines")

layout = dbc.Container([

    html.H2("Baseline Metrics", className="mt-4 mb-2"),
    html.P(
        "View computed baseline statistics for registered tables. "
        "Baselines are computed by the baseline computation job and used "
        "by the validation agent to detect anomalies.",
        className="text-muted mb-4"
    ),

    html.Div(id="baselines-alert"),

    dbc.Card([
        dbc.CardHeader(html.H5("Select Table", className="mb-0")),
        dbc.CardBody([
            dbc.Row([
                dbc.Col([
                    dcc.Dropdown(
                        id="baseline-table-dropdown",
                        placeholder="Select a registered table...",
                        clearable=False
                    )
                ], md=8),
                dbc.Col([
                    dbc.Button(
                        "Load Baselines",
                        id="load-baselines-btn",
                        color="primary",
                        className="w-100"
                    )
                ], md=4)
            ])
        ])
    ], className="mb-4"),

    dcc.Store(id="baseline-versions-store"),

    dbc.Card([
        dbc.CardHeader(html.H5("Baseline Versions", className="mb-0")),
        dbc.CardBody([
            html.Small(
                "Every baseline that is computed is kept as a version, whether it was started manually, "
                "with custom dates or by the 1st/15th schedule. Only the NEWEST one is Active and used by "
                "validation: when a new baseline is computed it becomes active immediately and the previous "
                "one becomes Inactive. Click a version to see the values it holds.",
                className="text-muted d-block mb-2",
            ),
            html.Div(id="baseline-versions-container"),
        ])
    ], className="mb-4"),

    dbc.Card([
        dbc.CardHeader(html.H5("Baseline Metrics", className="mb-0")),
        dbc.CardBody([
            html.Div(id="baseline-selected-caption", className="mb-2"),
            dcc.Loading(
                id    = "baselines-loading",
                type  = "circle",
                color = "#00c851",
                children = html.Div(id="baselines-table-container")
            )
        ])
    ])

], fluid=True)


@callback(
    Output("baseline-table-dropdown", "options"),
    Input("baseline-table-dropdown", "id")
)
def load_baseline_table_options(_):
    try:
        df = execute_query(get_all_registered_tables())
        active = df[df["is_active"] == True]
        return [
            {"label": r["fully_qualified_name"], "value": r["fully_qualified_name"]}
            for _, r in active.iterrows()
        ]
    except Exception as e:
        logger.error(f"Failed to load table options: {str(e)}")
        return []


# ── Version history ────────────────────────────────────────────────────────

USABLE_STATUSES = ("VALID", "INSUFFICIENT_DATA")
STRUCTURAL_PREFIXES = ("schema_col:", "domain_value:", "format_sig:")   # rows that are values, not numbers


def _as_date(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()[:10]
    if not text or text in ("None", "nan", "NaT", "—"):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _num(value):
    try:
        number = float(value)
        return None if number != number else number          # NaN
    except (TypeError, ValueError):
        return None


def _version_sort_key(version: dict):
    """Newest first = most recently computed (ties: later effective date)."""
    return (str(version.get("computed_timestamp") or ""), _as_date(version.get("effective_date")) or date.min)


def derive_version_states(versions: list) -> list:
    """
    ONE baseline is active per table: the newest version that finished computing and has usable
    (VALID / INSUFFICIENT_DATA) metrics. Computing a new baseline makes it active immediately and every
    older version inactive. The run mode (manual / custom / scheduled), the window dates and the
    business date play no part. Mirrors resolve_baseline_version in 02_validation_agent.

    Returns the versions newest first with: state (Active | Inactive), state_note,
    active_from / active_until (computed time of this version / of the one that replaced it).
    """
    ordered = sorted((dict(v) for v in versions), key=_version_sort_key, reverse=True)

    def usable(v):
        return int(v.get("valid_rows") or 0) + int(v.get("insufficient_rows") or 0) > 0

    usable_newest_first = [v for v in ordered if usable(v)]
    active_id = usable_newest_first[0]["baseline_version_id"] if usable_newest_first else None
    for v in ordered:
        v["active_from"] = str(v.get("computed_timestamp") or "")[:19].replace("T", " ") or "—"
        v["active_until"] = "—"
        if v["baseline_version_id"] == active_id:
            v["state"], v["state_note"], v["active_until"] = "Active", "used by validation", "now"
        elif not usable(v):
            v["state"], v["state_note"], v["active_from"] = "Inactive", "never active: no usable metrics", "—"
        else:
            replaced_by = next(n for n in reversed(usable_newest_first)            # the next newer usable one
                               if _version_sort_key(n) > _version_sort_key(v))
            v["state"] = "Inactive"
            v["state_note"] = f"replaced by {str(replaced_by['baseline_version_id'])[:8]}"
            v["active_until"] = str(replaced_by.get("computed_timestamp") or "")[:19].replace("T", " ") or "—"
            v["replaced_by"] = str(replaced_by["baseline_version_id"])
    return ordered


def compare_with_previous(selected_rows: list, previous_rows: list):
    """
    Adds `prev_mean` and `change` to each metric row of the selected version.
    Numeric metrics: % change of the mean. Value rows (schema columns, allowed values, value
    shapes): new / same. Returns (rows, number of metrics that exist only in the previous version).
    """
    prev = {(r["column_name"], r["check_type"], r["metric_name"]): r for r in (previous_rows or [])}
    out, seen = [], set()
    for r in selected_rows:
        row = dict(r)
        key = (r["column_name"], r["check_type"], r["metric_name"])
        seen.add(key)
        row["prev_mean"], row["change"] = "—", "—"
        if previous_rows:
            old = prev.get(key)
            if str(r["metric_name"]).startswith(STRUCTURAL_PREFIXES):
                row["change"] = "same" if old else "new"
            elif old is None:
                row["change"] = "new"
            else:
                # use the raw numbers: the displayed ones are rounded (0.0977 shows as 0.10)
                new_raw = r["mean_raw"] if r.get("mean_raw") is not None else r.get("mean_value")
                old_raw = old["mean_raw"] if old.get("mean_raw") is not None else old.get("mean_value")
                row["prev_mean"] = fmt_number(old_raw)
                new_mean, old_mean = _num(new_raw), _num(old_raw)
                if new_mean is not None and old_mean is not None:
                    if old_mean == 0:
                        row["change"] = "0.0%" if new_mean == 0 else "n/a (was 0)"
                    else:
                        row["change"] = f"{(new_mean - old_mean) / abs(old_mean) * 100:+.1f}%"
        out.append(row)
    only_previous = len([k for k in prev if k not in seen])
    return out, only_previous


def _run_link(run_id) -> str:
    host = (DATABRICKS_HOST or "").strip().rstrip("/")
    if not run_id or str(run_id) in ("None", "nan") or not host:
        return str(run_id) if run_id and str(run_id) not in ("None", "nan") else "—"
    if not host.startswith("http"):
        host = "https://" + host
    return f"[{run_id}]({host}/jobs/runs/{run_id})"


def _version_grid_rows(states: list) -> list:
    rows = []
    for v in states:
        insufficient, total = int(v.get("insufficient_rows") or 0), int(v.get("metric_rows") or 0)
        rows.append({
            "state"        : v["state"],
            "state_note"   : v["state_note"],
            "version"      : str(v["baseline_version_id"])[:8],
            "version_id"   : str(v["baseline_version_id"]),
            "window_start" : str(_as_date(v.get("window_start")) or "—"),
            "window_end"   : str(_as_date(v.get("window_end")) or "—"),
            "window_days"  : str(v.get("window_days") if v.get("window_days") is not None else "—"),
            "run_mode"     : str(v.get("run_mode") or "—"),
            "active_from"  : v["active_from"],
            "active_until" : v["active_until"],
            "checks"       : int(v.get("checks") or 0),
            "metric_rows"  : total,
            "data_quality" : (f"{insufficient} of {total} metrics need more data"
                              if insufficient else "all metrics sufficient"),
            "job_run"      : _run_link(v.get("job_run_id")),
        })
    return rows


@callback(
    Output("baselines-alert", "children"),
    Output("baseline-versions-container", "children"),
    Output("baseline-versions-store", "data"),
    Input("load-baselines-btn", "n_clicks"),
    State("baseline-table-dropdown", "value"),
    prevent_initial_call=True
)
def load_versions(n_clicks, fqn):
    if not fqn:
        return error_alert("Please select a table."), [], None
    try:
        df = execute_query(*get_baseline_versions_for_table(fqn))
        if df.empty:
            return "", info_alert(
                "No baseline versions found for this table. "
                "Run the baseline computation job to generate one."
            ), None

        states = derive_version_states(df.to_dict("records"))
        rows = _version_grid_rows(states)
        active = next((r for r in rows if r["state"] == "Active"), None)

        grid = dag.AgGrid(
            **ag_grid_props(
                grid_id="baseline-versions-grid",
                row_data=rows,
                col_defs=[
                    {"field": "state",        "headerName": "State", "minWidth": 110, "tooltipField": "state_note",
                     "cellStyle": {"function": """
                         function(params) {
                             var v = params.value || '';
                             if (v === 'Active') return {color: '#00c851', fontWeight: '700'};
                             return {color: '#9a9a9a'};
                         }
                     """}},
                    {"field": "version",      "headerName": "Version",      "width": 110, "tooltipField": "version_id"},
                    {"field": "window_start", "headerName": "Window Start", "width": 125},
                    {"field": "window_end",   "headerName": "Window End",   "width": 125},
                    {"field": "window_days",  "headerName": "Days",         "width": 80},
                    {"field": "run_mode",     "headerName": "Run Mode",     "width": 115},
                    {"field": "active_from",  "headerName": "Active From",  "minWidth": 170},
                    {"field": "active_until", "headerName": "Active Until", "minWidth": 170},
                    {"field": "checks",       "headerName": "Checks",       "width": 90},
                    {"field": "metric_rows",  "headerName": "Metrics",      "width": 95},
                    {"field": "data_quality", "headerName": "Data Quality", "minWidth": 230},
                    {"field": "job_run",      "headerName": "Job Run",      "minWidth": 170, "cellRenderer": "markdown"},
                ],
                page_size=10,
                selection="single",
            )
        )
        inactive = len([r for r in rows if r["state"] == "Inactive"])
        note = html.Div([
            html.Div([html.Strong("Validation uses: "),
                      (f"version {active['version']} ({active['run_mode']}, window {active['window_start']} to "
                       f"{active['window_end']}, computed {active['active_from']})" if active else
                       "no version yet, so validation would report NO_BASELINE")]),
            html.Div(f"{inactive} older version(s) are inactive: kept for history, not used by validation.",
                     className="text-muted", style={"fontSize": "12px"}) if inactive else html.Div(),
        ], className="mt-2")
        store = {"fqn": fqn,
                 "active_version_id": active["version_id"] if active else None,
                 "ordered_version_ids": [r["version_id"] for r in rows],
                 "states": {r["version_id"]: r["state"] for r in rows},
                 "windows": {r["version_id"]: f"{r['window_start']} to {r['window_end']}" for r in rows}}
        return "", html.Div([grid, note]), store
    except Exception as e:
        logger.error(f"Failed to load baseline versions: {str(e)}")
        return error_alert(f"Failed to load baseline versions: {str(e)}"), [], None


# ── Metrics of the selected version (default: the active one) ──────────────

def _metric_rows(df) -> list:
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "baseline_version_id": str(r.get("baseline_version_id", "") or "—"),
            "column_name"       : str(r.get("column_name", "") or "—"),
            "check_type"        : str(r.get("check_type", "") or "—"),
            "metric_name"       : str(r.get("metric_name", "") or "—"),
            "baseline_date"     : str(r.get("baseline_date", "") or "—"),
            "baseline_window_days": str(r.get("baseline_window_days", "") or "—"),
            "window_start"      : str(r.get("window_start", "") or "—"),
            "window_end"        : str(r.get("window_end", "") or "—"),
            "effective_date"    : str(r.get("effective_date", "") or "—"),
            "run_mode"          : str(r.get("run_mode", "") or "—"),
            "mean_raw"          : r.get("mean_value"),
            "mean_value"        : fmt_number(r.get("mean_value")),
            "stddev_value"      : fmt_number(r.get("stddev_value")),
            "min_value"         : fmt_number(r.get("min_value")),
            "max_value"         : fmt_number(r.get("max_value")),
            "p25_value"         : fmt_number(r.get("p25_value")),
            "p50_value"         : fmt_number(r.get("p50_value")),
            "p75_value"         : fmt_number(r.get("p75_value")),
            "p95_value"         : fmt_number(r.get("p95_value")),
            "sample_count"      : str(r.get("sample_count", "") or "—"),
            "is_sufficient_data": str(r.get("is_sufficient_data", "") or "—"),
            "baseline_status"   : str(r.get("baseline_status", "") or ""),
            "computed_by"       : str(r.get("computed_by", "") or "—"),
        })
    return rows


@callback(
    Output("baseline-selected-caption", "children"),
    Output("baselines-table-container", "children"),
    Input("baseline-versions-grid", "selectedRows"),
    Input("baseline-versions-store", "data"),
    prevent_initial_call=True
)
def show_version_metrics(selected_rows, store):
    if not store:
        return "", []
    try:
        fqn = store["fqn"]
        version_id = (selected_rows[0].get("version_id") if selected_rows else None) \
            or store.get("active_version_id") or (store["ordered_version_ids"] or [None])[0]
        if not version_id:
            return "", []

        df = execute_query(*get_baselines_for_table(fqn)).dropna(how="all")
        selected_df = df[df["baseline_version_id"] == version_id]
        order = store["ordered_version_ids"]
        previous_id = order[order.index(version_id) + 1] if version_id in order and order.index(version_id) + 1 < len(order) else None
        previous_rows = _metric_rows(df[df["baseline_version_id"] == previous_id]) if previous_id else []
        rows, only_previous = compare_with_previous(_metric_rows(selected_df), previous_rows)
        for r in rows:
            r.pop("mean_raw", None)

        state = store["states"].get(version_id, "")
        caption = html.Div([
            html.Strong(f"Version {version_id[:8]} · {state}"),
            html.Span(f"  ·  window {store['windows'].get(version_id, '—')}", className="text-muted"),
            html.Div(
                (f"Compared with the previous version {previous_id[:8]}"
                 + (f"; {only_previous} metric(s) exist only in the previous version." if only_previous else ".")
                 ) if previous_id else "This is the first version, so there is nothing to compare with.",
                className="text-muted", style={"fontSize": "12px"}),
        ])

        table = dag.AgGrid(
            **ag_grid_props(
                grid_id="baselines-grid",
                row_data=rows,
                col_defs=[
                    {"field": "column_name",        "headerName": "Column",        "flex": 2, "minWidth": 220},
                    {"field": "check_type",         "headerName": "Check Type", "minWidth": 200},
                    {"field": "metric_name",        "headerName": "Metric",        "flex": 2, "minWidth": 220},
                    {"field": "mean_value",         "headerName": "Mean",          "width": 110},
                    {"field": "prev_mean",          "headerName": "Previous Mean", "width": 130},
                    {"field": "change",             "headerName": "Change",        "width": 120,
                     "cellStyle": {"function": """
                         function(params) {
                             var v = params.value || '';
                             if (v === 'new')  return {color: '#4a9edd', fontWeight: '600'};
                             if (v === 'same' || v === '—') return null;
                             var n = parseFloat(v);
                             if (!isNaN(n) && Math.abs(n) >= 25) return {color: '#ffa500', fontWeight: '700'};
                             return null;
                         }
                     """}},
                    {"field": "stddev_value",       "headerName": "Std Dev",       "width": 110},
                    {"field": "min_value",          "headerName": "Min",           "width": 110},
                    {"field": "max_value",          "headerName": "Max",           "width": 110},
                    {"field": "p25_value",          "headerName": "P25",           "width": 110},
                    {"field": "p50_value",          "headerName": "P50",           "width": 110},
                    {"field": "p75_value",          "headerName": "P75",           "width": 110},
                    {"field": "p95_value",          "headerName": "P95",           "width": 110},
                    {"field": "sample_count",       "headerName": "Samples",       "width": 90},
                    {"field": "is_sufficient_data", "headerName": "Sufficient",    "width": 100},
                    {"field": "baseline_status",    "headerName": "Status",     "minWidth": 150,
                     "cellStyle": {"function": """
                         function(params) {
                             var v = (params.value || '').toUpperCase();
                             if (v === 'VALID')             return {color: '#00c851', fontWeight: '600'};
                             if (v === 'INSUFFICIENT_DATA') return {color: '#ffa500', fontWeight: '600'};
                             if (v === 'STALE')             return {color: '#ffa500', fontWeight: '600'};
                             return null;
                         }
                     """}},
                    {"field": "baseline_window_days","headerName": "Window",        "width": 90},
                    {"field": "computed_by",        "headerName": "Computed By",   "flex": 1, "minWidth": 220},
                ],
                page_size=15,
            )
        )
        return caption, table
    except Exception as e:
        logger.error(f"Failed to load baseline metrics: {str(e)}")
        return error_alert(f"Failed to load baseline metrics: {str(e)}"), []
