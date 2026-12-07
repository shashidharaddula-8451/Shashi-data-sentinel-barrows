# pages/layer_onboarding.py
# Agent 2 — Layer Reconciliation Onboarding Wizard

import dash
from dash import dcc, html, Input, Output, State, callback, ALL, ctx, MATCH
import dash_bootstrap_components as dbc
from db.connection import execute_query, execute_write, validate_identifier, get_connection
from db.queries import ensure_agent2_schema, table_columns, AGGREGATIONS, COMPARISONS
from config.settings import TARGET_CATALOG, TARGET_SCHEMA, THRESHOLD_UNITS
from components.alerts import error_alert, warning_alert
from components.date_column_rules import suggest_date_column
from datetime import date, timedelta
import logging
import re
import uuid
import json

logger = logging.getLogger(__name__)

dash.register_page(
    __name__,
    path="/layer-onboarding",
    name="Layer Onboarding",
)

# ── Theme constants (dark — matches Agent 1 wizard) ──────────────────────────

PAGE_BG       = "#1A1B1E"
CARD_BG       = "#25262B"
CARD_SHADOW   = "0 2px 12px rgba(0,0,0,0.3)"
TEXT_PRIMARY  = "#C1C2C5"
TEXT_MUTED    = "#909296"
TEXT_HEADING  = "#E0E0E0"
BORDER_COLOR  = "#373A40"
STEP_ACTIVE   = "#4a9edd"
STEP_COMPLETE = "#00c851"
STEP_INACTIVE = "#5C5F66"

CARD_STYLE = {
    "backgroundColor": CARD_BG,
    "borderRadius"   : "10px",
    "padding"        : "24px",
    "border"         : f"1px solid {BORDER_COLOR}",
    "boxShadow"      : CARD_SHADOW,
}
LABEL_STYLE = {
    "color"       : TEXT_PRIMARY,
    "fontWeight"  : "600",
    "fontSize"    : "13px",
    "marginBottom": "6px",
}
MUTED_STYLE = {
    "color"   : TEXT_MUTED,
    "fontSize": "12px",
}
WIZARD_WIDTH = {"maxWidth": "1240px", "margin": "0 auto"}

PREFIX = f"{TARGET_CATALOG}.{TARGET_SCHEMA}."

STEPS = [
    {"num": 1, "label": "Source & Layers"},
    {"num": 2, "label": "Recon Checks"},
    {"num": 3, "label": "Review & Confirm"},
]

LAYER_NAMES = ["BRONZE", "SILVER", "GOLD"]

CHECK_TYPES = [
    {
        "id"         : "ROW_COUNT",
        "label"      : "Row Count Survival",
        "description": "Verifies row count survival rate between layers",
        "default_on" : True,
        "warn"       : 5,
        "crit"       : 10,
        "unit"       : "PERCENTAGE",
    },
    {
        "id"         : "AGGREGATE",
        "label"      : "Aggregate Reconciliation",
        "description": "Compares each chosen column across layers, with its own aggregation and thresholds",
        "default_on" : True,
        "warn"       : 2,
        "crit"       : 5,
        "unit"       : "PERCENTAGE",
    },
    {
        "id"         : "FRESHNESS",
        "label"      : "Data Presence",
        "description": "Checks that each layer has rows for the day. It does not measure how late data arrives",
        "default_on" : True,
        "warn"       : 30,
        "crit"       : 60,
        "unit"       : "MINUTES",
    },
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def _find_col(df, candidates, fallback_idx=0):
    cols_lower = {c.lower(): c for c in df.columns}
    for candidate in candidates:
        if candidate.lower() in cols_lower:
            return cols_lower[candidate.lower()]
    return df.columns[fallback_idx]


# ── Progress bar ──────────────────────────────────────────────────────────────

def build_progress_bar(current_step: int) -> html.Div:
    steps = []
    for i, s in enumerate(STEPS):
        num   = s["num"]
        label = s["label"]
        is_done = num < current_step
        is_curr = num == current_step

        if is_done:
            circle_style = {
                "width": "36px", "height": "36px", "borderRadius": "50%",
                "backgroundColor": STEP_COMPLETE, "color": "#fff",
                "display": "flex", "alignItems": "center",
                "justifyContent": "center", "fontWeight": "700",
                "fontSize": "16px",
            }
            circle = html.Div("✓", style=circle_style)
        elif is_curr:
            circle_style = {
                "width": "36px", "height": "36px", "borderRadius": "50%",
                "backgroundColor": STEP_ACTIVE, "color": "#fff",
                "display": "flex", "alignItems": "center",
                "justifyContent": "center", "fontWeight": "700",
                "fontSize": "16px",
            }
            circle = html.Div(str(num), style=circle_style)
        else:
            circle_style = {
                "width": "36px", "height": "36px", "borderRadius": "50%",
                "backgroundColor": "#2C2E33", "color": STEP_INACTIVE,
                "display": "flex", "alignItems": "center",
                "justifyContent": "center", "fontWeight": "700",
                "fontSize": "16px", "border": f"2px solid {STEP_INACTIVE}",
            }
            circle = html.Div(str(num), style=circle_style)

        label_color = (
            STEP_COMPLETE if is_done
            else STEP_ACTIVE if is_curr
            else STEP_INACTIVE
        )
        step_el = html.Div([
            circle,
            html.Small(label, style={
                "color": label_color, "marginTop": "6px",
                "fontWeight": "600" if is_curr else "400",
                "fontSize": "12px",
            }),
        ], style={"display": "flex", "flexDirection": "column",
                  "alignItems": "center", "flex": "1"})
        steps.append(step_el)

        if i < len(STEPS) - 1:
            line_color = (
                STEP_COMPLETE if num < current_step else "#373A40"
            )
            steps.append(html.Div(style={
                "flex": "1", "height": "2px", "backgroundColor": line_color,
                "alignSelf": "center", "margin": "0 8px", "marginBottom": "20px",
            }))

    return html.Div(steps, style={
        "display": "flex", "alignItems": "flex-start",
        "marginBottom": "32px", "padding": "0 20px",
    })


# ── Nav buttons ───────────────────────────────────────────────────────────────

def _nav_buttons(step, show_back=True):
    btns = []
    if show_back and step > 1:
        btns.append(dbc.Button(
            "← Back", id=f"lo-back-{step}-visible",
            color="light", outline=True,
            style={"color": TEXT_PRIMARY, "borderColor": BORDER_COLOR,
                   "marginRight": "12px"},
        ))
    if step < len(STEPS):
        btns.append(dbc.Button(
            "Next →", id=f"lo-next-{step}-visible",
            color="primary", style={"fontWeight": "600"},
        ))
    return html.Div(btns, style={"marginTop": "24px"})


# ── Layout (function — dynamic) ───────────────────────────────────────────────

def layout() -> html.Div:
    return html.Div(id="lo-wizard-page", children=[
        # Stores
        dcc.Store(id="lo-step",          data=1),
        dcc.Store(id="lo-source-meta",   data={}),
        dcc.Store(id="lo-layers",        data=[]),
        dcc.Store(id="lo-checks",        data={}),
        dcc.Store(id="lo-render-trigger", data=0),

        # Hidden persistent buttons (bridge pattern)
        html.Div([
            dbc.Button(id="lo-next-1", style={"display": "none"}),
            dbc.Button(id="lo-next-2", style={"display": "none"}),
            dbc.Button(id="lo-back-2", style={"display": "none"}),
            dbc.Button(id="lo-back-3", style={"display": "none"}),
            dbc.Button(id="lo-execute-btn", style={"display": "none"}),
        ]),

        # Execution modal
        dbc.Modal([
            dbc.ModalHeader("Layer Onboarding"),
            dbc.ModalBody(id="lo-exec-body"),
            dbc.ModalFooter(
                dbc.Button("Close", id="lo-exec-close", color="secondary")
            ),
        ], id="lo-exec-modal", size="lg", is_open=False,
           backdrop="static", className="ob-exec-modal-content"),

        # Visible content
        html.Div([
            html.Div([
                html.H2("🔗 Layer Reconciliation Wizard",
                        style={"color": TEXT_HEADING, "fontWeight": "700",
                               "marginBottom": "8px"}),
                html.P("Register downstream layers and configure "
                       "reconciliation checks between them.",
                       style={**MUTED_STYLE, "fontSize": "14px"}),
            ], style={"textAlign": "center", "padding": "32px 0 24px"}),

            html.Div(id="lo-progress-bar"),
            html.Div(id="lo-alert", className="mb-3"),

            dcc.Loading(
                id="lo-step-loading",
                type="circle",
                color=STEP_ACTIVE,
                overlay_style={
                    "visibility": "visible",
                    "opacity"   : 0.4,
                    "filter"    : "blur(1px)",
                },
                children=html.Div(id="lo-step-content"),
            ),
        ], style={**WIZARD_WIDTH, "padding": "0 16px 60px"}),

    ], style={"backgroundColor": PAGE_BG, "minHeight": "100vh"})


# ── Table and column helpers ─────────────────────────────────────────────────

_DATE_TYPES = {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "DATETIME"}
_NUMERIC_TYPES = {"INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "LONG", "SHORT",
                  "FLOAT", "DOUBLE", "REAL", "DECIMAL", "DEC", "NUMERIC"}
# Columns that describe the pipeline, not the data: never offered as a metric.
_METADATA_COLUMNS = {"_commit_version", "_commit_timestamp", "_change_type", "_rescued_data",
                     "__start_at", "__end_at"}
_PREFERRED_DATE_NAMES = ["business_date", "measurement_date", "date", "report_date", "event_date"]
# SUM of a ratio or a rate is meaningless: these default to AVG.
_RATIO_NAME = re.compile(r"(percent|pct|rate|ratio|share|score|average|avg|mean|frequency|sov|uptime)", re.I)

_FILTER_FORBIDDEN = re.compile(
    r"(;|--|/\*|\*/|\b(select|insert|update|delete|drop|alter|create|merge|truncate|grant|revoke|union|"
    r"from|join|exec|call|copy|vacuum|optimize|into|set|using)\b)", re.IGNORECASE)
_FILTER_ALLOWED = re.compile(r"^[\w\s`'\"=<>!().,%+\-*/]*$")


def validate_row_filter(text) -> str:
    """A row filter is a plain predicate (for example `__END_AT IS NULL`). Returns it, or raises ValueError."""
    cleaned = str(text or "").strip()
    if cleaned and (_FILTER_FORBIDDEN.search(cleaned) or not _FILTER_ALLOWED.match(cleaned)):
        raise ValueError(f"The row filter {cleaned!r} is not allowed. Use a plain condition such as __END_AT IS NULL.")
    return cleaned


def _base_type(dtype: str) -> str:
    return str(dtype or "").upper().split("<")[0].split("(")[0].strip()


def _describe_columns(fqn: str) -> list:
    """[(column, type)] of a table, in table order. Empty list when the table cannot be read."""
    if not fqn:
        return []
    try:
        df = execute_query(f"DESCRIBE TABLE {validate_identifier(fqn)}")
    except Exception as e:
        logger.error(f"_describe_columns({fqn}): {e}")
        return []
    columns = []
    if df is not None and not df.empty:
        for _, row in df.iterrows():
            name = str(row.iloc[0]).strip()
            if not name or name.startswith("#"):
                break                       # partition information starts here
            columns.append((name, str(row.iloc[1]).strip()))
    return columns


def _date_like_columns(columns: list) -> list:
    return [name for name, dtype in columns
            if _base_type(dtype) in _DATE_TYPES
            or (_base_type(dtype) in {"STRING", "VARCHAR"} and re.search(r"(date|time|_at$|^updated$|^created$)", name, re.I))]


def suggest_scope(table_name: str, columns: list) -> tuple:
    """
    Default business date column and row filter of a layer, as (date column, row filter).
    The reconciliation needs the day a row BELONGS to (date, measurement_date), not the day it arrived, and for a
    versioned table only the current rows: bronze_barrows_measurement is `date` + `__END_AT IS NULL`, which
    matches silver_barrows_measurement on `measurement_date` row for row.
    """
    candidates = _date_like_columns(columns)
    lower = {c.lower(): c for c in candidates}
    chosen = next((lower[n] for n in _PREFERRED_DATE_NAMES if n in lower), None)
    if not chosen:
        guess = suggest_date_column(table_name, [{"name": n, "dtype": t} for n, t in columns])
        chosen = guess.get("recommended_column") or (candidates[0] if candidates else None)
    has_end = any(n.lower() == "__end_at" for n, _ in columns)
    row_filter = "__END_AT IS NULL" if has_end and chosen and chosen.lower() != "__start_at" else ""
    return chosen, row_filter


def default_aggregation(column: str) -> str:
    return "AVG" if _RATIO_NAME.search(str(column or "")) else "SUM"


def _is_metric_column(name: str, dtype: str) -> bool:
    low = str(name).lower()
    if _base_type(dtype) not in _NUMERIC_TYPES or low in _METADATA_COLUMNS:
        return False
    is_id = low == "id" or low.endswith("_id") or bool(re.search(r"[a-z]Id$", str(name)))     # id, store_id, storeId
    return not is_id


def metric_candidates(from_columns: list, to_columns: list) -> tuple:
    """
    Numeric columns that exist in BOTH layers (matched by name, any case), as
    ([{source_column, target_column, dtype}], [target-only column names]).
    Target-only columns cannot be compared with a total from the source, so they are not offered.
    """
    source = {n.lower(): (n, t) for n, t in from_columns if _is_metric_column(n, t)}
    both, target_only = [], []
    for name, dtype in to_columns:
        if not _is_metric_column(name, dtype):
            continue
        hit = source.get(name.lower())
        if hit:
            both.append({"source_column": hit[0], "target_column": name, "dtype": _base_type(dtype)})
        else:
            target_only.append(name)
    return both, target_only


def _metric_index(trans_key: str, source_column: str, target_column: str) -> str:
    return f"{trans_key}||{source_column}||{target_column}"


def _seed_options(val):
    """Return a single-item options list if val is set, else empty.
    This ensures the dropdown value always has a matching option on
    first render; the MATCH callback will replace with the full list."""
    if val:
        return [{"label": val, "value": val}]
    return []


# ── Step 1 — Source Table & Layer Chain ───────────────────────────────────────

INPUT_STYLE = {"backgroundColor": "#2C2E33", "color": TEXT_PRIMARY,
               "border": f"1px solid {BORDER_COLOR}", "fontSize": "13px"}


def build_step1(prefill: dict = None, layers: list = None) -> html.Div:
    p = prefill or {}
    layers = layers or []

    if not layers:
        layers = [{"layer_name": "SILVER", "catalog": "", "schema": "",
                   "table": "", "survival_rate": 92, "date_column": "", "row_filter": ""}]
    layer_rows = [_build_layer_row(idx, lyr) for idx, lyr in enumerate(layers)]

    return html.Div([
        html.Div([
            html.H4("Step 1 — Source Table & Layer Chain",
                    style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "4px"}),
            html.P("Select the source table (already onboarded) and define the downstream layers. "
                   "Each layer needs the column that tells which day a row belongs to.",
                   style=MUTED_STYLE),
        ], style={"marginBottom": "24px"}),

        # Source table selection
        html.Div([
            html.H6("📋 Source Table (first layer)",
                    style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "16px"}),
            dbc.Row([
                dbc.Col([
                    html.Label("Registered Table", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id="lo-source-table",
                        options=_seed_options(p.get("source_fqn")),
                        placeholder="Loading registered tables…",
                        value=p.get("source_fqn"),
                        clearable=False,
                        className="ob-dropdown",
                    ),
                    html.Small("Only tables onboarded via Validation Agent are available.", style=MUTED_STYLE),
                ], md=12),
            ], className="mb-3"),
            dbc.Row([
                dbc.Col([
                    html.Label("Business date column", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id="lo-source-datecol",
                        options=_seed_options(p.get("date_column")),
                        value=p.get("date_column") or None,
                        placeholder="Pick the table first…",
                        className="ob-dropdown",
                    ),
                    html.Small("The day a row belongs to (not the day it arrived).", style=MUTED_STYLE),
                ], md=6),
                dbc.Col([
                    html.Label("Row filter (optional)", style=LABEL_STYLE),
                    dbc.Input(id="lo-source-filter", type="text", value=p.get("row_filter") or "",
                              placeholder="__END_AT IS NULL", style=INPUT_STYLE),
                    html.Small("Which rows count, for example only current versions.", style=MUTED_STYLE),
                ], md=6),
            ], className="g-3"),
        ], style=CARD_STYLE),

        html.Hr(style={"borderColor": BORDER_COLOR, "margin": "24px 0"}),

        # Layer chain
        html.Div([
            html.Div([
                html.H6("🔗 Downstream Layers",
                        style={"color": TEXT_HEADING, "fontWeight": "700"}),
                dbc.Button("+ Add Layer", id="lo-add-layer-btn", color="info", size="sm",
                           outline=True, style={"fontSize": "12px"}),
            ], style={"display": "flex", "justifyContent": "space-between",
                      "alignItems": "center", "marginBottom": "16px"}),

            html.Div(id="lo-layer-rows", children=layer_rows),
        ], style=CARD_STYLE),

        _nav_buttons(step=1, show_back=False),
    ])


def _build_layer_row(idx, lyr=None):
    """One card per downstream layer: where it is (row 1) and how to pick one day of it (row 2)."""
    lyr = lyr or {}
    cat_val = lyr.get("catalog", "") or None
    sch_val = lyr.get("schema", "") or None
    tbl_val = lyr.get("table", "") or None
    date_val = lyr.get("date_column", "") or None
    fqn = ".".join(x for x in (cat_val, sch_val, tbl_val) if x)
    return html.Div([
        dbc.Row([
            dbc.Col([
                html.Label("Layer", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-name", "index": idx},
                    options=[{"label": n, "value": n} for n in LAYER_NAMES],
                    value=lyr.get("layer_name", "SILVER"), clearable=False, className="ob-dropdown",
                ),
            ], md=2),
            dbc.Col([
                html.Label("Catalog", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-catalog", "index": idx},
                    options=_seed_options(cat_val), placeholder="Catalog…", value=cat_val,
                    className="ob-dropdown",
                ),
            ], md=3),
            dbc.Col([
                html.Label("Schema", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-schema", "index": idx},
                    options=_seed_options(sch_val), placeholder="Schema…", value=sch_val,
                    className="ob-dropdown",
                ),
            ], md=3),
            dbc.Col([
                html.Label("Table", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-table", "index": idx},
                    options=_seed_options(tbl_val), placeholder="Table…", value=tbl_val,
                    className="ob-dropdown",
                ),
            ], md=4),
        ], className="mb-2 g-2"),
        dbc.Row([
            dbc.Col([
                html.Label("Business date column", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-datecol", "index": idx},
                    options=_seed_options(date_val), placeholder="Pick the table first…", value=date_val,
                    className="ob-dropdown",
                ),
            ], md=4),
            dbc.Col([
                html.Label("Row filter (optional)", style=LABEL_STYLE),
                dbc.Input(id={"type": "lo-layer-filter", "index": idx}, type="text",
                          value=lyr.get("row_filter", "") or "", placeholder="__END_AT IS NULL",
                          style=INPUT_STYLE),
            ], md=4),
            dbc.Col([
                html.Label("Expected survival %", style=LABEL_STYLE),
                dbc.Input(id={"type": "lo-layer-survival", "index": idx}, type="number", min=0, max=100,
                          value=lyr.get("survival_rate", 92), style=INPUT_STYLE),
            ], md=2),
            dbc.Col([
                html.Label(" ", style=LABEL_STYLE),
                dbc.Button("✕ Remove", id={"type": "lo-remove-layer", "index": idx},
                           color="danger", size="sm", outline=True, style={"width": "100%"}),
            ], md=2),
        ], className="mb-1 align-items-end g-2"),
        html.Small(fqn or "Choose catalog, schema and table", style={**MUTED_STYLE, "wordBreak": "break-all"}),
    ], style={"padding": "16px", "marginBottom": "12px", "border": f"1px solid {BORDER_COLOR}",
              "borderRadius": "8px", "backgroundColor": CARD_BG})


# ── Step 2 — Reconciliation Checks ────────────────────────────────────────────

_CELL = {"padding": "6px 8px", "borderBottom": f"1px solid {BORDER_COLOR}", "verticalAlign": "middle"}
_HEAD = {**_CELL, "color": TEXT_MUTED, "fontSize": "11px", "fontWeight": "700", "textTransform": "uppercase",
         "letterSpacing": "0.05em"}


def _metric_table(trans_key, candidates, pre_metrics, default_warn, default_crit):
    """One row per column that exists in both layers: switch, aggregation, comparison, warn, crit."""
    pre = {(m.get("source_column", "").lower(), m.get("target_column", "").lower()): m for m in pre_metrics or []}
    rows = []
    for c in candidates:
        key = (c["source_column"].lower(), c["target_column"].lower())
        saved = pre.get(key)
        idx = _metric_index(trans_key, c["source_column"], c["target_column"])
        agg = (saved or {}).get("aggregation") or default_aggregation(c["source_column"])
        enabled = bool(saved.get("enabled", True)) if saved is not None else (not pre_metrics and agg == "SUM")
        label = c["source_column"] if c["source_column"] == c["target_column"] \
            else f"{c['source_column']} → {c['target_column']}"
        rows.append(html.Tr([
            html.Td([
                dbc.Switch(id={"type": "lo-metric-enabled", "index": idx}, value=enabled, label=label,
                           style={"color": TEXT_PRIMARY, "fontSize": "13px"}),
                html.Small(c["dtype"], style=MUTED_STYLE),
            ], style={**_CELL, "minWidth": "220px"}),
            html.Td(dcc.Dropdown(id={"type": "lo-metric-agg", "index": idx}, value=agg, clearable=False,
                                 options=[{"label": a, "value": a} for a in AGGREGATIONS],
                                 className="ob-dropdown"), style={**_CELL, "minWidth": "150px"}),
            html.Td(dcc.Dropdown(id={"type": "lo-metric-cmp", "index": idx}, clearable=False,
                                 value=(saved or {}).get("comparison") or "PERCENT",
                                 options=[{"label": a, "value": a} for a in COMPARISONS],
                                 className="ob-dropdown"), style={**_CELL, "minWidth": "130px"}),
            html.Td(dbc.Input(id={"type": "lo-metric-warn", "index": idx}, type="number", min=0,
                              value=(saved or {}).get("warn", default_warn), style=INPUT_STYLE),
                    style={**_CELL, "width": "90px"}),
            html.Td(dbc.Input(id={"type": "lo-metric-crit", "index": idx}, type="number", min=0,
                              value=(saved or {}).get("crit", default_crit), style=INPUT_STYLE),
                    style={**_CELL, "width": "90px"}),
        ]))
    head = html.Tr([html.Th(t, style=_HEAD) for t in
                    ("Column", "Aggregation", "Compare as", "Warn", "Crit")])
    return html.Div(html.Table([html.Thead(head), html.Tbody(rows)],
                               style={"width": "100%", "borderCollapse": "collapse"}),
                    style={"overflowX": "auto", "maxHeight": "420px", "overflowY": "auto"})


def build_step2(layers: list, checks_prefill: dict = None, source_fqn: str = "") -> html.Div:
    p = checks_prefill or {}

    if not layers:
        return html.Div([
            warning_alert("No layers defined. Go back to Step 1."),
            _nav_buttons(step=2, show_back=True),
        ])

    columns_cache = {}

    def columns_of(fqn):
        if fqn and fqn not in columns_cache:
            columns_cache[fqn] = _describe_columns(fqn)
        return columns_cache.get(fqn, [])

    transition_cards = []
    for idx, lyr in enumerate(layers):
        from_layer = "BRONZE" if idx == 0 else layers[idx - 1].get("layer_name", "?")
        to_layer   = lyr.get("layer_name", "?")
        trans_key  = f"{from_layer}_{to_layer}"
        trans_pre  = p.get(trans_key, {})
        from_fqn   = source_fqn if idx == 0 else layers[idx - 1].get("fqn", "")
        to_fqn     = lyr.get("fqn", "")

        check_rows = []
        for chk in CHECK_TYPES:
            chk_pre = trans_pre.get(chk["id"], {})
            enabled = chk_pre.get("enabled", chk["default_on"])
            warn    = chk_pre.get("warn", chk["warn"])
            crit    = chk_pre.get("crit", chk["crit"])
            no_thresholds = chk["id"] == "FRESHNESS"      # presence only: nothing is compared to a threshold

            check_rows.append(
                dbc.Row([
                    dbc.Col([
                        dbc.Switch(id={"type": "lo-check-enabled", "index": f"{trans_key}__{chk['id']}"},
                                   value=enabled, label=chk["label"], style={"color": TEXT_PRIMARY}),
                        html.Small(chk["description"], style=MUTED_STYLE),
                    ], md=6),
                    dbc.Col([
                        html.Label("Warn" if chk["id"] != "AGGREGATE" else "Default warn",
                                   style={**LABEL_STYLE, "fontSize": "11px"}),
                        dbc.Input(id={"type": "lo-check-warn", "index": f"{trans_key}__{chk['id']}"},
                                  type="number", min=0, value=None if no_thresholds else warn,
                                  placeholder="—" if no_thresholds else None,
                                  disabled=(not enabled) or no_thresholds, style=INPUT_STYLE),
                    ], md=2),
                    dbc.Col([
                        html.Label("Crit" if chk["id"] != "AGGREGATE" else "Default crit",
                                   style={**LABEL_STYLE, "fontSize": "11px"}),
                        dbc.Input(id={"type": "lo-check-crit", "index": f"{trans_key}__{chk['id']}"},
                                  type="number", min=0, value=None if no_thresholds else crit,
                                  placeholder="—" if no_thresholds else None,
                                  disabled=(not enabled) or no_thresholds, style=INPUT_STYLE),
                    ], md=2),
                    dbc.Col([
                        html.Label("Unit", style={**LABEL_STYLE, "fontSize": "11px"}),
                        html.Div(dbc.Badge("—" if no_thresholds else chk["unit"], color="secondary",
                                           style={"fontSize": "11px"}), style={"paddingTop": "8px"}),
                    ], md=2),
                ], className="mb-3 align-items-end")
            )

            # AGGREGATE: one row per column present in BOTH layers
            if chk["id"] == "AGGREGATE":
                both, target_only = metric_candidates(columns_of(from_fqn), columns_of(to_fqn))
                if both:
                    check_rows.append(html.Div([
                        html.Label("Columns to reconcile", style={**LABEL_STYLE, "fontSize": "11px"}),
                        _metric_table(trans_key, both, chk_pre.get("metrics"), chk["warn"] if warn is None else warn,
                                      chk["crit"] if crit is None else crit),
                        html.Small(
                            f"{len(both)} numeric column(s) exist in both {from_fqn.split('.')[-1]} and "
                            f"{to_fqn.split('.')[-1]}. AVG is the default for ratios and rates (a SUM of a ratio means nothing)."
                            + (f" Only in the target, so not offered: {', '.join(target_only)}." if target_only else ""),
                            style=MUTED_STYLE),
                    ], className="mb-3"))
                else:
                    check_rows.append(html.Div(
                        "No numeric column exists in both layers, so there is nothing to reconcile by total.",
                        style={**MUTED_STYLE, "marginBottom": "12px"}))

        transition_cards.append(
            html.Div([
                html.Div([
                    dbc.Badge(from_layer, color="secondary", className="me-2", style={"fontSize": "12px"}),
                    html.Span("→ ", style={"color": TEXT_MUTED, "fontSize": "16px"}),
                    dbc.Badge(to_layer, color="info", className="ms-2", style={"fontSize": "12px"}),
                    html.Small(f"  ({to_fqn or '?'})",
                               style={**MUTED_STYLE, "marginLeft": "12px", "wordBreak": "break-all"}),
                ], style={"marginBottom": "16px"}),
                *check_rows,
            ], style={**CARD_STYLE, "marginBottom": "16px"})
        )

    return html.Div([
        html.Div([
            html.H4("Step 2 — Reconciliation Checks",
                    style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "4px"}),
            html.P(f"{len(layers)} layer transition(s) to configure.", style=MUTED_STYLE),
        ], style={"marginBottom": "24px"}),
        *transition_cards,
        _nav_buttons(step=2, show_back=True),
    ])


# ── Step 3 — Review & Confirm ─────────────────────────────────────────────────

def build_step3(source_meta: dict, layers: list, checks: dict) -> html.Div:
    source_fqn = source_meta.get("source_fqn", "—")

    def srow(label, value, color=TEXT_PRIMARY):
        return dbc.Row([
            dbc.Col(html.Small(label, style={**MUTED_STYLE, "fontWeight": "600"}), md=4),
            dbc.Col(html.Span(value, style={"color": color, "fontWeight": "600", "fontSize": "14px",
                                            "wordBreak": "break-all"}), md=8),
        ], className="mb-2")

    def cell(text, color=TEXT_PRIMARY, bold=False):
        return html.Td(str(text), style={**_CELL, "color": color, "fontSize": "13px",
                                         "fontWeight": "600" if bold else "400"})

    layer_rows = []
    for idx, lyr in enumerate(layers):
        from_layer = "BRONZE" if idx == 0 else layers[idx - 1].get("layer_name", "?")
        to_layer   = lyr.get("layer_name", "?")
        trans_key  = f"{from_layer}_{to_layer}"
        trans_chks = checks.get(trans_key, {})
        from_scope = source_meta if idx == 0 else layers[idx - 1]

        simple = []                                   # row count and data presence
        for chk in CHECK_TYPES:
            if chk["id"] == "AGGREGATE" or not trans_chks.get(chk["id"], {}).get("enabled", False):
                continue
            v = trans_chks[chk["id"]]
            simple.append(html.Tr([
                cell(chk["label"], bold=True),
                cell("—" if chk["id"] == "FRESHNESS" else v.get("warn", "—"), "#ffa500", True),
                cell("—" if chk["id"] == "FRESHNESS" else v.get("crit", "—"), "#ff6b6b", True),
            ]))

        metric_rows = []
        agg = trans_chks.get("AGGREGATE", {})
        if agg.get("enabled"):
            for m in agg.get("metrics", []):
                if not m.get("enabled", True):
                    continue
                same = m["source_column"] == m["target_column"]
                metric_rows.append(html.Tr([
                    cell(m["source_column"] if same else f"{m['source_column']} → {m['target_column']}", bold=True),
                    cell(m.get("aggregation", "SUM")), cell(m.get("comparison", "PERCENT")),
                    cell(m.get("warn", "—"), "#ffa500", True), cell(m.get("crit", "—"), "#ff6b6b", True),
                ]))

        def head(*names):
            return html.Thead(html.Tr([html.Th(n, style=_HEAD) for n in names]))

        layer_rows.append(html.Div([
            html.Div([
                dbc.Badge(from_layer, color="secondary", className="me-1"),
                html.Span(" → ", style={"color": TEXT_MUTED}),
                dbc.Badge(to_layer, color="info", className="ms-1"),
                html.Small(f"  {lyr.get('fqn', '?')}", style={**MUTED_STYLE, "marginLeft": "8px", "wordBreak": "break-all"}),
            ], style={"marginBottom": "10px"}),
            srow("Source day / filter", f"{from_scope.get('date_column') or '—'}  |  {from_scope.get('row_filter') or 'no filter'}"),
            srow("Target day / filter", f"{lyr.get('date_column') or '—'}  |  {lyr.get('row_filter') or 'no filter'}"),
            srow("Expected survival", f"{lyr.get('survival_rate', '—')}%"),
            html.Div(html.Table([head("Check", "Warn", "Crit"), html.Tbody(simple)],
                                style={"width": "100%", "borderCollapse": "collapse"}),
                     style={"overflowX": "auto"}) if simple else html.Div(),
            html.Div([
                html.Label(f"Columns reconciled ({len(metric_rows)})",
                           style={**LABEL_STYLE, "fontSize": "11px", "marginTop": "10px"}),
                html.Div(html.Table([head("Column", "Aggregation", "Compare as", "Warn", "Crit"),
                                     html.Tbody(metric_rows)],
                                    style={"width": "100%", "borderCollapse": "collapse"}),
                         style={"overflowX": "auto"}),
            ]) if metric_rows else html.Div(),
        ], style={"padding": "12px", "marginBottom": "8px", "borderBottom": f"1px solid {BORDER_COLOR}"}))

    return html.Div([
        html.Div([
            html.H4("Step 3 — Review & Confirm",
                    style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "4px"}),
            html.P("Review the configuration before registering.", style=MUTED_STYLE),
        ], style={"marginBottom": "24px"}),

        html.Div([
            html.H6("📋 Source Table", style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "16px"}),
            srow("Source", source_fqn),
            srow("Layers", f"{len(layers)}"),
        ], style={**CARD_STYLE, "marginBottom": "16px"}),

        html.Div([
            html.H6("🔗 Layer Transitions & Checks",
                    style={"color": TEXT_HEADING, "fontWeight": "700", "marginBottom": "16px"}),
            *layer_rows,
        ], style={**CARD_STYLE, "marginBottom": "24px"}),

        html.Div([
            dbc.Button("← Back", id="lo-back-3-visible", color="light", outline=True,
                       style={"color": TEXT_PRIMARY, "borderColor": BORDER_COLOR, "marginRight": "12px"}),
            dbc.Button("🚀 Register Layers", id="lo-execute-btn-visible", color="primary", size="lg",
                       style={"fontWeight": "700", "padding": "10px 32px"}),
        ]),
    ])


# ══════════════════════════════════════════════════════════════════════════════
# CALLBACKS
# ══════════════════════════════════════════════════════════════════════════════

# ── Master renderer ───────────────────────────────────────────────────────────

def _collect_layers_from_form(names, ids, catalogs, schemas, tables,
                              survivals, date_cols, row_filters):
    """Gather current Step 1 form state into a layers list."""
    def at(values, i, default=""):
        return (values[i] if i < len(values) else default) or default

    layers = []
    for i in range(len(ids)):
        layers.append({
            "layer_name"   : at(names, i, "SILVER"),
            "catalog"      : at(catalogs, i),
            "schema"       : at(schemas, i),
            "table"        : at(tables, i),
            "fqn"          : ".".join(x for x in (at(catalogs, i), at(schemas, i), at(tables, i)) if x),
            "survival_rate": survivals[i] if i < len(survivals) and survivals[i] is not None else 92,
            "latency"      : 120,
            "date_column"  : at(date_cols, i),
            "row_filter"   : at(row_filters, i),
        })
    return layers


@callback(
    Output("lo-step-content",  "children"),
    Output("lo-progress-bar",  "children"),
    Input("lo-step",           "data"),
    Input("lo-render-trigger", "data"),
    State("lo-source-meta",    "data"),
    State("lo-layers",         "data"),
    State("lo-checks",         "data"),
)
def render_step(step, _trigger, source_meta, layers, checks):
    step = step or 1
    bar  = build_progress_bar(step)

    if step == 1:
        return build_step1(source_meta, layers), bar
    elif step == 2:
        return build_step2(layers, checks, (source_meta or {}).get("source_fqn", "")), bar
    elif step == 3:
        return build_step3(source_meta, layers, checks), bar
    return html.Div("Unknown step"), bar


# ── Add / Remove layer rows ───────────────────────────────────────────────────

_FORM_STATES = [
    State("lo-source-table",                           "value"),
    State("lo-source-datecol",                         "value"),
    State("lo-source-filter",                          "value"),
    State("lo-render-trigger",                         "data"),
    State({"type": "lo-layer-name",     "index": ALL}, "value"),
    State({"type": "lo-layer-name",     "index": ALL}, "id"),
    State({"type": "lo-layer-catalog",  "index": ALL}, "value"),
    State({"type": "lo-layer-schema",   "index": ALL}, "value"),
    State({"type": "lo-layer-table",    "index": ALL}, "value"),
    State({"type": "lo-layer-survival", "index": ALL}, "value"),
    State({"type": "lo-layer-datecol",  "index": ALL}, "value"),
    State({"type": "lo-layer-filter",   "index": ALL}, "value"),
]


def _source_meta(source_fqn, source_datecol, source_filter) -> dict:
    meta = {"source_fqn": source_fqn} if source_fqn else {}
    if meta:
        meta["date_column"] = source_datecol or ""
        meta["row_filter"] = source_filter or ""
    return meta


@callback(
    Output("lo-layers",          "data", allow_duplicate=True),
    Output("lo-source-meta",     "data", allow_duplicate=True),
    Output("lo-render-trigger",  "data", allow_duplicate=True),
    Input("lo-add-layer-btn",    "n_clicks"),
    *_FORM_STATES,
    prevent_initial_call=True,
)
def add_layer(n, source_fqn, source_datecol, source_filter, trigger,
              names, ids, catalogs, schemas, tables, survivals, date_cols, row_filters):
    if not n:
        raise dash.exceptions.PreventUpdate
    layers = _collect_layers_from_form(
        names, ids, catalogs, schemas, tables, survivals, date_cols, row_filters)
    # Pick next sensible default name
    used = {l["layer_name"] for l in layers}
    new_name = "GOLD"
    for candidate in LAYER_NAMES:
        if candidate not in used and candidate != "BRONZE":
            new_name = candidate
            break
    layers.append({
        "layer_name": new_name, "catalog": "", "schema": "", "table": "", "fqn": "",
        "survival_rate": 92, "latency": 120, "date_column": "", "row_filter": "",
    })
    return layers, _source_meta(source_fqn, source_datecol, source_filter), (trigger or 0) + 1


@callback(
    Output("lo-layers",          "data", allow_duplicate=True),
    Output("lo-source-meta",     "data", allow_duplicate=True),
    Output("lo-render-trigger",  "data", allow_duplicate=True),
    Input({"type": "lo-remove-layer", "index": ALL},   "n_clicks"),
    *_FORM_STATES,
    prevent_initial_call=True,
)
def remove_layer(clicks, source_fqn, source_datecol, source_filter, trigger,
                 names, ids, catalogs, schemas, tables, survivals, date_cols, row_filters):
    if not clicks or not any(clicks):
        raise dash.exceptions.PreventUpdate
    layers = _collect_layers_from_form(
        names, ids, catalogs, schemas, tables, survivals, date_cols, row_filters)
    # Find which button was clicked
    triggered_id = ctx.triggered_id
    if isinstance(triggered_id, dict):
        rm_idx = triggered_id["index"]
        if 0 <= rm_idx < len(layers) and len(layers) > 1:
            layers.pop(rm_idx)
    return layers, _source_meta(source_fqn, source_datecol, source_filter), (trigger or 0) + 1


# ── Load registered tables (source dropdown) ──────────────────────────────────

@callback(
    Output("lo-source-table", "options"),
    Input("lo-source-table",  "id"),
)
def load_source_tables(_):
    try:
        df = execute_query(f"""
            SELECT fully_qualified_name
            FROM {PREFIX}uc1_table_registry_b
            WHERE is_active = true
            ORDER BY fully_qualified_name
        """)
        if df.empty:
            return []
        return [
            {"label": r, "value": r}
            for r in df["fully_qualified_name"].tolist()
        ]
    except Exception as e:
        logger.error(f"load_source_tables: {e}")
        return []


# ── Load catalogs for layer target ────────────────────────────────────────────

@callback(
    Output({"type": "lo-layer-catalog", "index": MATCH}, "options"),
    Input({"type": "lo-layer-catalog",  "index": MATCH}, "id"),
)
def load_layer_catalogs(_):
    try:
        df = execute_query("SHOW CATALOGS")
        if df.empty:
            return []
        col = _find_col(df, ["catalog", "catalogName", "namespace"])
        return [{"label": r, "value": r} for r in df[col].tolist()]
    except Exception as e:
        logger.error(f"load_layer_catalogs: {e}")
        return []


@callback(
    Output({"type": "lo-layer-schema", "index": MATCH}, "options"),
    Input({"type": "lo-layer-catalog",  "index": MATCH}, "value"),
    Input({"type": "lo-layer-schema",   "index": MATCH}, "id"),
)
def load_layer_schemas(catalog, _):
    if not catalog:
        return []
    try:
        validate_identifier(catalog)
        df = execute_query(f"SHOW SCHEMAS IN {catalog}")
        if df.empty:
            return []
        col = _find_col(df, ["databaseName", "namespace", "schema"])
        return [{"label": r, "value": r} for r in df[col].tolist()]
    except Exception as e:
        logger.error(f"load_layer_schemas: {e}")
        return []


@callback(
    Output({"type": "lo-layer-table", "index": MATCH}, "options"),
    Input({"type": "lo-layer-schema",  "index": MATCH}, "value"),
    Input({"type": "lo-layer-table",   "index": MATCH}, "id"),
    State({"type": "lo-layer-catalog", "index": MATCH}, "value"),
)
def load_layer_tables(schema, _, catalog):
    if not schema or not catalog:
        return []
    try:
        validate_identifier(catalog)
        validate_identifier(schema)
        df = execute_query(f"SHOW TABLES IN {catalog}.{schema}")
        if df.empty:
            return []
        col = _find_col(df, ["tableName", "table_name", "table"],
                        fallback_idx=1)
        return [{"label": r, "value": r} for r in df[col].tolist()]
    except Exception as e:
        logger.error(f"load_layer_tables: {e}")
        return []


# ── Business date column + row filter: options and sensible defaults ──────────

def _scope_for_table(fqn, current_col, current_filter):
    """(options, date column, row filter): keep what the user already has when it fits this table."""
    columns = _describe_columns(fqn)
    if not columns:
        return [], None, current_filter or ""
    names = [n for n, _ in columns]
    date_like = _date_like_columns(columns)
    options = [{"label": n, "value": n} for n in date_like]
    if current_col and current_col in names:
        if current_col not in date_like:
            options.append({"label": current_col, "value": current_col})
        return options, current_col, current_filter or ""
    chosen, row_filter = suggest_scope(fqn.split(".")[-1], columns)
    return options, chosen, row_filter


@callback(
    Output("lo-source-datecol", "options"),
    Output("lo-source-datecol", "value"),
    Output("lo-source-filter",  "value"),
    Input("lo-source-table",    "value"),
    State("lo-source-datecol",  "value"),
    State("lo-source-filter",   "value"),
)
def load_source_scope(fqn, current_col, current_filter):
    if not fqn:
        return [], None, ""
    return _scope_for_table(fqn, current_col, current_filter)


@callback(
    Output({"type": "lo-layer-datecol", "index": MATCH}, "options"),
    Output({"type": "lo-layer-datecol", "index": MATCH}, "value"),
    Output({"type": "lo-layer-filter",  "index": MATCH}, "value"),
    Input({"type": "lo-layer-table",    "index": MATCH}, "value"),
    State({"type": "lo-layer-catalog",  "index": MATCH}, "value"),
    State({"type": "lo-layer-schema",   "index": MATCH}, "value"),
    State({"type": "lo-layer-datecol",  "index": MATCH}, "value"),
    State({"type": "lo-layer-filter",   "index": MATCH}, "value"),
)
def load_layer_scope(table, catalog, schema, current_col, current_filter):
    if not (table and catalog and schema):
        return [], None, ""
    return _scope_for_table(f"{catalog}.{schema}.{table}", current_col, current_filter)


# ── Bridge callbacks (visible → hidden) ───────────────────────────────────────

for _step in [1, 2]:
    callback(
        Output(f"lo-next-{_step}", "n_clicks"),
        Input(f"lo-next-{_step}-visible", "n_clicks"),
        prevent_initial_call=True,
    )(lambda n: n)

for _step in [2, 3]:
    callback(
        Output(f"lo-back-{_step}", "n_clicks"),
        Input(f"lo-back-{_step}-visible", "n_clicks"),
        prevent_initial_call=True,
    )(lambda n: n)

callback(
    Output("lo-execute-btn", "n_clicks"),
    Input("lo-execute-btn-visible", "n_clicks"),
    prevent_initial_call=True,
)(lambda n: n)


# ── Next Step 1 → 2 ──────────────────────────────────────────────────────────

@callback(
    Output("lo-step",        "data",     allow_duplicate=True),
    Output("lo-source-meta", "data",     allow_duplicate=True),
    Output("lo-layers",      "data",     allow_duplicate=True),
    Output("lo-alert",       "children", allow_duplicate=True),
    Input("lo-next-1",       "n_clicks"),
    *_FORM_STATES,
    prevent_initial_call=True,
)
def next_step1(n, source_fqn, source_datecol, source_filter, _trigger,
               names, ids, catalogs, schemas, tables, survivals, date_cols, row_filters):
    if not n:
        raise dash.exceptions.PreventUpdate

    def stop(message):
        return dash.no_update, dash.no_update, dash.no_update, error_alert(message)

    if not source_fqn:
        return stop("Please select a source table.")
    if not source_datecol:
        return stop("Please pick the business date column of the source table.")
    try:
        source_filter = validate_row_filter(source_filter)
    except ValueError as e:
        return stop(f"Source table: {e}")

    layers = _collect_layers_from_form(
        names, ids, catalogs, schemas, tables, survivals, date_cols, row_filters)
    for i, lyr in enumerate(layers):
        label = f"Layer {i + 1} ({lyr['layer_name']})"
        if not all([lyr["catalog"], lyr["schema"], lyr["table"]]):
            return stop(f"{label}: please fill catalog, schema, and table.")
        if not lyr["date_column"]:
            return stop(f"{label}: please pick the business date column.")
        try:
            lyr["row_filter"] = validate_row_filter(lyr["row_filter"])
        except ValueError as e:
            return stop(f"{label}: {e}")
        try:
            survival = float(lyr["survival_rate"])
        except (TypeError, ValueError):
            return stop(f"{label}: the expected survival must be a number between 0 and 100.")
        if not 0 <= survival <= 100:
            return stop(f"{label}: the expected survival must be between 0 and 100.")
        lyr["survival_rate"] = survival

    return 2, {"source_fqn": source_fqn, "date_column": source_datecol, "row_filter": source_filter}, layers, html.Div()


# ── Back 2 → 1 ────────────────────────────────────────────────────────────────

@callback(
    Output("lo-step",  "data", allow_duplicate=True),
    Output("lo-alert", "children", allow_duplicate=True),
    Input("lo-back-2", "n_clicks"),
    prevent_initial_call=True,
)
def back_step2(n):
    if not n:
        raise dash.exceptions.PreventUpdate
    return 1, html.Div()


# ── Next Step 2 → 3 ──────────────────────────────────────────────────────────

_METRIC_STATE_TYPES = ["lo-metric-enabled", "lo-metric-agg", "lo-metric-cmp", "lo-metric-warn", "lo-metric-crit"]


def _num(value, default=0.0):
    try:
        return float(value) if value is not None and value != "" else default
    except (TypeError, ValueError):
        return default


def collect_metrics(states: dict) -> dict:
    """
    {trans_key: [metric dicts]} from the metric rows of Step 2. `states` maps a component type to
    {index: value}; the index is "<transition>||<source column>||<target column>".
    """
    out = {}
    for index in states.get("lo-metric-enabled", {}):
        trans_key, source_column, target_column = index.split("||")
        out.setdefault(trans_key, []).append({
            "source_column": source_column,
            "target_column": target_column,
            "enabled"      : bool(states["lo-metric-enabled"].get(index)),
            "aggregation"  : states["lo-metric-agg"].get(index) or "SUM",
            "comparison"   : states["lo-metric-cmp"].get(index) or "PERCENT",
            "warn"         : _num(states["lo-metric-warn"].get(index)),
            "crit"         : _num(states["lo-metric-crit"].get(index)),
        })
    return out


@callback(
    Output("lo-step",   "data",     allow_duplicate=True),
    Output("lo-checks", "data",     allow_duplicate=True),
    Output("lo-alert",  "children", allow_duplicate=True),
    Input("lo-next-2",  "n_clicks"),
    State({"type": "lo-check-enabled", "index": ALL}, "value"),
    State({"type": "lo-check-enabled", "index": ALL}, "id"),
    State({"type": "lo-check-warn",    "index": ALL}, "value"),
    State({"type": "lo-check-crit",    "index": ALL}, "value"),
    State({"type": "lo-metric-enabled", "index": ALL}, "value"),
    State({"type": "lo-metric-enabled", "index": ALL}, "id"),
    State({"type": "lo-metric-agg",     "index": ALL}, "value"),
    State({"type": "lo-metric-cmp",     "index": ALL}, "value"),
    State({"type": "lo-metric-warn",    "index": ALL}, "value"),
    State({"type": "lo-metric-crit",    "index": ALL}, "value"),
    State("lo-checks",                 "data"),
    prevent_initial_call=True,
)
def next_step2(n, en_vals, en_ids, warn_vals, crit_vals,
               m_en, m_ids, m_agg, m_cmp, m_warn, m_crit, existing_checks):
    if not n:
        raise dash.exceptions.PreventUpdate

    checks = {}
    for i, id_dict in enumerate(en_ids):
        key = id_dict["index"]          # e.g. "BRONZE_SILVER__ROW_COUNT"
        trans_key, chk_id = key.split("__")
        checks.setdefault(trans_key, {})[chk_id] = {
            "enabled": bool(en_vals[i]) if i < len(en_vals) else False,
            "warn"   : _num(warn_vals[i] if i < len(warn_vals) else None),
            "crit"   : _num(crit_vals[i] if i < len(crit_vals) else None),
        }

    # metric rows, matched by their index (never by list position)
    by_type = {t: {} for t in _METRIC_STATE_TYPES}
    for i, id_dict in enumerate(m_ids or []):
        idx = id_dict["index"]
        for t, values in zip(_METRIC_STATE_TYPES, (m_en, m_agg, m_cmp, m_warn, m_crit)):
            by_type[t][idx] = values[i] if i < len(values) else None
    metrics = collect_metrics(by_type)

    for trans_key, rows in metrics.items():
        agg = checks.get(trans_key, {}).get("AGGREGATE")
        if agg is None:
            continue
        agg["metrics"] = rows
        if agg["enabled"] and not any(r["enabled"] for r in rows):
            return dash.no_update, dash.no_update, error_alert(
                f"{trans_key.replace('_', ' → ')}: Aggregate Reconciliation is on but no column is selected. "
                f"Switch a column on, or switch the check off.")
        for r in rows:
            if r["enabled"] and r["warn"] > r["crit"]:
                return dash.no_update, dash.no_update, error_alert(
                    f"{trans_key.replace('_', ' → ')}: {r['source_column']} has a warning above its critical threshold.")

    return 3, checks, html.Div()


# ── Back 3 → 2 ────────────────────────────────────────────────────────────────

@callback(
    Output("lo-step",  "data", allow_duplicate=True),
    Output("lo-alert", "children", allow_duplicate=True),
    Input("lo-back-3", "n_clicks"),
    prevent_initial_call=True,
)
def back_step3(n):
    if not n:
        raise dash.exceptions.PreventUpdate
    return 2, html.Div()


# ── Execute ───────────────────────────────────────────────────────────────────

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def deactivate_previous_sql(table_name: str, id_column: str, keep_ids) -> str:
    """
    UPDATE that switches off every active row of this source except the rows just inserted. Selecting by id
    (not by time) keeps it free of timestamp bind parameters and makes a repeated save replace, not add.
    """
    ids = [str(i) for i in (keep_ids or [])]
    bad = [i for i in ids if not _UUID_RE.match(i)]
    if bad:
        raise ValueError(f"unexpected row id(s): {bad[:3]}")
    keep = f"\n          AND {id_column} NOT IN ({', '.join(repr(i) for i in ids)})" if ids else ""
    return (
        f"UPDATE {PREFIX}{table_name}\n"
        f"        SET is_active = false\n"
        f"        WHERE source_fully_qualified_name = :fqn\n"
        f"          AND is_active = true{keep}"
    )


def _enabled_metrics(checks: dict, trans_key: str) -> list:
    agg = (checks.get(trans_key) or {}).get("AGGREGATE") or {}
    return [m for m in agg.get("metrics", []) if m.get("enabled", True)] if agg.get("enabled") else []


def build_layer_rows(source_fqn: str, source_meta: dict, layers: list, checks: dict, has_filter: bool):
    """Rows for uc2_layer_registry_b: the source (BRONZE) first, then each downstream layer."""
    columns = (["layer_id", "source_fully_qualified_name", "layer_name", "layer_fully_qualified_name",
                "layer_catalog", "layer_schema", "layer_table", "business_date_column"]
               + (["row_filter"] if has_filter else [])
               + ["expected_survival_rate", "expected_latency_minutes", "reconciliation_metrics",
                  "is_active", "registered_timestamp", "registered_by"])
    entries = [{"name": "BRONZE", "fqn": source_fqn, "date": source_meta.get("date_column"),
                "filter": source_meta.get("row_filter"), "survival": 1.0, "latency": 0, "metrics": None}]
    for idx, lyr in enumerate(layers):
        from_layer = "BRONZE" if idx == 0 else layers[idx - 1]["layer_name"]
        metrics = [m["source_column"] for m in _enabled_metrics(checks, f"{from_layer}_{lyr['layer_name']}")]
        entries.append({"name": lyr["layer_name"], "fqn": lyr["fqn"], "date": lyr.get("date_column"),
                        "filter": lyr.get("row_filter"), "survival": float(lyr.get("survival_rate", 92)) / 100.0,
                        "latency": int(lyr.get("latency", 120)), "metrics": json.dumps(metrics)})
    sql_rows, params, ids = [], {"source_fqn": source_fqn}, []
    for i, e in enumerate(entries):
        parts = e["fqn"].split(".")
        values = {
            "layer_id": f":layer_id_{i}", "source_fully_qualified_name": ":source_fqn",
            "layer_name": f":layer_name_{i}", "layer_fully_qualified_name": f":layer_fqn_{i}",
            "layer_catalog": f":layer_catalog_{i}", "layer_schema": f":layer_schema_{i}",
            "layer_table": f":layer_table_{i}", "business_date_column": f":business_date_column_{i}",
            "row_filter": f":row_filter_{i}", "expected_survival_rate": f":survival_{i}",
            "expected_latency_minutes": f":latency_{i}", "reconciliation_metrics": f":recon_metrics_{i}",
            "is_active": "true", "registered_timestamp": "current_timestamp()", "registered_by": "'layer_wizard'",
        }
        sql_rows.append("(" + ", ".join(values[c] for c in columns) + ")")
        layer_id = str(uuid.uuid4())
        ids.append(layer_id)
        params.update({
            f"layer_id_{i}": layer_id, f"layer_name_{i}": e["name"], f"layer_fqn_{i}": e["fqn"],
            f"layer_catalog_{i}": parts[0], f"layer_schema_{i}": parts[1], f"layer_table_{i}": parts[2],
            f"business_date_column_{i}": e["date"] or None, f"row_filter_{i}": (e["filter"] or "").strip() or None,
            f"survival_{i}": e["survival"], f"latency_{i}": e["latency"], f"recon_metrics_{i}": e["metrics"],
        })
    if not has_filter:
        for i in range(len(entries)):
            params.pop(f"row_filter_{i}", None)
    return columns, sql_rows, params, ids


def build_metric_rows(source_fqn: str, checks: dict, with_choices: bool):
    """Rows for uc2_reconciliation_metric_config_b: row count, data presence, and one row per chosen column."""
    columns = (["metric_config_id", "source_fully_qualified_name", "from_layer", "to_layer", "check_type",
                "metric_name", "source_column", "target_column"]
               + (["aggregation", "comparison"] if with_choices else [])
               + ["warning_threshold", "critical_threshold", "threshold_unit", "is_active", "display_order",
                  "created_timestamp", "created_by"])
    rows, params, ids = [], {"source_fqn": source_fqn}, []

    def add(from_layer, to_layer, check_type, metric_name, source_column, target_column, aggregation,
            comparison, warn, crit, unit, order):
        i = len(rows)
        values = {
            "metric_config_id": f":metric_config_id_{i}", "source_fully_qualified_name": ":source_fqn",
            "from_layer": f":from_layer_{i}", "to_layer": f":to_layer_{i}", "check_type": f"'{check_type}'",
            "metric_name": f":metric_name_{i}", "source_column": f":source_column_{i}",
            "target_column": f":target_column_{i}", "aggregation": f":aggregation_{i}",
            "comparison": f":comparison_{i}", "warning_threshold": f":warning_threshold_{i}",
            "critical_threshold": f":critical_threshold_{i}", "threshold_unit": f"'{unit}'",
            "is_active": "true", "display_order": str(int(order)),
            "created_timestamp": "current_timestamp()", "created_by": "'layer_wizard'",
        }
        rows.append("(" + ", ".join(values[c] for c in columns) + ")")
        metric_id = str(uuid.uuid4())
        ids.append(metric_id)
        params.update({
            f"metric_config_id_{i}": metric_id, f"from_layer_{i}": from_layer, f"to_layer_{i}": to_layer,
            f"metric_name_{i}": metric_name, f"source_column_{i}": source_column, f"target_column_{i}": target_column,
            f"aggregation_{i}": aggregation, f"comparison_{i}": comparison,
            f"warning_threshold_{i}": float(warn), f"critical_threshold_{i}": float(crit),
        })

    for trans_key, trans_checks in checks.items():
        from_layer, to_layer = trans_key.split("_")[:2]
        if trans_checks.get("ROW_COUNT", {}).get("enabled"):
            rc = trans_checks["ROW_COUNT"]
            add(from_layer, to_layer, "ROW_COUNT", "row_count_survival_rate", None, None, None, None,
                rc.get("warn", 5), rc.get("crit", 10), "PERCENTAGE", 1)
        if trans_checks.get("FRESHNESS", {}).get("enabled"):
            add(from_layer, to_layer, "FRESHNESS", f"{to_layer.lower()}_data_presence", None, None, None, None,
                0, 0, "MINUTES", 99)
        for order, m in enumerate(_enabled_metrics(checks, trans_key), start=2):
            add(from_layer, to_layer, "AGGREGATE", m["source_column"], m["source_column"], m["target_column"],
                m.get("aggregation", "SUM"), m.get("comparison", "PERCENT"), m.get("warn", 2), m.get("crit", 5),
                "COUNT" if m.get("comparison") == "ABSOLUTE" else "PERCENTAGE", order)
    if not with_choices:
        for i in range(len(rows)):
            params.pop(f"aggregation_{i}", None)
            params.pop(f"comparison_{i}", None)
    return columns, rows, params, ids


@callback(
    Output("lo-exec-modal", "is_open"),
    Output("lo-exec-body",  "children"),
    Input("lo-execute-btn", "n_clicks"),
    State("lo-source-meta", "data"),
    State("lo-layers",      "data"),
    State("lo-checks",      "data"),
    background=True,
    prevent_initial_call=True,
)
def execute_onboarding(n, source_meta, layers, checks):
    if not n:
        raise dash.exceptions.PreventUpdate

    source_fqn = source_meta.get("source_fqn", "")
    steps = []
    all_ok = True

    # A single shared connection for the whole run (each separate call costs about a second).
    conn = get_connection()

    # ── Schema: the Agent 2 columns must exist before anything is written ──
    try:
        added = ensure_agent2_schema(conn)
        steps.append({"label": "Agent 2 tables ready", "state": "done",
                      "detail": f"{len(added)} column(s) added" if added else "already up to date"})
    except Exception as e:
        steps.append({"label": "Agent 2 tables ready", "state": "error", "detail": str(e)[:160]})
        conn.close()
        return True, _result_body(steps, False)

    # ── Register layers ───────────────────────────────────────────────────
    layer_ids, check_ids, metric_ids = [], [], []
    layer_ok = check_ok = metric_ok = True
    try:
        columns, sql_rows, params, layer_ids = build_layer_rows(
            source_fqn, source_meta, layers, checks, "row_filter" in table_columns(f"{PREFIX}uc2_layer_registry_b"))
        execute_write(f"INSERT INTO {PREFIX}uc2_layer_registry_b ({', '.join(columns)}) VALUES {', '.join(sql_rows)}",
                      params, conn=conn)
        steps.append({"label": "Layers registered", "state": "done", "detail": f"{len(sql_rows)} layers"})
    except Exception as e:
        layer_ok = False
        steps.append({"label": "Layers registered", "state": "error", "detail": str(e)[:160]})

    # ── Register check configs ────────────────────────────────────────────
    chk_rows, chk_params = [], {"source_fqn": source_fqn}
    for trans_key, trans_checks in checks.items():
        from_layer, to_layer = trans_key.split("_")[:2]
        for chk_id, cfg in trans_checks.items():
            if not cfg.get("enabled", False):
                continue
            i = len(chk_rows)
            chk_rows.append(f"""(
                :layer_check_config_id_{i}, :source_fqn, :from_layer_{i}, :to_layer_{i}, :check_type_{i},
                :default_warning_threshold_{i}, :default_critical_threshold_{i}, :threshold_unit_{i},
                true, current_timestamp(), 'layer_wizard'
            )""")
            check_ids.append(str(uuid.uuid4()))
            chk_params.update({
                f"layer_check_config_id_{i}": check_ids[-1], f"from_layer_{i}": from_layer, f"to_layer_{i}": to_layer,
                f"check_type_{i}": chk_id,
                f"default_warning_threshold_{i}": float(cfg.get("warn", 0)),
                f"default_critical_threshold_{i}": float(cfg.get("crit", 0)),
                f"threshold_unit_{i}": next(c["unit"] for c in CHECK_TYPES if c["id"] == chk_id),
            })
    if chk_rows:
        try:
            execute_write(
                f"""
                INSERT INTO {PREFIX}uc2_layer_check_config_b (
                    layer_check_config_id, source_fully_qualified_name, from_layer, to_layer, check_type,
                    default_warning_threshold, default_critical_threshold, threshold_unit, is_active,
                    created_timestamp, created_by
                ) VALUES {", ".join(chk_rows)}
                """, chk_params, conn=conn)
            steps.append({"label": "Check configs created", "state": "done", "detail": f"{len(chk_rows)} checks"})
        except Exception as e:
            check_ok = False
            steps.append({"label": "Check configs created", "state": "error", "detail": str(e)[:160]})

    # ── Register metric configs: row count, data presence, one row per chosen column ──
    try:
        has_choices = {"aggregation", "comparison"} <= table_columns(f"{PREFIX}uc2_reconciliation_metric_config_b")
        columns, met_rows, met_params, metric_ids = build_metric_rows(source_fqn, checks, has_choices)
        if met_rows:
            execute_write(
                f"INSERT INTO {PREFIX}uc2_reconciliation_metric_config_b ({', '.join(columns)}) "
                f"VALUES {', '.join(met_rows)}", met_params, conn=conn)
        steps.append({"label": "Metric configs created", "state": "done", "detail": f"{len(met_rows)} metrics"})
    except Exception as e:
        metric_ok = False
        steps.append({"label": "Metric configs created", "state": "error", "detail": str(e)[:160]})

    # ── Replace the previous configuration (only after every insert worked) ──
    if layer_ok and check_ok and metric_ok:
        try:
            for table_name, id_column, keep in (
                ("uc2_layer_registry_b", "layer_id", layer_ids),
                ("uc2_layer_check_config_b", "layer_check_config_id", check_ids),
                ("uc2_reconciliation_metric_config_b", "metric_config_id", metric_ids),
            ):
                execute_write(deactivate_previous_sql(table_name, id_column, keep), {"fqn": source_fqn}, conn=conn)
            steps.append({"label": "Replaced previous configuration", "state": "done",
                          "detail": "older layers, checks and metrics of this source are switched off"})
        except Exception as e:
            logger.error(f"deactivating the previous layer configuration failed for {source_fqn}: {e}")
            steps.append({"label": "Replaced previous configuration", "state": "error",
                          "detail": f"the new configuration is saved but the old one is still active: {str(e)[:140]}"})
    else:
        steps.append({"label": "Replaced previous configuration", "state": "error",
                      "detail": "skipped because an insert failed; nothing was switched off"})

    all_ok = all(st["state"] == "done" for st in steps)
    conn.close()
    return True, _result_body(steps, all_ok)


def _result_body(steps: list, all_ok: bool):
    step_items = []
    for st in steps:
        icon  = "✅" if st["state"] == "done" else "❌"
        color = STEP_COMPLETE if st["state"] == "done" else "#ff6b6b"
        step_items.append(
            html.Div([
                html.Span(icon, style={"marginRight": "10px", "fontSize": "18px"}),
                html.Span(st["label"], style={"fontWeight": "600", "color": color, "marginRight": "12px"}),
                html.Small(st["detail"], style=MUTED_STYLE),
            ], style={"padding": "8px 0", "borderBottom": f"1px solid {BORDER_COLOR}"})
        )
    return html.Div([
        html.H5("✅ Layer onboarding complete!" if all_ok else "⚠️ Completed with errors",
                style={"color": STEP_COMPLETE if all_ok else "#ffa500", "marginBottom": "16px"}),
        *step_items,
    ])


# ── Close modal ───────────────────────────────────────────────────────────────

@callback(
    Output("lo-exec-modal", "is_open", allow_duplicate=True),
    Input("lo-exec-close",  "n_clicks"),
    prevent_initial_call=True,
)
def close_modal(n):
    return False
