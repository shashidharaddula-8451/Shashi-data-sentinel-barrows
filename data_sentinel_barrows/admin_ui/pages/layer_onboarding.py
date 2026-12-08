# pages/layer_onboarding.py
# Agent 2 — Layer Reconciliation Onboarding Wizard

import dash
from dash import dcc, html, Input, Output, State, callback, ALL, ctx, MATCH
import dash_bootstrap_components as dbc
from db.connection import (execute_query, execute_write, validate_identifier, get_connection,
                           ensure_job, start_job_run, JOB_NAMES, JOB_SCHEDULE_TEXT)
from config.settings import TARGET_CATALOG, TARGET_SCHEMA, THRESHOLD_UNITS
from components.alerts import error_alert, warning_alert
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
REQUIRED_LAYERS = ["SILVER", "GOLD"]          # every registration compares BRONZE→SILVER and SILVER→GOLD
DEFAULT_LAYER_CATALOG = "comms_media_prd"
DEFAULT_LAYER_SCHEMA  = "exposure_data_asset"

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
        "description": "SUM comparison of numeric columns across layers",
        "default_on" : True,
        "warn"       : 2,
        "crit"       : 5,
        "unit"       : "PERCENTAGE",
    },
    {
        "id"         : "FRESHNESS",                   # stored name; shown to the user as "Data Present"
        "label"      : "Data Present",
        "description": "Checks that each layer has rows for the business date",
        "default_on" : True,
        "warn"       : None,
        "crit"       : None,
        "unit"       : "NONE",
    },
]
SNAPSHOT = "__SNAPSHOT__"      # saved in business_date_column: no day column, compare the current rows of the table
# Load times and record dates are never the day a row belongs to (Agent 1 uses __START_AT for arrival checks only).
NOT_A_BUSINESS_DAY = {"__start_at", "__end_at", "_commit_timestamp", "updated", "created", "start_date", "end_date",
                      "updated_at", "created_at", "update_date", "create_date", "ingested_at", "load_timestamp"}
_NEVER_BY_ENDING = ("updated", "_at")       # media_updated, loaded_at ...: write times, not the day a row belongs to
NO_OVERALL_THRESHOLDS = ("AGGREGATE", "FRESHNESS")      # each aggregate column has its own; data-present has none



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
        dcc.Store(id="lo-mode",          data={}),      # {"modify": True, "source": fqn} while editing a saved config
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

_NUMERIC_TYPES = {"INT", "INTEGER", "BIGINT", "SMALLINT", "TINYINT", "LONG", "SHORT",
                  "FLOAT", "DOUBLE", "REAL", "DECIMAL", "DEC", "NUMERIC"}
# Columns that describe the pipeline, not the data: never offered for an aggregate comparison.
_METADATA_COLUMNS = {"_commit_version", "_commit_timestamp", "_change_type", "_rescued_data",
                     "__start_at", "__end_at"}
# A SUM of a ratio or a rate means nothing, so these start switched off.
_RATIO_NAME = re.compile(r"(percent|pct|rate|ratio|share|score|average|avg|mean|frequency|sov|uptime)", re.I)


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


_DAY_NAME = re.compile(r"^date$|^date_|_date$", re.I)       # "date" as a word: measurement_date yes, media_updated no
SETTLED_DAYS_AGO = 7            # the day used to test a candidate: old enough to be complete


def day_column_candidates(columns: list) -> list:
    """[(name, type)] that can hold the business day: DATE / TIMESTAMP columns and text columns with 'date' in
    the name. Load times and record dates (see NOT_A_BUSINESS_DAY) are never offered."""
    found = []
    for name, dtype in columns or []:
        low = str(name).lower()
        if low in NOT_A_BUSINESS_DAY or low.endswith(_NEVER_BY_ENDING):
            continue
        base = _base_type(dtype)
        if base in ("DATE", "TIMESTAMP", "TIMESTAMP_NTZ") or (base == "STRING" and _DAY_NAME.search(str(name))):
            found.append((name, dtype))
    return found


def suggest_day_column(columns: list, prefer: str = None):
    """The candidate to pre-select, or None (the table has no business day: snapshot). A column named like the
    one chosen for the previous layer wins; then a DATE type, then a name with 'date', then a timestamp."""
    def rank(item):
        name, dtype = item
        base = _base_type(dtype)
        return (0 if prefer and name.lower() == prefer.lower() else 1,
                0 if base == "DATE" else 1,
                0 if _DAY_NAME.search(name) else 1,
                0 if base.startswith("TIMESTAMP") else 1, name)
    candidates = sorted(day_column_candidates(columns), key=rank)
    return candidates[0][0] if candidates else None


def day_column_options(columns: list, recommended: str = None, current: str = None) -> tuple:
    """(dropdown options, selected value). A kept choice wins; otherwise the suggestion; otherwise snapshot."""
    options = [{"label": f"{n} ({_base_type(d)})" + ("  ★ suggested" if n == recommended else ""), "value": n}
               for n, d in day_column_candidates(columns)]
    options.append({"label": "Snapshot (no date)", "value": SNAPSHOT})
    values = {o["value"] for o in options}
    if current and current not in values:
        options.insert(0, {"label": f"{current}  (current setting)", "value": current})
        values.add(current)
    selected = current if current in values else (recommended or SNAPSHOT)
    return options, selected


def _quote(fqn: str) -> str:
    return ".".join("`" + part.replace("`", "``") + "`" for part in fqn.split("."))


def day_row_count(fqn: str, column: str, columns: list, day) -> int:
    """Rows of one day of a layer table (history tables: current rows only), by the same rule the notebook uses."""
    names = {str(n).lower(): n for n, _ in columns}
    if column.lower() not in names:
        raise ValueError(f"{column} is not a column of {fqn}")
    sql = f"SELECT count(*) AS n FROM {_quote(validate_identifier(fqn))} WHERE CAST(`{names[column.lower()]}` AS DATE) = '{day}'"
    if "__start_at" in names and "__end_at" in names:
        sql += f" AND `{names['__end_at']}` IS NULL"
    df = execute_query(sql)
    return int(df.iloc[0]["n"]) if df is not None and len(df) else 0


def day_column_box(fqn: str, column: str, source_fqn: str = "", source_column: str = ""):
    """Why this column? Green: the same day lines up with the source. Amber: it does not. Grey: no business day."""
    if not column or not fqn:
        return html.Div()
    if column == SNAPSHOT:
        return dbc.Alert([html.Strong("Snapshot: no business day column"),
                          html.Div("This table is a list (for example placements), not daily events. Every run compares "
                                   "the current rows of the whole table (history tables: __END_AT IS NULL).",
                                   style={"fontSize": "13px"})], color="secondary", className="mt-2 mb-0")
    day = date.today() - timedelta(days=SETTLED_DAYS_AGO)
    try:
        columns = _describe_columns(fqn)
        mine = day_row_count(fqn, column, columns, day)
        if not source_fqn or not source_column or source_column == SNAPSHOT or source_fqn == fqn:
            return dbc.Alert([html.Strong(f"{column} splits the data into days"),
                              html.Div(f"On {day} this table has {mine:,} rows.", style={"fontSize": "13px"})],
                             color="success" if mine else "warning", className="mt-2 mb-0")
        theirs = day_row_count(source_fqn, source_column, _describe_columns(source_fqn), day)
    except Exception as e:
        logger.warning(f"day_column_box({fqn}, {column}): {e}")
        return warning_alert(f"Could not test '{column}': {str(e)[:160]}")
    gap = abs(mine - theirs) / theirs * 100 if theirs else (0 if not mine else 100)
    if mine and gap <= 5:
        return dbc.Alert([html.Strong(f"✓ {column} splits the data into days"),
                          html.Div(f"On {day} this layer has {mine:,} rows and the source ({source_column}) has {theirs:,}, "
                                   f"so the same day lines up across layers.", style={"fontSize": "13px"})],
                         color="success", className="mt-2 mb-0")
    return dbc.Alert([html.Strong(f"⚠ {column} may not be the right column"),
                      html.Div(f"On {day} this layer has {mine:,} rows and the source ({source_column}) has {theirs:,}: "
                               f"they differ by {gap:.0f}%. Check that this is the right column.",
                               style={"fontSize": "13px"})], color="warning", className="mt-2 mb-0")


def _is_metric_column(name: str, dtype: str) -> bool:
    low = str(name).lower()
    if _base_type(dtype) not in _NUMERIC_TYPES or low in _METADATA_COLUMNS:
        return False
    is_id = low == "id" or low.endswith("_id") or bool(re.search(r"[a-z]Id$", str(name)))     # id, store_id, storeId
    return not is_id


def metric_candidates(from_columns: list, to_columns: list) -> tuple:
    """
    Numeric columns that exist, with the same name, in BOTH layers: ([{column, dtype}], [target-only names]).
    The aggregate is the total of one column in each layer, so a column that exists in only one of them has
    nothing to be compared with and is not offered.
    """
    source = {n for n, t in from_columns if _is_metric_column(n, t)}
    both, target_only = [], []
    for name, dtype in to_columns:
        if not _is_metric_column(name, dtype):
            continue
        if name in source:
            both.append({"column": name, "dtype": _base_type(dtype)})
        else:
            target_only.append(name)
    return both, target_only


def _metric_index(trans_key: str, column: str) -> str:
    return f"{trans_key}||{column}"


def _seed_options(val):
    """Return a single-item options list if val is set, else empty.
    This ensures the dropdown value always has a matching option on
    first render; the MATCH callback will replace with the full list."""
    if val:
        return [{"label": val, "value": val}]
    return []


# ── A source table that already has a layer configuration ─────────────────────

def _val(row: dict, key: str, default=None):
    """A value from a row dict; None and NaN count as missing."""
    v = row.get(key)
    return default if v is None or (isinstance(v, float) and v != v) else v


def _canon_layer_name(name) -> str:
    n = str(name or "").strip().upper()
    return "BRONZE" if n == "RAW" else n


def _number(value):
    return None if value is None else float(value)


def build_existing_state(layer_rows: list, check_rows: list, metric_rows: list):
    """
    The wizard state (source meta, layers, checks) rebuilt from the saved rows of ONE source table, plus a
    small summary for the "already configured" box. None when the source has no layer rows.
    Where something was saved more than once, the newest row wins.
    """
    def newest(rows, *stamps):
        return sorted(rows, key=lambda r: next((str(r[s]) for s in stamps if _val(r, s)), ""), reverse=True)

    by_layer = {}
    for r in newest(layer_rows, "registered_timestamp"):
        by_layer.setdefault(_canon_layer_name(r.get("layer_name")), r)
    if not by_layer:
        return None
    first = by_layer.get("BRONZE") or next(iter(by_layer.values()))
    source_fqn = first.get("source_fully_qualified_name")

    layers = []
    for name in LAYER_NAMES:
        r = by_layer.get(name)
        if name == "BRONZE" or r is None:
            continue
        survival = _val(r, "expected_survival_rate")
        layers.append({
            "layer_name": name, "catalog": _val(r, "layer_catalog", ""), "schema": _val(r, "layer_schema", ""),
            "table": _val(r, "layer_table", ""), "fqn": _val(r, "layer_fully_qualified_name", ""),
            "survival_rate": round(float(survival) * 100, 2) if survival is not None else 92,
            "latency": int(_val(r, "expected_latency_minutes", 120) or 0),
            "date_column": _val(r, "business_date_column"),
        })

    def transition(r):
        return f"{_canon_layer_name(r.get('from_layer'))}_{_canon_layer_name(r.get('to_layer'))}"

    saved_checks = {}
    for r in newest(check_rows, "created_timestamp"):
        saved_checks.setdefault(transition(r), {}).setdefault(str(r.get("check_type") or "").upper(), r)
    saved_metrics, seen = {}, set()
    for r in newest(metric_rows, "updated_timestamp", "created_timestamp"):
        if str(r.get("check_type") or "").upper() != "AGGREGATE":
            continue
        column = _val(r, "source_column") or _val(r, "metric_name")
        key = (transition(r), str(column).lower())
        if not column or key in seen:
            continue
        seen.add(key)
        saved_metrics.setdefault(transition(r), []).append({
            "column": column, "enabled": True,
            "warn": float(_val(r, "warning_threshold", 0) or 0), "crit": float(_val(r, "critical_threshold", 0) or 0),
        })

    checks, enabled_checks, metric_count = {}, 0, 0
    previous = "BRONZE"
    for lyr in layers:
        key = f"{previous}_{lyr['layer_name']}"
        checks[key] = {}
        for chk in CHECK_TYPES:
            row = saved_checks.get(key, {}).get(chk["id"])
            entry = {"enabled": row is not None,
                     "warn": _number(_val(row, "default_warning_threshold", chk["warn"])) if row else chk["warn"],
                     "crit": _number(_val(row, "default_critical_threshold", chk["crit"])) if row else chk["crit"]}
            if chk["id"] == "AGGREGATE":
                entry["metrics"] = saved_metrics.get(key, [])
                entry["columns"] = [m["column"] for m in entry["metrics"]]
                metric_count += len(entry["metrics"]) if row else 0
            enabled_checks += 1 if row else 0
            checks[key][chk["id"]] = entry
        previous = lyr["layer_name"]

    summary = {
        "source_fqn": source_fqn,
        "chain": " → ".join(["BRONZE"] + [l["layer_name"] for l in layers]),
        "tables": [f"{l['layer_name']}: {l['fqn']}" for l in layers],
        "checks": enabled_checks, "metrics": metric_count,
        "registered_by": _val(first, "registered_by", "—"),
        "registered": str(_val(first, "registered_timestamp", "—"))[:19],
    }
    return {"source_meta": {"source_fqn": source_fqn,
                            "date_column": _val(by_layer.get("BRONZE") or {}, "business_date_column")},
            "layers": layers, "checks": checks, "summary": summary}


def load_existing_config(source_fqn: str):
    """The saved layer configuration of a source table as wizard state, or None when it has none."""
    if not source_fqn:
        return None
    params = {"fqn": source_fqn}
    where = "WHERE source_fully_qualified_name = :fqn AND is_active = true"
    layer_df = execute_query(f"SELECT * FROM {PREFIX}uc2_layer_registry_b {where}", params)
    if layer_df is None or layer_df.empty:
        return None
    check_df = execute_query(f"SELECT * FROM {PREFIX}uc2_layer_check_config_b {where}", params)
    metric_df = execute_query(f"SELECT * FROM {PREFIX}uc2_reconciliation_metric_config_b {where}", params)
    rows = lambda df: [] if df is None or df.empty else df.to_dict("records")
    return build_existing_state(rows(layer_df), rows(check_df), rows(metric_df))


def has_active_config(source_fqn: str) -> bool:
    """True when the source table already has an active layer configuration. Raises when it cannot be checked."""
    if not source_fqn:
        return False
    df = execute_query(
        f"SELECT 1 FROM {PREFIX}uc2_layer_registry_b "
        f"WHERE source_fully_qualified_name = :fqn AND is_active = true LIMIT 1", {"fqn": source_fqn})
    return df is not None and not df.empty


def layer_chain_problem(layers: list) -> str:
    """Why the chosen layers cannot be saved, or "" - the whole chain Bronze → Silver → Gold is always compared."""
    names = [str(l.get("layer_name") or "").upper() for l in layers]
    missing = [n for n in REQUIRED_LAYERS if n not in names]
    if missing:
        return (f"Choose a table for the {' and '.join(n.title() for n in missing)} layer as well. "
                f"Every registration compares Bronze → Silver and Silver → Gold, so both are needed "
                f"before you can continue.")
    duplicated = sorted({n for n in names if names.count(n) > 1})
    if duplicated:
        return f"{', '.join(duplicated)} is chosen more than once. Each layer can have only one table."
    return ""


def is_modifying(mode, source_fqn) -> bool:
    return bool((mode or {}).get("modify")) and (mode or {}).get("source") == source_fqn


def existing_box(summary: dict) -> html.Div:
    """Shown when the chosen source table is already configured: what exists, and how to change it."""
    def line(label, value):
        return dbc.Row([
            dbc.Col(html.Small(label, style={**MUTED_STYLE, "fontWeight": "600"}), md=3),
            dbc.Col(html.Small(value, style={"color": TEXT_PRIMARY, "wordBreak": "break-all"}), md=9),
        ], className="mb-1")

    return html.Div([
        dbc.Alert([
            html.H6("⚠️ Layers Already Configured", className="mb-1"),
            html.Div("This table already has a layer reconciliation configuration, so it cannot be registered again. "
                     "Modify the existing one, or pick a different table.", style={"fontSize": "13px"}),
        ], color="warning", className="mb-2"),
        html.Div([
            line("Chain", summary.get("chain", "—")),
            *[line("Layer", t) for t in summary.get("tables", [])],
            line("Checks switched on", str(summary.get("checks", 0))),
            line("Columns reconciled", str(summary.get("metrics", 0))),
            line("Registered by", f"{summary.get('registered_by', '—')} on {summary.get('registered', '—')}"),
        ], style={"padding": "12px", "marginBottom": "12px", "border": f"1px solid {BORDER_COLOR}",
                  "borderRadius": "8px", "backgroundColor": CARD_BG}),
        dbc.Button("✏️ Modify Configuration", id="lo-modify-btn", color="primary", style={"fontWeight": "600"}),
    ], style={"marginTop": "12px"})


def modify_banner(summary: dict = None) -> html.Div:
    note = f" (registered by {summary.get('registered_by', '—')} on {summary.get('registered', '—')})" if summary else ""
    return dbc.Alert(
        [html.Strong("Editing the existing configuration" + note + ". "),
         "The table cannot be changed. Saving replaces the current layers, checks and columns; "
         "the previous ones are switched off."],
        color="info", className="mt-3 mb-0")


# ── Step 1 — Source Table & Layer Chain ───────────────────────────────────────

def build_step1(prefill: dict = None, layers: list = None, mode: dict = None) -> html.Div:
    p = prefill or {}
    layers = layers or []
    modifying = is_modifying(mode, p.get("source_fqn"))

    # Build layer rows
    layer_rows = []
    if not layers:
        layers = [
            {"layer_name": name, "catalog": DEFAULT_LAYER_CATALOG, "schema": DEFAULT_LAYER_SCHEMA,
             "table": "", "survival_rate": 92, "latency": 120 if name == "SILVER" else 60}
            for name in REQUIRED_LAYERS
        ]

    for idx, lyr in enumerate(layers):
        layer_rows.append(_build_layer_row(idx, lyr))

    return html.Div([
        html.Div([
            html.H4("Step 1 — Source Table & Layer Chain",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "4px"}),
            html.P("Select the source table (already onboarded) and "
                   "define downstream layers.",
                   style=MUTED_STYLE),
        ], style={"marginBottom": "24px"}),

        # Source table selection
        html.Div([
            html.H6("📋 Source Table",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            dbc.Row([
                dbc.Col([
                    html.Label("Registered Table", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id="lo-source-table",
                        options=_seed_options(p.get("source_fqn")),
                        placeholder="Loading registered tables…",
                        value=p.get("source_fqn"),
                        clearable=False,
                        disabled=modifying,
                        className="ob-dropdown",
                    ),
                    html.Small(
                        "Only tables onboarded via Validation Agent are available. "
                        "Tables that are already configured are marked ✓.",
                        style=MUTED_STYLE,
                    ),
                    html.Div(id="lo-existing-box", children=modify_banner() if modifying else []),
                ], md=12),
            ], className="mb-3"),
            dbc.Row([
                dbc.Col([
                    html.Label("Business date column", style=LABEL_STYLE),
                    dcc.Dropdown(
                        id="lo-source-datecol",
                        options=_seed_options(p.get("date_column")),
                        placeholder="Select the source table first…",
                        value=p.get("date_column"),
                        clearable=False,
                        className="ob-dropdown",
                    ),
                    html.Small("The column that says which day a row belongs to. A suggestion is pre-selected "
                               "after the table is chosen.", style=MUTED_STYLE),
                    dcc.Loading(type="circle", children=html.Div(id="lo-source-date-box", style={"minHeight": "8px"})),
                ], md=6),
            ], className="mb-3"),
        ], style=CARD_STYLE),

        html.Hr(style={"borderColor": BORDER_COLOR, "margin": "24px 0"}),

        # Layer chain
        html.Div([
            html.Div([
                html.H6("🔗 Downstream Layers",
                        style={"color": TEXT_HEADING, "fontWeight": "700"}),
                dbc.Button(
                    "+ Add Layer", id="lo-add-layer-btn",
                    color="info", size="sm", outline=True,
                    style={"fontSize": "12px"},
                ),
            ], style={"display": "flex", "justifyContent": "space-between",
                      "alignItems": "center", "marginBottom": "16px"}),

            html.Div(id="lo-layer-rows", children=layer_rows),
        ], style=CARD_STYLE),

        _nav_buttons(step=1, show_back=False),
    ])


INPUT_STYLE = {"backgroundColor": "#2C2E33", "color": TEXT_PRIMARY,
               "border": f"1px solid {BORDER_COLOR}", "fontSize": "13px"}


def _build_layer_row(idx, lyr=None):
    """One card per downstream layer: where it is (row 1), its survival and latency (row 2)."""
    lyr = lyr or {}
    cat_val = lyr.get("catalog", "") or None
    sch_val = lyr.get("schema", "") or None
    tbl_val = lyr.get("table", "") or None
    fqn = ".".join(x for x in (cat_val, sch_val, tbl_val) if x)
    return html.Div([
        dbc.Row([
            dbc.Col([
                html.Label("Layer", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-name", "index": idx},
                    options=[{"label": n, "value": n} for n in LAYER_NAMES],
                    value=lyr.get("layer_name", "SILVER"),
                    clearable=False,
                    className="ob-dropdown",
                ),
            ], md=2),
            dbc.Col([
                html.Label("Target Catalog", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-catalog", "index": idx},
                    options=_seed_options(cat_val),
                    placeholder="Catalog…",
                    value=cat_val,
                    className="ob-dropdown",
                ),
            ], md=3),
            dbc.Col([
                html.Label("Schema", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-schema", "index": idx},
                    options=_seed_options(sch_val),
                    placeholder="Schema…",
                    value=sch_val,
                    className="ob-dropdown",
                ),
            ], md=3),
            dbc.Col([
                html.Label("Table", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-table", "index": idx},
                    options=_seed_options(tbl_val),
                    placeholder="Table…",
                    value=tbl_val,
                    className="ob-dropdown",
                ),
            ], md=4),
        ], className="mb-2 g-2"),
        dbc.Row([
            dbc.Col([
                html.Label("Survival %", style=LABEL_STYLE),
                dbc.Input(
                    id={"type": "lo-layer-survival", "index": idx},
                    type="number", min=0, max=100,
                    value=lyr.get("survival_rate", 92),
                    style=INPUT_STYLE,
                ),
            ], md=2),
            dbc.Col([
                html.Label("Latency (min)", style=LABEL_STYLE),
                dbc.Input(
                    id={"type": "lo-layer-latency", "index": idx},
                    type="number", min=0,
                    value=lyr.get("latency", 120),
                    style=INPUT_STYLE,
                ),
            ], md=2),
            dbc.Col([
                html.Label(" ", style=LABEL_STYLE),
                dbc.Button(
                    "✕ Remove", id={"type": "lo-remove-layer", "index": idx},
                    color="danger", size="sm", outline=True,
                    style={"width": "100%"},
                ),
            ], md=2),
            dbc.Col(html.Small(fqn or "Choose catalog, schema and table",
                               style={**MUTED_STYLE, "wordBreak": "break-all"}),
                    md=6, className="d-flex align-items-end"),
        ], className="mb-2 g-2 align-items-end"),
        dbc.Row([
            dbc.Col([
                html.Label("Business date column", style=LABEL_STYLE),
                dcc.Dropdown(
                    id={"type": "lo-layer-datecol", "index": idx},
                    options=_seed_options(lyr.get("date_column")),
                    placeholder="Choose the table first…",
                    value=lyr.get("date_column"),
                    clearable=False,
                    className="ob-dropdown",
                ),
                dcc.Loading(type="circle", children=html.Div(id={"type": "lo-layer-date-box", "index": idx},
                                                            style={"minHeight": "8px"})),
            ], md=6),
        ], className="mb-1 g-2"),
    ], style={"padding": "16px", "marginBottom": "12px", "border": f"1px solid {BORDER_COLOR}",
              "borderRadius": "8px", "backgroundColor": CARD_BG})


# ── Step 2 — Reconciliation Checks ────────────────────────────────────────────

_CELL = {"padding": "6px 8px", "borderBottom": f"1px solid {BORDER_COLOR}", "verticalAlign": "middle"}
_HEAD = {**_CELL, "color": TEXT_MUTED, "fontSize": "11px", "fontWeight": "700", "textTransform": "uppercase",
         "letterSpacing": "0.05em"}


def _metric_table(trans_key, candidates, pre_metrics, default_warn, default_crit):
    """One row per column that exists in both layers: a switch and the column's own warn and crit."""
    pre = {m.get("column"): m for m in pre_metrics or []}
    rows = []
    for c in candidates:
        saved = pre.get(c["column"])
        idx = _metric_index(trans_key, c["column"])
        enabled = bool(saved.get("enabled", True)) if saved is not None else (
            not pre_metrics and not _RATIO_NAME.search(c["column"]))
        rows.append(html.Tr([
            html.Td([
                dbc.Switch(id={"type": "lo-metric-enabled", "index": idx}, value=enabled, label=c["column"],
                           style={"color": TEXT_PRIMARY, "fontSize": "13px"}),
                html.Small(c["dtype"], style=MUTED_STYLE),
            ], style={**_CELL, "minWidth": "240px"}),
            html.Td(dbc.Input(id={"type": "lo-metric-warn", "index": idx}, type="number", min=0,
                              value=(saved or {}).get("warn", default_warn), disabled=not enabled,
                              style=INPUT_STYLE), style={**_CELL, "width": "110px"}),
            html.Td(dbc.Input(id={"type": "lo-metric-crit", "index": idx}, type="number", min=0,
                              value=(saved or {}).get("crit", default_crit), disabled=not enabled,
                              style=INPUT_STYLE), style={**_CELL, "width": "110px"}),
        ]))
    head = html.Tr([html.Th(t, style=_HEAD) for t in ("Column", "Warn", "Crit")])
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
            is_aggregate = chk["id"] == "AGGREGATE"
            no_overall = chk["id"] in NO_OVERALL_THRESHOLDS

            check_rows.append(
                dbc.Row([
                    dbc.Col([
                        dbc.Switch(
                            id={"type": "lo-check-enabled",
                                "index": f"{trans_key}__{chk['id']}"},
                            value=enabled,
                            label=chk["label"],
                            style={"color": TEXT_PRIMARY},
                        ),
                        html.Small(chk["description"], style=MUTED_STYLE),
                    ], md=6),
                    *([] if no_overall else [
                        dbc.Col([
                            html.Label("Warn",
                                       style={**LABEL_STYLE, "fontSize": "11px"}),
                            dbc.Input(
                                id={"type": "lo-check-warn",
                                    "index": f"{trans_key}__{chk['id']}"},
                                type="number", min=0, value=warn,
                                disabled=not enabled, style=INPUT_STYLE,
                            ),
                        ], md=2),
                        dbc.Col([
                            html.Label("Crit",
                                       style={**LABEL_STYLE, "fontSize": "11px"}),
                            dbc.Input(
                                id={"type": "lo-check-crit",
                                    "index": f"{trans_key}__{chk['id']}"},
                                type="number", min=0, value=crit,
                                disabled=not enabled, style=INPUT_STYLE,
                            ),
                        ], md=2),
                    ]),
                    *([] if chk["id"] == "FRESHNESS" else [dbc.Col([
                        html.Label("Unit", style={**LABEL_STYLE, "fontSize": "11px"}),
                        html.Div(
                            dbc.Badge(chk["unit"], color="secondary",
                                      style={"fontSize": "11px"}),
                            style={"paddingTop": "8px"},
                        ),
                    ], md=2)]),
                ], className="mb-3 align-items-end")
            )

            # AGGREGATE: switched on, the columns are listed and each gets its own warn and crit
            if is_aggregate:
                both, _ = metric_candidates(columns_of(from_fqn), columns_of(to_fqn))
                if both:
                    body = [
                        html.Label("Columns to reconcile", style={**LABEL_STYLE, "fontSize": "11px"}),
                        _metric_table(trans_key, both, chk_pre.get("metrics"),
                                      chk["warn"] if warn is None else warn, chk["crit"] if crit is None else crit),
                    ]
                else:
                    body = [html.Div("No numeric column exists in both layers, so there is nothing to reconcile "
                                     "by total.", style={**MUTED_STYLE, "marginBottom": "12px"})]
                check_rows.append(html.Div(body, id={"type": "lo-agg-box", "index": trans_key}, className="mb-3",
                                           style={"display": "block" if enabled else "none"}))

        target_fqn = lyr.get("fqn", "?")
        transition_cards.append(
            html.Div([
                html.Div([
                    dbc.Badge(from_layer, color="secondary",
                              className="me-2", style={"fontSize": "12px"}),
                    html.Span("→ ", style={"color": TEXT_MUTED,
                                           "fontSize": "16px"}),
                    dbc.Badge(to_layer, color="info",
                              className="ms-2", style={"fontSize": "12px"}),
                    html.Small(f"  ({target_fqn})",
                               style={**MUTED_STYLE, "marginLeft": "12px", "wordBreak": "break-all"}),
                ], style={"marginBottom": "16px"}),
                *check_rows,
            ], style={**CARD_STYLE, "marginBottom": "16px"})
        )

    return html.Div([
        html.Div([
            html.H4("Step 2 — Reconciliation Checks",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "4px"}),
            html.P(
                f"{len(layers)} layer transition(s) to configure.",
                style=MUTED_STYLE,
            ),
        ], style={"marginBottom": "24px"}),
        *transition_cards,
        _nav_buttons(step=2, show_back=True),
    ])


# ── Step 3 — Review & Confirm ─────────────────────────────────────────────────

def build_step3(source_meta: dict, layers: list, checks: dict, mode: dict = None) -> html.Div:
    source_fqn = source_meta.get("source_fqn", "—")
    modifying = is_modifying(mode, source_meta.get("source_fqn"))

    def srow(label, value, color=TEXT_PRIMARY):
        return dbc.Row([
            dbc.Col(html.Small(label,
                               style={**MUTED_STYLE, "fontWeight": "600"}),
                    md=4),
            dbc.Col(html.Span(value,
                              style={"color": color, "fontWeight": "600",
                                     "fontSize": "14px"}), md=8),
        ], className="mb-2")

    # Layer summary rows
    layer_rows = []
    for idx, lyr in enumerate(layers):
        from_layer = "BRONZE" if idx == 0 else layers[idx-1].get("layer_name", "?")
        to_layer   = lyr.get("layer_name", "?")
        trans_key  = f"{from_layer}_{to_layer}"
        trans_chks = checks.get(trans_key, {})
        enabled_chks = [k for k, v in trans_chks.items()
                        if v.get("enabled", False)]

        # Check data rows (the aggregate check is followed by one row per column with its own thresholds)
        check_rows = []
        for k, v in trans_chks.items():
            if not v.get("enabled", False):
                continue
            check_rows.append(
                dbc.Row([
                    dbc.Col(html.Small(
                        k,
                        style={"color": TEXT_PRIMARY, "fontWeight": "600"}), md=5),
                    dbc.Col(html.Small(
                        "per column" if k == "AGGREGATE" else ("—" if k == "FRESHNESS" else f"{v.get('warn', '—')}"),
                        style={"color": "#ffa500", "fontWeight": "600"}), md=3),
                    dbc.Col(html.Small(
                        "" if k in NO_OVERALL_THRESHOLDS else f"{v.get('crit', '—')}",
                        style={"color": "#ff6b6b", "fontWeight": "600"}), md=3),
                ], className="mb-1")
            )
            if k == "AGGREGATE":
                for m in v.get("metrics", []):
                    if not m.get("enabled", True):
                        continue
                    check_rows.append(
                        dbc.Row([
                            dbc.Col(html.Small(f"   ↳ {m['column']}",
                                               style={"color": TEXT_PRIMARY}), md=5),
                            dbc.Col(html.Small(f"{m.get('warn', '—')}",
                                               style={"color": "#ffa500", "fontWeight": "600"}), md=3),
                            dbc.Col(html.Small(f"{m.get('crit', '—')}",
                                               style={"color": "#ff6b6b", "fontWeight": "600"}), md=3),
                        ], className="mb-1")
                    )

        # Per-section mini header
        section_header = dbc.Row([
            dbc.Col(html.Small("Check",
                style={**MUTED_STYLE, "fontWeight": "700"}), md=5),
            dbc.Col(html.Small("Warn",
                style={**MUTED_STYLE, "fontWeight": "700",
                       "color": "#ffa500"}), md=3),
            dbc.Col(html.Small("Crit",
                style={**MUTED_STYLE, "fontWeight": "700",
                       "color": "#ff6b6b"}), md=3),
        ], style={"borderBottom": f"1px solid {BORDER_COLOR}",
                  "paddingBottom": "4px", "marginBottom": "6px"})

        layer_rows.append(
            html.Div([
                # Transition badge row
                html.Div([
                    dbc.Badge(from_layer, color="secondary",
                              className="me-1"),
                    html.Span(" → ", style={"color": TEXT_MUTED}),
                    dbc.Badge(to_layer, color="info", className="ms-1"),
                    html.Small(
                        f"  {lyr.get('fqn', '?')}",
                        style={**MUTED_STYLE, "marginLeft": "8px"},
                    ),
                ], style={"marginBottom": "10px"}),
                # Stats row
                dbc.Row([
                    dbc.Col(html.Small(
                        f"Survival: {lyr.get('survival_rate', '—')}%",
                        style={**MUTED_STYLE, "fontWeight": "600"}), md=3),
                    dbc.Col(html.Small(
                        f"Latency: {lyr.get('latency', '—')} min",
                        style={**MUTED_STYLE, "fontWeight": "600"}), md=3),
                    dbc.Col(html.Small([
                        "Checks: ",
                        html.Span(
                            f"{len(enabled_chks)}",
                            style={"color": STEP_COMPLETE
                                   if enabled_chks else TEXT_MUTED,
                                   "fontWeight": "700"}),
                    ], style={**MUTED_STYLE, "fontWeight": "600"}), md=3),
                ], className="mb-3"),
                # Section header + check rows
                section_header,
                *check_rows,
            ], style={"padding": "12px", "marginBottom": "8px",
                      "borderBottom": f"1px solid {BORDER_COLOR}"})
        )

    return html.Div([
        html.Div([
            html.H4("Step 3 — Review & Confirm",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "4px"}),
            html.P("Review the configuration before registering.",
                   style=MUTED_STYLE),
            modify_banner() if modifying else html.Div(),
        ], style={"marginBottom": "24px"}),

        # Source summary
        html.Div([
            html.H6("📋 Source Table",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            srow("Source", source_fqn),
            srow("Layers", f"{len(layers)}"),
        ], style={**CARD_STYLE, "marginBottom": "16px"}),

        # Layers + checks
        html.Div([
            html.H6("🔗 Layer Transitions & Checks",
                    style={"color": TEXT_HEADING, "fontWeight": "700",
                           "marginBottom": "16px"}),
            *layer_rows,
        ], style={**CARD_STYLE, "marginBottom": "24px"}),

        # Buttons
        html.Div([
            dbc.Button(
                "← Back", id="lo-back-3-visible",
                color="light", outline=True,
                style={"color": TEXT_PRIMARY, "borderColor": BORDER_COLOR,
                       "marginRight": "12px"},
            ),
            dbc.Button(
                "💾 Update Layers" if modifying else "🚀 Register Layers", id="lo-execute-btn-visible",
                color="primary", size="lg",
                style={"fontWeight": "700", "padding": "10px 32px"},
            ),
        ]),
    ])


# ══════════════════════════════════════════════════════════════════════════════
# CALLBACKS
# ══════════════════════════════════════════════════════════════════════════════

# ── Master renderer ───────────────────────────────────────────────────────────

def _collect_layers_from_form(names, ids, catalogs, schemas, tables,
                              survivals, latencies, datecols=None):
    """Gather current Step 1 form state into a layers list."""
    layers = []
    for i in range(len(ids)):
        layers.append({
            "layer_name"   : names[i] if i < len(names) else "SILVER",
            "catalog"      : (catalogs[i] if i < len(catalogs) else "") or "",
            "schema"       : (schemas[i]  if i < len(schemas)  else "") or "",
            "table"        : (tables[i]   if i < len(tables)   else "") or "",
            "fqn"          : ".".join(filter(None, [
                catalogs[i] if i < len(catalogs) else "",
                schemas[i]  if i < len(schemas)  else "",
                tables[i]   if i < len(tables)   else "",
            ])) or "",
            "survival_rate": survivals[i] if i < len(survivals) else 92,
            "latency"      : latencies[i] if i < len(latencies) else 120,
            "date_column"  : (datecols[i] if datecols and i < len(datecols) else None) or None,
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
    State("lo-mode",           "data"),
)
def render_step(step, _trigger, source_meta, layers, checks, mode):
    step = step or 1
    bar  = build_progress_bar(step)

    if step == 1:
        return build_step1(source_meta, layers, mode), bar
    elif step == 2:
        return build_step2(layers, checks, (source_meta or {}).get("source_fqn", "")), bar
    elif step == 3:
        return build_step3(source_meta, layers, checks, mode), bar
    return html.Div("Unknown step"), bar


# ── Add / Remove layer rows ───────────────────────────────────────────────────

@callback(
    Output("lo-layers",          "data", allow_duplicate=True),
    Output("lo-source-meta",     "data", allow_duplicate=True),
    Output("lo-render-trigger",  "data", allow_duplicate=True),
    Input("lo-add-layer-btn",                          "n_clicks"),
    State("lo-source-table",                           "value"),
    State("lo-render-trigger",                         "data"),
    State({"type": "lo-layer-name",     "index": ALL}, "value"),
    State({"type": "lo-layer-name",     "index": ALL}, "id"),
    State({"type": "lo-layer-catalog",  "index": ALL}, "value"),
    State({"type": "lo-layer-schema",   "index": ALL}, "value"),
    State({"type": "lo-layer-table",    "index": ALL}, "value"),
    State({"type": "lo-layer-survival", "index": ALL}, "value"),
    State({"type": "lo-layer-latency",  "index": ALL}, "value"),
    State({"type": "lo-layer-datecol",  "index": ALL}, "value"),
    State("lo-source-datecol",                         "value"),
    prevent_initial_call=True,
)
def add_layer(n, source_fqn, trigger, names, ids, catalogs, schemas,
              tables, survivals, latencies, datecols=None, source_datecol=None):
    if not n:
        raise dash.exceptions.PreventUpdate
    layers = _collect_layers_from_form(
        names, ids, catalogs, schemas, tables, survivals, latencies, datecols
    )
    # Pick next sensible default name
    used = {l["layer_name"] for l in layers}
    new_name = "GOLD"
    for candidate in LAYER_NAMES:
        if candidate not in used and candidate != "BRONZE":
            new_name = candidate
            break
    layers.append({
        "layer_name": new_name, "catalog": DEFAULT_LAYER_CATALOG, "schema": DEFAULT_LAYER_SCHEMA,
        "table": "", "fqn": "", "survival_rate": 92, "latency": 60, "date_column": None,
    })
    meta = {"source_fqn": source_fqn, "date_column": source_datecol} if source_fqn else {}
    return layers, meta, (trigger or 0) + 1


@callback(
    Output("lo-layers",          "data", allow_duplicate=True),
    Output("lo-source-meta",     "data", allow_duplicate=True),
    Output("lo-render-trigger",  "data", allow_duplicate=True),
    Input({"type": "lo-remove-layer", "index": ALL},   "n_clicks"),
    State("lo-source-table",                           "value"),
    State("lo-render-trigger",                         "data"),
    State({"type": "lo-layer-name",     "index": ALL}, "value"),
    State({"type": "lo-layer-name",     "index": ALL}, "id"),
    State({"type": "lo-layer-catalog",  "index": ALL}, "value"),
    State({"type": "lo-layer-schema",   "index": ALL}, "value"),
    State({"type": "lo-layer-table",    "index": ALL}, "value"),
    State({"type": "lo-layer-survival", "index": ALL}, "value"),
    State({"type": "lo-layer-latency",  "index": ALL}, "value"),
    State({"type": "lo-layer-datecol",  "index": ALL}, "value"),
    State("lo-source-datecol",                         "value"),
    prevent_initial_call=True,
)
def remove_layer(clicks, source_fqn, trigger, names, ids, catalogs,
                 schemas, tables, survivals, latencies, datecols=None, source_datecol=None):
    if not clicks or not any(clicks):
        raise dash.exceptions.PreventUpdate
    layers = _collect_layers_from_form(
        names, ids, catalogs, schemas, tables, survivals, latencies, datecols
    )
    # Find which button was clicked
    triggered_id = ctx.triggered_id
    if isinstance(triggered_id, dict):
        rm_idx = triggered_id["index"]
        if 0 <= rm_idx < len(layers) and len(layers) > 1:
            layers.pop(rm_idx)
    meta = {"source_fqn": source_fqn, "date_column": source_datecol} if source_fqn else {}
    return layers, meta, (trigger or 0) + 1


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
        try:
            done = execute_query(
                f"SELECT DISTINCT source_fully_qualified_name AS fqn FROM {PREFIX}uc2_layer_registry_b "
                f"WHERE is_active = true")
            configured = set(done["fqn"].tolist()) if done is not None and not done.empty else set()
        except Exception as e:
            logger.warning(f"could not mark configured tables: {e}")
            configured = set()
        return [
            {"label": f"{r}  ✓ already configured" if r in configured else r, "value": r}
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


# ── Already configured: show it, block a second registration, offer Modify ───

@callback(
    Output("lo-source-datecol", "options"),
    Output("lo-source-datecol", "value"),
    Input("lo-source-table",    "value"),
    State("lo-source-datecol",  "value"),
)
def load_source_date_columns(source_fqn, current):
    """One DESCRIBE TABLE; offers the date-like columns, pre-selects the suggestion (or Snapshot)."""
    if not source_fqn:
        return [], None
    columns = _describe_columns(source_fqn)
    options, selected = day_column_options(columns, suggest_day_column(columns), current)
    return options, selected


@callback(
    Output("lo-source-date-box", "children"),
    Input("lo-source-datecol",   "value"),
    State("lo-source-table",     "value"),
    prevent_initial_call=True,
)
def show_source_date_box(column, source_fqn):
    return day_column_box(source_fqn, column)


@callback(
    Output({"type": "lo-layer-datecol", "index": MATCH}, "options"),
    Output({"type": "lo-layer-datecol", "index": MATCH}, "value"),
    Input({"type": "lo-layer-table",    "index": MATCH}, "value"),
    State({"type": "lo-layer-catalog",  "index": MATCH}, "value"),
    State({"type": "lo-layer-schema",   "index": MATCH}, "value"),
    State({"type": "lo-layer-datecol",  "index": MATCH}, "value"),
    State("lo-source-datecol",                           "value"),
)
def load_layer_date_columns(table, catalog, schema, current, source_column):
    """The layer's own date-like columns; a column named like the source's one is preferred."""
    if not (table and catalog and schema):
        return [], None
    columns = _describe_columns(f"{catalog}.{schema}.{table}")
    prefer = source_column if source_column and source_column != SNAPSHOT else None
    suggestion = None if source_column == SNAPSHOT else suggest_day_column(columns, prefer)   # a list source: layers too
    options, selected = day_column_options(columns, suggestion, current)
    return options, selected


@callback(
    Output({"type": "lo-layer-date-box", "index": MATCH}, "children"),
    Input({"type": "lo-layer-datecol",   "index": MATCH}, "value"),
    State({"type": "lo-layer-catalog",   "index": MATCH}, "value"),
    State({"type": "lo-layer-schema",    "index": MATCH}, "value"),
    State({"type": "lo-layer-table",     "index": MATCH}, "value"),
    State("lo-source-table",                              "value"),
    State("lo-source-datecol",                            "value"),
    prevent_initial_call=True,
)
def show_layer_date_box(column, catalog, schema, table, source_fqn, source_column):
    if not (catalog and schema and table):
        return html.Div()
    return day_column_box(f"{catalog}.{schema}.{table}", column, source_fqn, source_column)


@callback(
    Output("lo-existing-box",    "children"),
    Output("lo-next-1-visible",  "disabled"),
    Input("lo-source-table",     "value"),
    Input("lo-mode",             "data"),
)
def show_existing_config(source_fqn, mode):
    if not source_fqn:
        return [], False
    try:
        existing = load_existing_config(source_fqn)
    except Exception as e:
        logger.error(f"show_existing_config({source_fqn}): {e}")
        return [warning_alert("Could not check whether this table is already configured. "
                              "The check runs again when you continue.")], False
    if is_modifying(mode, source_fqn):
        return modify_banner(existing["summary"] if existing else None), False
    if existing:
        return existing_box(existing["summary"]), True          # Next stays locked until it is modified
    return [], False


@callback(
    Output("lo-mode",            "data"),
    Output("lo-source-meta",     "data", allow_duplicate=True),
    Output("lo-layers",          "data", allow_duplicate=True),
    Output("lo-checks",          "data", allow_duplicate=True),
    Output("lo-render-trigger",  "data", allow_duplicate=True),
    Output("lo-alert",           "children", allow_duplicate=True),
    Input("lo-modify-btn",       "n_clicks"),
    State("lo-source-table",     "value"),
    State("lo-render-trigger",   "data"),
    prevent_initial_call=True,
)
def start_modify(n, source_fqn, trigger):
    """Load the saved configuration into the wizard and switch it to editing mode."""
    if not n or not source_fqn:
        raise dash.exceptions.PreventUpdate
    try:
        existing = load_existing_config(source_fqn)
    except Exception as e:
        return (dash.no_update,) * 5 + (error_alert(f"Could not load the saved configuration: {str(e)[:150]}"),)
    if not existing:
        return (dash.no_update,) * 5 + (error_alert("This table has no saved configuration to modify."),)
    mode = {"modify": True, "source": source_fqn}
    return mode, existing["source_meta"], existing["layers"], existing["checks"], (trigger or 0) + 1, html.Div()


# ── Step 2: the switch opens the column list; switched-off inputs are locked ──

def agg_inputs_state(metric_values, metric_ids, check_values, check_ids) -> tuple:
    """
    ({transition: show the column list}, {column row: locked}, {check: locked}).
    The column list of a transition is open while its Aggregate Reconciliation switch is on, a column row is
    locked while its own switch is off, and the Warn / Crit boxes of a check follow the check's switch.
    """
    aggregate_on = {c["index"].split("__")[0]: bool(v)
                    for v, c in zip(check_values or [], check_ids or []) if c["index"].endswith("__AGGREGATE")}
    metric_locked = {i["index"]: not v for v, i in zip(metric_values or [], metric_ids or [])}
    check_locked = {c["index"]: not v for v, c in zip(check_values or [], check_ids or [])}
    return aggregate_on, metric_locked, check_locked


def grey_out_updates(metric_values, check_values, metric_ids, check_ids, outputs_list) -> tuple:
    """The five lists for the callback below, each in the order Dash lists its components."""
    aggregate_on, metric_locked, check_locked = agg_inputs_state(metric_values, metric_ids, check_values, check_ids)

    def aligned(position, make):
        return [make(o["id"]["index"]) for o in (outputs_list[position] if position < len(outputs_list) else [])]

    return (
        aligned(0, lambda i: {"display": "block" if aggregate_on.get(i, True) else "none"}),
        aligned(1, lambda i: metric_locked.get(i, False)),
        aligned(2, lambda i: metric_locked.get(i, False)),
        aligned(3, lambda i: check_locked.get(i, False)),
        aligned(4, lambda i: check_locked.get(i, False)),
    )


@callback(
    Output({"type": "lo-agg-box",     "index": ALL}, "style"),
    Output({"type": "lo-metric-warn", "index": ALL}, "disabled"),
    Output({"type": "lo-metric-crit", "index": ALL}, "disabled"),
    Output({"type": "lo-check-warn",  "index": ALL}, "disabled"),
    Output({"type": "lo-check-crit",  "index": ALL}, "disabled"),
    Input({"type": "lo-metric-enabled", "index": ALL}, "value"),
    Input({"type": "lo-check-enabled",  "index": ALL}, "value"),
    State({"type": "lo-metric-enabled", "index": ALL}, "id"),
    State({"type": "lo-check-enabled",  "index": ALL}, "id"),
)
def open_columns_and_lock_switched_off_inputs(metric_values, check_values, metric_ids, check_ids):
    return grey_out_updates(metric_values, check_values, metric_ids, check_ids, ctx.outputs_list)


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
    State("lo-source-table",             "value"),
    State({"type": "lo-layer-name",     "index": ALL}, "value"),
    State({"type": "lo-layer-name",     "index": ALL}, "id"),
    State({"type": "lo-layer-catalog",  "index": ALL}, "value"),
    State({"type": "lo-layer-schema",   "index": ALL}, "value"),
    State({"type": "lo-layer-table",    "index": ALL}, "value"),
    State({"type": "lo-layer-survival", "index": ALL}, "value"),
    State({"type": "lo-layer-latency",  "index": ALL}, "value"),
    State({"type": "lo-layer-datecol",  "index": ALL}, "value"),
    State("lo-source-datecol",                           "value"),
    State("lo-mode",                                     "data"),
    prevent_initial_call=True,
)
def next_step1(n, source_fqn,
               names, ids, catalogs, schemas, tables,
               survivals, latencies, datecols=None, source_datecol=None, mode=None):
    if not n:
        raise dash.exceptions.PreventUpdate

    if not source_fqn:
        return (dash.no_update, dash.no_update, dash.no_update,
                error_alert("Please select a source table."))

    if not is_modifying(mode, source_fqn):
        try:
            configured = has_active_config(source_fqn)
        except Exception as e:
            return (dash.no_update, dash.no_update, dash.no_update,
                    error_alert(f"Could not check whether {source_fqn} is already configured: {str(e)[:120]}"))
        if configured:
            return (dash.no_update, dash.no_update, dash.no_update,
                    error_alert(f"{source_fqn} already has a layer reconciliation configuration. "
                                f"Click Modify Configuration to change it, or pick a different table."))

    if not source_datecol:
        return (dash.no_update, dash.no_update, dash.no_update,
                error_alert("Please choose the business date column of the source table "
                            "(or Snapshot (no date) if it has none)."))
    source_meta = {"source_fqn": source_fqn, "date_column": source_datecol}
    layers = []
    for i in range(len(ids)):
        cat = catalogs[i] if i < len(catalogs) else ""
        sch = schemas[i]  if i < len(schemas)  else ""
        tbl = tables[i]   if i < len(tables)   else ""
        if not all([cat, sch, tbl]):
            return (dash.no_update, dash.no_update, dash.no_update,
                    error_alert(
                        f"Layer {i+1}: please fill catalog, schema, and table."
                    ))
        layers.append({
            "layer_name"   : names[i] if i < len(names) else "SILVER",
            "catalog"      : cat,
            "schema"       : sch,
            "table"        : tbl,
            "fqn"          : f"{cat}.{sch}.{tbl}",
            "survival_rate": survivals[i] if i < len(survivals) else 92,
            "latency"      : latencies[i] if i < len(latencies) else 120,
            "date_column"  : (datecols[i] if datecols and i < len(datecols) else None) or None,
        })
        if not layers[-1]["date_column"]:
            return (dash.no_update, dash.no_update, dash.no_update,
                    error_alert(f"Layer {i+1}: please choose the business date column "
                                f"(or Snapshot (no date) if the table has none)."))

    problem = layer_chain_problem(layers)
    if problem:
        return dash.no_update, dash.no_update, dash.no_update, warning_alert(problem)
    layers.sort(key=lambda l: LAYER_NAMES.index(l["layer_name"]) if l["layer_name"] in LAYER_NAMES else 99)
    return 2, source_meta, layers, html.Div()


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

def _num(value, default=0.0):
    try:
        return float(value) if value is not None and value != "" else default
    except (TypeError, ValueError):
        return default


@callback(
    Output("lo-step",   "data",     allow_duplicate=True),
    Output("lo-checks", "data",     allow_duplicate=True),
    Output("lo-alert",  "children", allow_duplicate=True),
    Input("lo-next-2",  "n_clicks"),
    State({"type": "lo-check-enabled", "index": ALL}, "value"),
    State({"type": "lo-check-enabled", "index": ALL}, "id"),
    State({"type": "lo-check-warn",    "index": ALL}, "value"),
    State({"type": "lo-check-crit",    "index": ALL}, "value"),
    State({"type": "lo-check-warn",    "index": ALL}, "id"),
    State({"type": "lo-check-crit",    "index": ALL}, "id"),
    State({"type": "lo-metric-enabled", "index": ALL}, "value"),
    State({"type": "lo-metric-enabled", "index": ALL}, "id"),
    State({"type": "lo-metric-warn",    "index": ALL}, "value"),
    State({"type": "lo-metric-crit",    "index": ALL}, "value"),
    State("lo-checks",                 "data"),
    prevent_initial_call=True,
)
def next_step2(n, en_vals, en_ids, warn_vals, crit_vals, warn_ids, crit_ids,
               m_en, m_ids, m_warn, m_crit, existing_checks):
    if not n:
        raise dash.exceptions.PreventUpdate

    # The Aggregate check has no overall Warn / Crit boxes (every column has its own), so the boxes are matched
    # to their check by id, not by position.
    warn_of = {c["index"]: v for v, c in zip(warn_vals or [], warn_ids or [])}
    crit_of = {c["index"]: v for v, c in zip(crit_vals or [], crit_ids or [])}
    checks = {}
    for i, id_dict in enumerate(en_ids):
        key = id_dict["index"]          # e.g. "BRONZE_SILVER__ROW_COUNT"
        trans_key, chk_id = key.split("__")
        checks.setdefault(trans_key, {})[chk_id] = {
            "enabled": bool(en_vals[i]) if i < len(en_vals) else False,
            # an aggregate has no overall thresholds (each column has its own): nothing is saved for them
            "warn"   : None if chk_id in NO_OVERALL_THRESHOLDS else _num(warn_of.get(key)),
            "crit"   : None if chk_id in NO_OVERALL_THRESHOLDS else _num(crit_of.get(key)),
        }

    # the column rows of each transition, matched by their index (never by list position)
    metrics = {}
    for i, id_dict in enumerate(m_ids or []):
        trans_key, column = id_dict["index"].split("||", 1)
        metrics.setdefault(trans_key, []).append({
            "column"  : column,
            "enabled" : bool(m_en[i]) if i < len(m_en) else False,
            "warn"    : _num(m_warn[i] if i < len(m_warn) else None),
            "crit"    : _num(m_crit[i] if i < len(m_crit) else None),
        })
    for trans_key, rows in metrics.items():
        agg = checks.get(trans_key, {}).get("AGGREGATE")
        if agg is None:
            continue
        agg["metrics"] = rows
        agg["columns"] = [m["column"] for m in rows if m["enabled"]]      # what the layer registry keeps
        label = trans_key.replace("_", " → ")
        if agg["enabled"] and not agg["columns"]:
            return dash.no_update, dash.no_update, error_alert(
                f"{label}: Aggregate Reconciliation is on but no column is selected. "
                f"Switch a column on, or switch the check off.")
        for m in rows:
            if agg["enabled"] and m["enabled"] and m["warn"] > m["crit"]:
                return dash.no_update, dash.no_update, error_alert(
                    f"{label}: {m['column']} has a warning above its critical threshold.")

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
    (not by time) keeps it free of timestamp bind parameters and makes an edit replace, not add.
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


def aggregate_column_rows(agg_cfg: dict) -> list:
    """[{column, warn, crit}] to save for an aggregate check: each switched-on column with its OWN thresholds."""
    default_warn, default_crit = agg_cfg.get("warn") or 2, agg_cfg.get("crit") or 5      # only for a pre-per-column save
    chosen = [m for m in agg_cfg.get("metrics", []) if m.get("enabled", True)]
    if not chosen:                                  # a configuration saved before per-column thresholds
        chosen = [{"column": c} for c in agg_cfg.get("columns", [])]
    return [{"column": m["column"], "warn": m.get("warn", default_warn), "crit": m.get("crit", default_crit)}
            for m in chosen]



@callback(
    Output("lo-run-now-status", "children"),
    Input("lo-run-now",         "n_clicks"),
    State("lo-source-meta",     "data"),
    prevent_initial_call=True,
)
def run_reconciliation_now(n, source_meta):
    """Runs the shared Agent 2 job for the latest day (2 days ago, UTC) for the table that was just registered."""
    fqn = (source_meta or {}).get("source_fqn", "")
    if not n or not fqn:
        raise dash.exceptions.PreventUpdate
    try:
        from flask import request as flask_request
        email = flask_request.headers.get("X-Forwarded-Email")
    except Exception:
        email = None
    run = start_job_run("reconciliation", {"business_date": "", "table_filter": fqn,
                                           "triggered_by": f"UI:{email}" if email else "UI:unknown"},
                        notify_email=email or "")
    if not run["ok"]:
        return error_alert(run["message"])
    link = html.A(" Open the run", href=run["run_url"], target="_blank") if run["run_url"] else ""
    return html.Span([f"Started (run {run['run_id']}) for {fqn}.", link], style=MUTED_STYLE)


@callback(
    Output("lo-exec-modal", "is_open"),
    Output("lo-exec-body",  "children"),
    Input("lo-execute-btn", "n_clicks"),
    State("lo-source-meta", "data"),
    State("lo-layers",      "data"),
    State("lo-checks",      "data"),
    State("lo-mode",        "data"),
    background=True,
    running=[(Output("lo-execute-btn-visible", "disabled"), True, False)],      # one click = one save
    prevent_initial_call=True,
)
def execute_onboarding(n, source_meta, layers, checks, mode=None):
    if not n:
        raise dash.exceptions.PreventUpdate

    source_fqn = source_meta.get("source_fqn", "")
    modify = is_modifying(mode, source_fqn)
    steps = []
    all_ok = True

    # A second registration of the same table (a double click, a second tab) must not go through:
    # editing is the only way to change a saved configuration.
    if not modify:
        try:
            configured = has_active_config(source_fqn)
            guard_error = (f"{source_fqn} already has a layer reconciliation configuration. "
                           f"Open the wizard again and choose Modify Configuration.") if configured else ""
        except Exception as e:
            guard_error = f"could not check whether {source_fqn} is already configured: {str(e)[:120]}"
        if guard_error:
            return True, html.Div([
                html.H5("⚠️ Completed with errors", style={"color": "#ffa500", "marginBottom": "16px"}),
                html.Div([html.Span("❌", style={"marginRight": "10px", "fontSize": "18px"}),
                          html.Span("Already configured", style={"fontWeight": "600", "color": "#ff6b6b",
                                                                 "marginRight": "12px"}),
                          html.Small(guard_error, style=MUTED_STYLE)],
                         style={"padding": "8px 0"}),
            ])

    # A single shared connection for the whole run: each step below used to
    # open its own SQL-warehouse session (~1s each), and many layers/checks
    # easily racked up dozens of those sequentially — enough to blow past
    # the Databricks Apps 120s reverse-proxy request timeout and leave the
    # review page's spinner hanging with no visible error.
    conn = get_connection()

    # ── Register layers ───────────────────────────────────────────────────
    # One multi-row INSERT for all layers (RAW + each configured layer)
    # instead of one INSERT per row — same rationale as onboarding.py's
    # column/check batching: cuts N warehouse round-trips (~1-1.5s each)
    # down to 1.
    # The business date column chosen in Step 1 (or SNAPSHOT) is saved on each layer row; the notebook reads it.
    layer_count = 0
    layer_err   = []
    layer_rows, layer_params = [], {"source_fqn": source_fqn}

    # RAW layer (source itself) — no reconciliation_metrics of its own
    layer_rows.append("""(
        :layer_id_0, :source_fqn, 'BRONZE',
        :layer_fqn_0, :layer_catalog_0, :layer_schema_0, :layer_table_0,
        1.0, 0, NULL, :layer_date_0, true, current_timestamp(), 'layer_wizard'
    )""")
    layer_params.update({
        "layer_id_0"      : str(uuid.uuid4()),
        "layer_fqn_0"     : source_fqn,
        "layer_catalog_0" : source_fqn.split(".")[0],
        "layer_schema_0"  : source_fqn.split(".")[1],
        "layer_table_0"   : source_fqn.split(".")[2],
        "layer_date_0"    : (source_meta or {}).get("date_column"),
    })

    for idx, lyr in enumerate(layers, start=1):
        fqn = lyr["fqn"]
        recon_metrics = json.dumps(
            checks.get(
                f"BRONZE_{lyr['layer_name']}", {}
            ).get("AGGREGATE", {}).get("columns", [])
        ) if lyr == layers[0] else json.dumps(
            checks.get(
                f"{layers[layers.index(lyr)-1]['layer_name']}_{lyr['layer_name']}",
                {}
            ).get("AGGREGATE", {}).get("columns", [])
        )
        layer_rows.append(f"""(
            :layer_id_{idx}, :source_fqn, :layer_name_{idx},
            :layer_fqn_{idx}, :layer_catalog_{idx}, :layer_schema_{idx},
            :layer_table_{idx}, :expected_survival_rate_{idx},
            :expected_latency_minutes_{idx}, :reconciliation_metrics_{idx},
            :layer_date_{idx}, true, current_timestamp(), 'layer_wizard'
        )""")
        layer_params.update({
            f"layer_id_{idx}"                 : str(uuid.uuid4()),
            f"layer_name_{idx}"               : lyr["layer_name"],
            f"layer_fqn_{idx}"                : fqn,
            f"layer_catalog_{idx}"            : lyr["catalog"],
            f"layer_schema_{idx}"             : lyr["schema"],
            f"layer_table_{idx}"              : lyr["table"],
            f"expected_survival_rate_{idx}"   : float(lyr.get("survival_rate", 92)) / 100.0,
            f"expected_latency_minutes_{idx}" : int(lyr.get("latency", 120)),
            f"reconciliation_metrics_{idx}"   : recon_metrics,
            f"layer_date_{idx}"               : lyr.get("date_column"),
        })

    try:
        execute_write(
            f"""
            INSERT INTO {PREFIX}uc2_layer_registry_b (
                layer_id, source_fully_qualified_name, layer_name,
                layer_fully_qualified_name, layer_catalog, layer_schema,
                layer_table, expected_survival_rate,
                expected_latency_minutes, reconciliation_metrics, business_date_column, is_active,
                registered_timestamp, registered_by
            ) VALUES {", ".join(layer_rows)}
        """,
            layer_params,
            conn=conn,
        )
        layer_count = len(layer_rows)
    except Exception as e:
        layer_err.append(str(e)[:150])

    if layer_err:
        all_ok = False
    steps.append({
        "label" : "Layers registered",
        "state" : "done" if not layer_err else "error",
        "detail": f"{layer_count} layers" +
                  (f" | {len(layer_err)} errors" if layer_err else ""),
    })

    # ── Register check configs ────────────────────────────────────────────
    # Batched for the same round-trip reason as the layers insert above.
    chk_count = 0
    chk_err   = []
    chk_rows, chk_params = [], {"source_fqn": source_fqn}
    i = 0
    for trans_key, trans_checks in checks.items():
        parts = trans_key.split("_")
        from_layer = parts[0]
        to_layer   = parts[1]
        for chk_id, cfg in trans_checks.items():
            if not cfg.get("enabled", False):
                continue
            chk_rows.append(f"""(
                :layer_check_config_id_{i}, :source_fqn,
                :from_layer_{i}, :to_layer_{i}, :check_type_{i},
                {"NULL" if chk_id in NO_OVERALL_THRESHOLDS else f":default_warning_threshold_{i}"},
                {"NULL" if chk_id in NO_OVERALL_THRESHOLDS else f":default_critical_threshold_{i}"},
                :threshold_unit_{i},
                true, current_timestamp(), 'layer_wizard'
            )""")
            chk_params.update({
                f"layer_check_config_id_{i}"      : str(uuid.uuid4()),
                f"from_layer_{i}"                 : from_layer,
                f"to_layer_{i}"                   : to_layer,
                f"check_type_{i}"                 : chk_id,
                f"threshold_unit_{i}"             : next(
                    c["unit"] for c in CHECK_TYPES if c["id"] == chk_id
                ),
            })
            if chk_id not in NO_OVERALL_THRESHOLDS:      # aggregate: each column has its own; data present: none
                chk_params.update({
                    f"default_warning_threshold_{i}"  : float(cfg.get("warn", 0)),
                    f"default_critical_threshold_{i}" : float(cfg.get("crit", 0)),
                })
            i += 1

    if chk_rows:
        try:
            execute_write(
                f"""
                INSERT INTO {PREFIX}uc2_layer_check_config_b (
                    layer_check_config_id,
                    source_fully_qualified_name,
                    from_layer, to_layer, check_type,
                    default_warning_threshold,
                    default_critical_threshold,
                    threshold_unit, is_active,
                    created_timestamp, created_by
                ) VALUES {", ".join(chk_rows)}
            """,
                chk_params,
                conn=conn,
            )
            chk_count = i
        except Exception as e:
            chk_err.append(str(e)[:150])

    if chk_err:
        all_ok = False
    steps.append({
        "label" : "Check configs created",
        "state" : "done" if not chk_err else "error",
        "detail": f"{chk_count} checks" +
                  (f" | {len(chk_err)} errors" if chk_err else ""),
    })

    # ── Register metric configs (AGGREGATE columns) ───────────────────────
    # Batched across ROW_COUNT + FRESHNESS + all AGGREGATE columns for every
    # transition into a single multi-row INSERT, same round-trip rationale
    # as above.
    met_count = 0
    met_err   = []
    met_rows, met_params = [], {"source_fqn": source_fqn}
    i = 0
    for trans_key, trans_checks in checks.items():
        parts = trans_key.split("_")
        from_layer = parts[0]
        to_layer   = parts[1]

        # ROW_COUNT metric
        if trans_checks.get("ROW_COUNT", {}).get("enabled"):
            rc = trans_checks["ROW_COUNT"]
            met_rows.append(f"""(
                :metric_config_id_{i}, :source_fqn,
                :from_layer_{i}, :to_layer_{i}, 'ROW_COUNT',
                'row_count_survival_rate', NULL, NULL,
                :warning_threshold_{i}, :critical_threshold_{i},
                'PERCENTAGE', true, 1,
                current_timestamp(), 'layer_wizard'
            )""")
            met_params.update({
                f"metric_config_id_{i}"   : str(uuid.uuid4()),
                f"from_layer_{i}"         : from_layer,
                f"to_layer_{i}"           : to_layer,
                f"warning_threshold_{i}"  : float(rc.get("warn", 5)),
                f"critical_threshold_{i}" : float(rc.get("crit", 10)),
            })
            i += 1

        # FRESHNESS metric
        if trans_checks.get("FRESHNESS", {}).get("enabled"):
            met_rows.append(f"""(
                :metric_config_id_{i}, :source_fqn,
                :from_layer_{i}, :to_layer_{i}, 'FRESHNESS',
                :metric_name_{i}, NULL, NULL,
                NULL, NULL,
                'NONE', true, 99,
                current_timestamp(), 'layer_wizard'
            )""")
            met_params.update({
                f"metric_config_id_{i}"   : str(uuid.uuid4()),
                f"from_layer_{i}"         : from_layer,
                f"to_layer_{i}"           : to_layer,
                f"metric_name_{i}"        : f"{to_layer.lower()}_data_presence",
            })
            i += 1

        # AGGREGATE metrics (per column)
        agg_cfg = trans_checks.get("AGGREGATE", {})
        if agg_cfg.get("enabled"):
            for order, col_cfg in enumerate(aggregate_column_rows(agg_cfg), start=2):
                col = col_cfg["column"]
                met_rows.append(f"""(
                    :metric_config_id_{i}, :source_fqn,
                    :from_layer_{i}, :to_layer_{i}, 'AGGREGATE',
                    :metric_name_{i}, :source_column_{i}, :target_column_{i},
                    :warning_threshold_{i}, :critical_threshold_{i},
                    'PERCENTAGE', true, :display_order_{i},
                    current_timestamp(), 'layer_wizard'
                )""")
                met_params.update({
                    f"metric_config_id_{i}"   : str(uuid.uuid4()),
                    f"from_layer_{i}"         : from_layer,
                    f"to_layer_{i}"           : to_layer,
                    f"metric_name_{i}"        : col,
                    f"source_column_{i}"      : col,
                    f"target_column_{i}"      : col,
                    f"warning_threshold_{i}"  : float(col_cfg["warn"]),       # this column's own thresholds
                    f"critical_threshold_{i}" : float(col_cfg["crit"]),
                    f"display_order_{i}"      : order,
                })
                i += 1

    if met_rows:
        try:
            execute_write(
                f"""
                INSERT INTO {PREFIX}uc2_reconciliation_metric_config_b (
                    metric_config_id, source_fully_qualified_name,
                    from_layer, to_layer, check_type, metric_name,
                    source_column, target_column,
                    warning_threshold, critical_threshold,
                    threshold_unit, is_active, display_order,
                    created_timestamp, created_by
                ) VALUES {", ".join(met_rows)}
            """,
                met_params,
                conn=conn,
            )
            met_count = i
        except Exception as e:
            met_err.append(str(e)[:150])

    if met_err:
        all_ok = False
    steps.append({
        "label" : "Metric configs created",
        "state" : "done" if not met_err else "error",
        "detail": f"{met_count} metrics" +
                  (f" | {len(met_err)} errors" if met_err else ""),
    })

    # ── Replace the previous configuration (only after every insert worked) ──
    if not (layer_err or chk_err or met_err):
        try:
            for table_name, id_column, prefix, params in (
                ("uc2_layer_registry_b", "layer_id", "layer_id_", layer_params),
                ("uc2_layer_check_config_b", "layer_check_config_id", "layer_check_config_id_", chk_params),
                ("uc2_reconciliation_metric_config_b", "metric_config_id", "metric_config_id_", met_params),
            ):
                keep = [v for k, v in params.items() if k.startswith(prefix)]
                execute_write(deactivate_previous_sql(table_name, id_column, keep), {"fqn": source_fqn}, conn=conn)
            steps.append({"label": "Replaced previous configuration", "state": "done",
                          "detail": "older layers, checks and metrics of this source are switched off"})
        except Exception as e:
            logger.error(f"deactivating the previous layer configuration failed for {source_fqn}: {e}")
            all_ok = False
            steps.append({"label": "Replaced previous configuration", "state": "error",
                          "detail": f"the new configuration is saved but the old one is still active: {str(e)[:140]}"})
    else:
        steps.append({"label": "Replaced previous configuration", "state": "error",
                      "detail": "skipped because an insert failed; nothing was switched off"})

    # ── The shared Agent 2 job: found, or created when it does not exist yet ──
    job_ready = False
    if all_ok:
        job = ensure_job("reconciliation")
        job_ready = job["ok"]
        steps.append({
            "label": "Reconciliation job",
            "state": "done" if job["ok"] else "error",
            "detail": (job["message"] or f"{JOB_NAMES['reconciliation']} runs {JOB_SCHEDULE_TEXT['reconciliation']}")
                      if job["ok"] else job["message"],
        })

    # Build result modal
    step_items = []
    for s in steps:
        icon  = "✅" if s["state"] == "done" else "❌"
        color = STEP_COMPLETE if s["state"] == "done" else "#ff6b6b"
        step_items.append(
            html.Div([
                html.Span(icon, style={"marginRight": "10px",
                                       "fontSize": "18px"}),
                html.Span(s["label"],
                          style={"fontWeight": "600", "color": color,
                                 "marginRight": "12px"}),
                html.Small(s["detail"], style=MUTED_STYLE),
            ], style={"padding": "8px 0",
                      "borderBottom": f"1px solid {BORDER_COLOR}"})
        )

    summary_color = STEP_COMPLETE if all_ok else "#ffa500"
    body = html.Div([
        html.H5(
            ("✅ Layer configuration updated!" if modify else "✅ Layer onboarding complete!") if all_ok
            else "⚠️ Completed with errors",
            style={"color": summary_color, "marginBottom": "16px"},
        ),
        *step_items,
        *([html.Div([
            dbc.Button("▶ Run now for latest day", id="lo-run-now", color="primary", size="sm", n_clicks=0),
            html.Div(id="lo-run-now-status", style={"marginTop": "8px"}),
        ], style={"marginTop": "16px"})] if job_ready else []),
    ])

    conn.close()

    return True, body


# ── Close modal ───────────────────────────────────────────────────────────────

@callback(
    Output("lo-exec-modal", "is_open", allow_duplicate=True),
    Input("lo-exec-close",  "n_clicks"),
    prevent_initial_call=True,
)
def close_modal(n):
    return False
