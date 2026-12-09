# pages/onboarding_history.py

import dash
from dash import dcc, html, Input, Output, State, callback
import dash_bootstrap_components as dbc
import dash_ag_grid as dag
import json
from db.connection import execute_query, execute_write, get_connection
from db.schema_check import get_schema_snapshot, table_has_column
from config.settings import TARGET_CATALOG, TARGET_SCHEMA
from components.alerts import error_alert, info_alert, ag_grid_props, AG_GRID_DEFAULT_COL_DEF, AG_GRID_THEME
from utils.config_change_log import change_log_available, write_config_change_log
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, quote
import logging
from common.schedule import IST_ZONE as SCHEDULE_IST_ZONE, describe as describe_schedule, next_runs as schedule_next_runs, normalize as normalize_schedule

logger = logging.getLogger(__name__)

dash.register_page(
    __name__,
    path  = "/onboarding-history",
    name  = "Onboarding History"
)

PREFIX = f"{TARGET_CATALOG}.{TARGET_SCHEMA}."
_NO_DATE_COL_VALUE = "__NONE__"


def _fmt_human_date(value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "—"
    try:
        return date.fromisoformat(raw[:10]).strftime("%d %b %Y")
    except Exception:
        return raw[:10]


def _baseline_mode_label(value) -> str:
    return "Custom" if str(value or "").upper() == "CUSTOM" else "Automatic"


def _baseline_window_label(mode, start, end, date_column) -> str:
    no_date = str(date_column or "").strip().lower() in ("", _NO_DATE_COL_VALUE.lower(), "none")
    if no_date:
        return "Full table"
    if start and end:
        return f"{_fmt_human_date(start)} – {_fmt_human_date(end)}"
    return "—"

# ── Layout ─────────────────────────────────────────────────────────────────

def layout(fqn=None, **kwargs):
    return dbc.Container([
        dcc.Location(id="oh-url", refresh=False),
        dcc.Location(id="oh-nav", refresh=True),

        # Header
        dbc.Row([
            dbc.Col([
                html.H2(
                    "Onboarding History",
                    className="mb-1",
                    style={"color": "#111827", "fontWeight": "700"}
                ),
                html.P(
                    "All tables registered in DataSentinel via the "
                    "Table Onboarding Wizard.",
                    className="text-muted mb-3"
                ),
            ])
        ]),

        # Refresh button
        dbc.Row([
            dbc.Col([
                dbc.Button(
                    "🔄 Refresh",
                    id    = "oh-refresh-btn",
                    color = "primary",
                    size  = "sm",
                    n_clicks = 0,
                )
            ], width="auto"),
            dbc.Col(
                html.Small(
                    id="oh-job-check-status",
                    className="text-muted",
                ),
                width="auto",
                className="d-flex align-items-center",
            ),
        ], className="mb-3"),
        html.Div(id="oh-action-alert", className="mb-2"),

        # Summary cards
        dcc.Loading(
            id       = "oh-summary-loading",
            type     = "circle",
            color    = "#047857",
            children = html.Div(id="oh-summary-cards")
        ),

        # History table
        dcc.Loading(
            id       = "oh-table-loading",
            type     = "circle",
            color    = "#047857",
            children = html.Div(id="oh-history-table")
        ),
        html.Div(id="oh-row-detail", className="mt-3"),

    ], fluid=True, style={"paddingTop": "24px"})


# ── Data loader ────────────────────────────────────────────────────────────

def _load_history() -> dict:
    """
    Loads all registered tables from uc1_table_registry_b
    with joined counts from child tables.
    """
    try:
        snapshot = get_schema_snapshot()
        has_validation_job_id = table_has_column("uc1_table_registry_b", "validation_job_id", snapshot)
        has_validation_job_name = table_has_column("uc1_table_registry_b", "validation_job_name", snapshot)
        has_job_sync_status = table_has_column("uc1_table_registry_b", "job_sync_status", snapshot)
        has_job_sync_message = table_has_column("uc1_table_registry_b", "job_sync_message", snapshot)
        has_job_synced_at = table_has_column("uc1_table_registry_b", "job_synced_at", snapshot)
        has_last_modified = table_has_column("uc1_table_registry_b", "last_modified_timestamp", snapshot)
        validation_job_id_expr = "q.validation_job_id" if has_validation_job_id else "CAST(NULL AS BIGINT) AS validation_job_id"
        validation_job_name_expr = "q.validation_job_name" if has_validation_job_name else "CAST(NULL AS STRING) AS validation_job_name"
        job_sync_status_expr = "q.job_sync_status" if has_job_sync_status else "CAST(NULL AS STRING) AS job_sync_status"
        job_sync_message_expr = "q.job_sync_message" if has_job_sync_message else "CAST(NULL AS STRING) AS job_sync_message"
        job_synced_at_expr = "q.job_synced_at" if has_job_synced_at else "CAST(NULL AS TIMESTAMP) AS job_synced_at"
        last_modified_expr = "q.last_modified_timestamp" if has_last_modified else "CAST(NULL AS TIMESTAMP) AS last_modified_timestamp"
        log_available = change_log_available()
        versions_select = "COALESCE(MAX(v.version_count), 0)  AS versions" if log_available else "0 AS versions"
        versions_join = (
            f"""
            LEFT JOIN (
                SELECT
                    LOWER(TRIM(fully_qualified_name)) AS fqn_key,
                    COUNT(*) AS version_count
                FROM {PREFIX}uc1_config_change_log_b
                GROUP BY LOWER(TRIM(fully_qualified_name))
            ) v
                   ON LOWER(TRIM(t.fully_qualified_name)) = v.fqn_key
            """
            if log_available else
            ""
        )
        df = execute_query(f"""
            WITH latest_tables AS (
                SELECT
                    table_name,
                    fully_qualified_name,
                    source_type,
                    ingestion_pattern,
                    ingestion_frequency,
                    validation_lag_days,
                    schedule_enabled,
                    schedule_frequency,
                    schedule_days,
                    schedule_time,
                    schedule_timezone,
                    schedule_start_hour,
                    schedule_notify_on,
                    business_date_column,
                    baseline_mode,
                    baseline_window_start,
                    baseline_window_end,
                    {validation_job_id_expr},
                    {validation_job_name_expr},
                    {job_sync_status_expr},
                    {job_sync_message_expr},
                    {job_synced_at_expr},
                    registered_timestamp,
                    {last_modified_expr},
                    registered_by,
                    is_active
                FROM (
                    SELECT
                        t.*,
                        ROW_NUMBER() OVER (
                            PARTITION BY LOWER(TRIM(t.fully_qualified_name))
                            ORDER BY t.registered_timestamp DESC
                        ) AS rn
                    FROM {PREFIX}uc1_table_registry_b t
                ) q
                WHERE q.rn = 1
            )
            SELECT
                t.table_name,
                t.fully_qualified_name,
                t.source_type,
                t.ingestion_pattern,
                t.ingestion_frequency,
                t.validation_lag_days,
                t.schedule_enabled,
                t.schedule_frequency,
                t.schedule_days,
                t.schedule_time,
                t.schedule_timezone,
                t.schedule_start_hour,
                t.schedule_notify_on,
                t.business_date_column,
                t.baseline_mode,
                t.baseline_window_start,
                t.baseline_window_end,
                t.validation_job_id,
                t.validation_job_name,
                t.job_sync_status,
                t.job_sync_message,
                t.job_synced_at,
                t.registered_timestamp,
                t.last_modified_timestamp,
                t.registered_by,
                t.is_active,
                COUNT(DISTINCT c.column_name)      AS col_count,
                COUNT(DISTINCT cv.column_name)     AS val_count,
                COUNT(DISTINCT tv.validation_name) AS tval_count,
                COUNT(DISTINCT b.metric_name)      AS bl_count,
                {versions_select}
            FROM latest_tables t
            LEFT JOIN {PREFIX}uc1_column_registry_b c
                   ON c.fully_qualified_name = t.fully_qualified_name
            LEFT JOIN {PREFIX}uc1_column_validation_registry_b cv
                   ON cv.fully_qualified_name = t.fully_qualified_name
            LEFT JOIN {PREFIX}uc1_table_validation_registry_b tv
                   ON tv.fully_qualified_name = t.fully_qualified_name
            LEFT JOIN {PREFIX}uc1_baseline_metrics_b b
                   ON b.fully_qualified_name = t.fully_qualified_name
            {versions_join}
            GROUP BY
                t.table_name,
                t.fully_qualified_name,
                t.source_type,
                t.ingestion_pattern,
                t.ingestion_frequency,
                t.validation_lag_days,
                t.schedule_enabled,
                t.schedule_frequency,
                t.schedule_days,
                t.schedule_time,
                t.schedule_timezone,
                t.schedule_start_hour,
                t.schedule_notify_on,
                t.business_date_column,
                t.baseline_mode,
                t.baseline_window_start,
                t.baseline_window_end,
                t.validation_job_id,
                t.validation_job_name,
                t.job_sync_status,
                t.job_sync_message,
                t.job_synced_at,
                t.registered_timestamp,
                t.last_modified_timestamp,
                t.registered_by,
                t.is_active
            ORDER BY t.registered_timestamp DESC
        """)
        return {"ok": True, "df": df, "change_log_available": log_available}
    except Exception as e:
        logger.error(f"_load_history failed: {e}")
        return {"ok": False, "error": str(e), "df": None, "change_log_available": False}


# ── Summary cards ──────────────────────────────────────────────────────────

def _build_summary_cards(df) -> dbc.Row:
    today     = date.today()
    this_week = today - timedelta(days=7)
    this_month= today - timedelta(days=30)

    total = len(df)

    # Active vs inactive
    active   = int(df["is_active"].sum()) \
               if "is_active" in df.columns else total
    inactive = total - active

    # This week
    try:
        df["registered_timestamp"] = df["registered_timestamp"].astype(str)
        week_count = len(df[
            df["registered_timestamp"] >= str(this_week)
        ])
    except Exception:
        week_count = 0

    # This month
    try:
        month_count = len(df[
            df["registered_timestamp"] >= str(this_month)
        ])
    except Exception:
        month_count = 0

    # Average columns per table
    try:
        avg_cols = (
            int(df["col_count"].mean())
            if "col_count" in df.columns and total > 0
            else 0
        )
    except Exception:
        avg_cols = 0

    def card(icon, label, value, sub=None, border="#375a7f"):
        return dbc.Col(
            html.Div([
                html.Div([
                    html.Span(
                        icon,
                        style={"fontSize": "20px",
                               "marginRight": "8px"}
                    ),
                    html.Span(
                        label,
                        style={"color"    : "#6b7280",
                               "fontSize" : "12px",
                               "fontWeight": "500"}
                    ),
                ], style={"marginBottom": "8px"}),
                html.Div(
                    str(value),
                    style={
                        "color"     : "#111827",
                        "fontSize"  : "32px",
                        "fontWeight": "800",
                        "fontFamily": "monospace",
                        "lineHeight": "1",
                    }
                ),
                html.Div(
                    sub or "",
                    style={
                        "color"    : "#6b7280",
                        "fontSize" : "12px",
                        "marginTop": "4px",
                    }
                ) if sub else html.Div(),
            ], style={
                "backgroundColor": "#fafbfc",
                "border"         : f"1px solid {border}",
                "borderLeft"     : f"4px solid {border}",
                "borderRadius"   : "8px",
                "padding"        : "16px 20px",
            }),
            md=2, className="mb-3"
        )

    return dbc.Row([
        card("📦", "Total Tables",   total,
             f"{active} active",    "#375a7f"),
        card("✅", "Active",         active,
             f"{inactive} inactive","#198754"),
        card("📅", "This Week",      week_count,
             "Last 7 days",         "#0d6efd"),
        card("📆", "This Month",     month_count,
             "Last 30 days",        "#6f42c1"),
        card("🔢", "Avg Columns",    avg_cols,
             "Per table",           "#fd7e14"),
    ], className="mb-4")


# ── History table ──────────────────────────────────────────────────────────

def _build_history_table(df) -> html.Div:
    if df.empty:
        return info_alert(
            "No tables registered yet. Use the "
            "Table Onboarding Wizard to register your first table."
        )

    rows = []
    for _, r in df.iterrows():
        ts = str(r.get("registered_timestamp", "—"))
        ts = ts[:19] if len(ts) > 19 else ts
        last_modified_ts = str(r.get("last_modified_timestamp", "") or "").strip()
        if last_modified_ts:
            last_modified_ts = last_modified_ts[:19]
        else:
            last_modified_ts = "-"

        is_active = r.get("is_active", True)
        sched_cfg = normalize_schedule(
            {
                "validation_lag_days": r.get("validation_lag_days"),
                "schedule_enabled": r.get("schedule_enabled"),
                "schedule_frequency": r.get("schedule_frequency"),
                "schedule_days": r.get("schedule_days"),
                "schedule_time": r.get("schedule_time"),
                "schedule_timezone": r.get("schedule_timezone"),
                "schedule_start_hour": r.get("schedule_start_hour"),
                "schedule_notify_on": r.get("schedule_notify_on"),
            }
        )
        nxt = schedule_next_runs(datetime.now(SCHEDULE_IST_ZONE), sched_cfg, count=1)

        rows.append({
            "table_name"       : str(r.get("table_name",         "—")),
            "fully_qualified"  : str(r.get("fully_qualified_name","—")),
            "source_type"      : str(r.get("source_type",        "—")),
            "ingestion_pattern": str(r.get("ingestion_pattern",  "—")),
            "frequency"        : str(r.get("ingestion_frequency","—")),
            "date_column"      : str(r.get("business_date_column","—")),
            "baseline_mode"    : _baseline_mode_label(r.get("baseline_mode")),
            "baseline_window"  : _baseline_window_label(
                r.get("baseline_mode"),
                r.get("baseline_window_start"),
                r.get("baseline_window_end"),
                r.get("business_date_column"),
            ),
            "col_count"        : int(r.get("col_count",  0) or 0),
            "val_count"        : int(r.get("val_count",  0) or 0),
            "tval_count"       : int(r.get("tval_count", 0) or 0),
            "bl_count"         : int(r.get("bl_count",   0) or 0),
            "versions"         : int(r.get("versions", 0) or 0),
            "registered_by"    : str(r.get("registered_by",      "—")),
            "registered_ts"    : ts,
            "last_modified_ts" : last_modified_ts,
            "schedule_status"  : "Enabled" if sched_cfg["schedule_enabled"] else "Paused",
            "schedule_summary" : describe_schedule(sched_cfg),
            "next_check_ist"   : nxt[0].strftime("%Y-%m-%d %H:%M") if nxt else "—",
            "status"           : "Active" if is_active else "Inactive",
            "is_active"        : bool(is_active),
            "schedule_enabled_raw": bool(sched_cfg["schedule_enabled"]),
            "schedule_action"  : (
                "⏸ Pause schedule"
                if bool(is_active) and bool(sched_cfg["schedule_enabled"])
                else ("▶ Resume schedule" if bool(is_active) else "—")
            ),
            "actions"          : (
                "✏️ Modify"
                if is_active else
                f"Unregistered on {_fmt_human_date(r.get('registered_timestamp'))} by {str(r.get('registered_by', '—'))}"
            ),
        })

    col_defs = [
        {"field": "table_name",        "headerName": "Table Name",    "flex": 2, "minWidth": 220},
        {"field": "fully_qualified",   "headerName": "FQN",           "flex": 3, "minWidth": 220,
         "tooltipField": "fully_qualified"},
        {"field": "source_type",       "headerName": "Source Type",   "minWidth": 150},
        {"field": "ingestion_pattern", "headerName": "Pattern",    "minWidth": 150},
        {"field": "frequency",         "headerName": "Frequency",  "minWidth": 150},
        {"field": "schedule_status",   "headerName": "Schedule",   "minWidth": 100},
        {"field": "schedule_summary",  "headerName": "Schedule Window", "minWidth": 250},
        {"field": "next_check_ist",    "headerName": "Next Check (IST)", "minWidth": 170},
        {"field": "date_column",       "headerName": "Date Column",   "minWidth": 150},
        {"field": "baseline_mode",     "headerName": "Baseline Mode", "minWidth": 140},
        {"field": "baseline_window",   "headerName": "Baseline Window", "minWidth": 230},
        {"field": "col_count",         "headerName": "Cols",          "width": 90},
        {"field": "val_count",         "headerName": "Col Rules",     "width": 90},
        {"field": "tval_count",        "headerName": "Tbl Checks",    "width": 95},
        {"field": "bl_count",          "headerName": "Baselines",     "width": 95},
        {"field": "versions",          "headerName": "Versions",      "width": 95},
        {"field": "registered_by",     "headerName": "Registered By", "flex": 1, "minWidth": 220},
        {"field": "registered_ts",     "headerName": "Registered At", "minWidth": 175},
        {"field": "last_modified_ts",  "headerName": "Last modified", "minWidth": 175},
        {"field": "status",            "headerName": "Status",     "minWidth": 150,
         "cellStyle": {"function": """
             function(params) {
                 var v = (params.value || '');
                 if (v === 'Active')   return {color: '#047857', fontWeight: '600'};
                 if (v === 'Inactive') return {color: '#6b7280', fontWeight: '600'};
                 return null;
             }
         """}},
        {"field": "schedule_action", "headerName": "Schedule Action", "pinned": "right", "minWidth": 170,
         "tooltipValueGetter": {"function": """
             function(params) {
                 return params && params.data && params.data.is_active ? 'Toggle schedule' : '';
             }
         """},
         "cellStyle": {"function": """
             function(params) {
                 if (params && params.data && params.data.is_active) {
                     return {color: '#4da3ff', cursor: 'pointer', fontWeight: '600'};
                 }
                 return {color: '#6b7280'};
             }
         """}},
        {"field": "actions", "headerName": "Actions", "pinned": "right", "minWidth": 280,
         "tooltipValueGetter": {"function": """
             function(params) {
                 return params && params.data && params.data.is_active ? 'Click to modify' : '';
             }
         """},
         "cellStyle": {"function": """
             function(params) {
                 if (params && params.data && params.data.is_active) {
                     return {color: '#4da3ff', cursor: 'pointer', fontWeight: '600'};
                 }
                 return {color: '#6b7280'};
             }
         """}},
    ]

    grid_props = ag_grid_props(
        grid_id="oh-table",
        row_data=rows,
        col_defs=col_defs,
        page_size=20,
        selection="single",
    )
    grid_props["getRowId"] = "params.data.fully_qualified"

    return dbc.Card([
        dbc.CardHeader(
            html.H6(
                f"Registered Tables ({len(rows)})",
                className="mb-0 text-white"
            )
        ),
        dbc.CardBody([
            dag.AgGrid(**grid_props)
        ])
    ], style={
        "backgroundColor": "#ffffff",
        "border"         : "1px solid #e5e7eb",
    })


# ── Main callback ──────────────────────────────────────────────────────────

@callback(
    Output("oh-action-alert", "children"),
    Output("oh-summary-cards", "children"),
    Output("oh-history-table", "children"),
    Output("oh-job-check-status", "children"),
    Output("oh-job-check-status", "title"),
    Output("oh-job-check-status", "style"),
    Input("oh-refresh-btn",    "n_clicks"),
    Input("oh-summary-cards",  "id"),
    Input("oh-url", "search"),
)
def load_history(n_clicks, _, search):
    # Every active table is validated by the single agent1-validation job, so there are no
    # per-table jobs to check or repair here.
    status_text = "All active tables are validated by the agent1-validation job."
    status_title = ""
    status_style = {"color": "#6b7280"}

    result = _load_history()
    params = parse_qs((search or "").lstrip("?"))
    msg = str((params.get("msg") or [""])[0] or "").strip().lower()
    header_alert = (
        dbc.Alert("Changes saved successfully.", color="success", className="py-2")
        if msg == "changes_saved" else html.Div()
    )

    if not result["ok"]:
        alert = error_alert(f"Failed to load history: {result['error']}")
        return header_alert, alert, html.Div(), status_text, status_title, status_style

    df = result["df"]

    if df is None or df.empty:
        return (
            header_alert,
            info_alert("No tables registered yet."),
            html.Div(),
            status_text,
            status_title,
            status_style,
        )

    summary = _build_summary_cards(df)
    table   = _build_history_table(df)
    if not result.get("change_log_available", False):
        table = html.Div(
            [
                dbc.Alert(
                    "Change history is not set up yet. Run migration/create_uc1_config_change_log_b.sql.",
                    color="warning",
                    className="py-2 mb-2",
                ),
                table,
            ]
        )

    return header_alert, summary, table, status_text, status_title, status_style


@callback(
    Output("oh-row-detail", "children"),
    Input("oh-table", "selectedRows"),
)
def render_row_detail(selected_rows):
    if not selected_rows:
        return html.Div()

    row = selected_rows[0] or {}
    return dbc.Card(
        dbc.CardBody([
            html.H6("Selected Table Details", className="text-white mb-3"),
            dbc.Row([
                dbc.Col(html.Small("Table", className="text-muted"), md=2),
                dbc.Col(html.Small(str(row.get("table_name", "—")), className="text-white"), md=10),
            ], className="mb-2"),
            dbc.Row([
                dbc.Col(html.Small("FQN", className="text-muted"), md=2),
                dbc.Col(html.Small(str(row.get("fully_qualified", "—")), className="text-white"), md=10),
            ], className="mb-2"),
            dbc.Row([
                dbc.Col(html.Small("Baseline Mode", className="text-muted"), md=2),
                dbc.Col(html.Small(str(row.get("baseline_mode", "Automatic")), className="text-white"), md=10),
            ], className="mb-2"),
            dbc.Row([
                dbc.Col(html.Small("Baseline Window", className="text-muted"), md=2),
                dbc.Col(html.Small(str(row.get("baseline_window", "—")), className="text-white"), md=10),
            ]),
        ]),
        style={"backgroundColor": "#ffffff", "border": "1px solid #e5e7eb"},
    )


@callback(
    Output("oh-table", "selectedRows"),
    Input("oh-url", "search"),
    Input("oh-table", "rowData"),
)
def preselect_fqn(search, row_data):
    if not search or not row_data:
        raise dash.exceptions.PreventUpdate
    fqn = (parse_qs((search or "").lstrip("?")).get("fqn") or [""])[0].strip().lower()
    if not fqn:
        raise dash.exceptions.PreventUpdate
    for row in row_data:
        if str(row.get("fully_qualified") or "").strip().lower() == fqn:
            return [row]
    raise dash.exceptions.PreventUpdate


def toggle_schedule_from_history(cell_clicked, row_data):
    if not cell_clicked or str(cell_clicked.get("colId") or "") != "schedule_action":
        raise dash.exceptions.PreventUpdate
    row_id = str(cell_clicked.get("rowId") or "").strip()
    if not row_id or not row_data:
        raise dash.exceptions.PreventUpdate
    row = next(
        (
            r for r in (row_data or [])
            if str((r or {}).get("fully_qualified") or "").strip() == row_id
        ),
        {},
    )
    if not bool(row.get("is_active")):
        raise dash.exceptions.PreventUpdate

    fqn = str(row.get("fully_qualified") or "").strip()
    if not fqn:
        raise dash.exceptions.PreventUpdate
    current_enabled = bool(row.get("schedule_enabled_raw"))
    new_enabled = not current_enabled

    conn = get_connection()
    try:
        latest_df = execute_query(
            f"""
            SELECT table_id
            FROM {PREFIX}uc1_table_registry_b
            WHERE LOWER(TRIM(fully_qualified_name)) = LOWER(TRIM(:fqn))
              AND COALESCE(is_active, true) = true
            ORDER BY registered_timestamp DESC
            LIMIT 1
            """,
            {"fqn": fqn},
            conn=conn,
        )
        if latest_df is None or latest_df.empty:
            return error_alert(f"Could not find active registry row for {fqn}.")
        table_id = str(latest_df.iloc[0].get("table_id") or "")
        execute_write(
            f"""
            UPDATE {PREFIX}uc1_table_registry_b
            SET schedule_enabled = :schedule_enabled
            WHERE table_id = :table_id
            """,
            {"schedule_enabled": bool(new_enabled), "table_id": table_id},
            conn=conn,
        )
        try:
            write_config_change_log(
                conn=conn,
                table_id=table_id,
                fully_qualified_name=fqn,
                change_type="UPDATE",
                changed_by="onboarding_history",
                change_reason="Schedule toggled from onboarding history",
                config_before={"table_settings": {"schedule_enabled": bool(current_enabled)}},
                config_after={"table_settings": {"schedule_enabled": bool(new_enabled)}},
                changes_summary=[
                    {
                        "area": "table_settings",
                        "item": "table",
                        "field": "schedule_enabled",
                        "old": bool(current_enabled),
                        "new": bool(new_enabled),
                    }
                ],
            )
        except Exception:
            logger.exception("Could not write schedule toggle change log for %s", fqn)
        state_text = "resumed" if new_enabled else "paused"
        return dbc.Alert(f"Schedule {state_text} for {fqn}. Click Refresh to reload.", color="info", className="py-2")
    except Exception as exc:
        logger.exception("Failed to toggle schedule for %s", fqn)
        return error_alert(f"Failed to toggle schedule: {exc}")
    finally:
        conn.close()


def _active_table_names_and_fqns() -> list[tuple[str, str]]:
    df = execute_query(
        f"""
        WITH latest AS (
            SELECT
                table_name,
                fully_qualified_name,
                is_active,
                ROW_NUMBER() OVER (
                    PARTITION BY LOWER(TRIM(fully_qualified_name))
                    ORDER BY registered_timestamp DESC
                ) AS rn
            FROM {PREFIX}uc1_table_registry_b
        )
        SELECT table_name, fully_qualified_name
        FROM latest
        WHERE rn = 1 AND COALESCE(is_active, true) = true
        ORDER BY LOWER(TRIM(fully_qualified_name))
        """
    )
    if df is None or df.empty:
        return []
    out: list[tuple[str, str]] = []
    for rec in df.to_dict("records"):
        table_name = str((rec or {}).get("table_name") or "").strip()
        fqn = str((rec or {}).get("fully_qualified_name") or "").strip()
        if not fqn:
            continue
        out.append((table_name or fqn, fqn))
    return out


@callback(
    Output("oh-action-alert", "children", allow_duplicate=True),
    Input("oh-table", "cellClicked"),
    State("oh-table", "rowData"),
    prevent_initial_call=True,
)
def handle_action_click(cell_clicked, row_data):
    col = str((cell_clicked or {}).get("colId") or "")
    if col == "schedule_action":
        return toggle_schedule_from_history(cell_clicked, row_data)
    raise dash.exceptions.PreventUpdate


@callback(
    Output("oh-nav", "href"),
    Input("oh-table", "cellClicked"),
    State("oh-table", "rowData"),
    prevent_initial_call=True,
)
def navigate_from_actions(cell_clicked, row_data):
    if not cell_clicked:
        raise dash.exceptions.PreventUpdate
    if str(cell_clicked.get("colId") or "") != "actions":
        raise dash.exceptions.PreventUpdate
    row_id = str(cell_clicked.get("rowId") or "").strip()
    if not row_id or not row_data:
        raise dash.exceptions.PreventUpdate
    row = next(
        (
            r for r in (row_data or [])
            if str((r or {}).get("fully_qualified") or "").strip() == row_id
        ),
        {},
    )
    if not bool(row.get("is_active")):
        raise dash.exceptions.PreventUpdate
    fqn = str(row.get("fully_qualified") or "").strip()
    if not fqn:
        raise dash.exceptions.PreventUpdate
    return f"/onboarding?fqn={quote(fqn, safe='')}&mode=modify"


def _json_preview(value):
    if value in (None, ""):
        return "null"
    try:
        parsed = json.loads(str(value))
        return json.dumps(parsed, indent=2, sort_keys=True, default=str)
    except Exception:
        return str(value)


