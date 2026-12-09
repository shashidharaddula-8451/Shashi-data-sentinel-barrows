# pages/agents_per_domain.py
"""Admin page: switch each agent on or off per data domain.

A domain is a named group of tables (for example every Barrows table). When an
agent is switched off for a domain, that agent skips the domain's tables on its
next run and its results for them are hidden from the app. Every other agent,
and every other domain, keeps running unchanged. Missing settings always mean
"on", so nothing stops if the settings tables are absent or unreadable.
"""

import json
import logging

import dash
from dash import ALL, MATCH, Input, Output, State, callback, ctx, dcc, html, no_update
import dash_bootstrap_components as dbc

from components.layout_kit import panel
from common.agent_domains import (
    AGENT_KEYS, AGENT_LABELS, active_domains, is_domain_agent_enabled, matches, parse_patterns,
)
from components.alerts import error_alert, info_alert, success_alert, warning_alert
from utils import agent_domain_state as ads

logger = logging.getLogger(__name__)

dash.register_page(__name__, path="/agents-per-domain", name="Agents per Domain")

AGENT_ICONS = {
    "VALIDATION": ("bi-patch-check-fill", "#542082"),
    "RECONCILIATION": ("bi-arrow-repeat", "#2563eb"),
    "TRANSFORMATION_REVIEW": ("bi-gear-wide-connected", "#0891b2"),
    "KPI_ASSURANCE": ("bi-graph-up-arrow", "#64748b"),
}
AGENT_BLURB = {
    "VALIDATION": "Checks volumes, nulls, duplicates and freshness on raw tables",
    "RECONCILIATION": "Compares row counts and totals between bronze, silver and gold",
    "TRANSFORMATION_REVIEW": "Reviews transformation SQL for risky patterns",
    "KPI_ASSURANCE": "Watches gold KPIs against their normal range",
}
NEW_DOMAIN = "__new__"


# ── Small view helpers ─────────────────────────────────────────────────────────────

def _short_time(ts) -> str:
    return str(ts or "")[:16].replace("T", " ")


def _patterns_of(domain_row) -> list:
    raw = domain_row.get("table_patterns")
    try:
        return parse_patterns(json.loads(raw) if isinstance(raw, str) and raw.strip().startswith("[") else raw)
    except Exception:
        return parse_patterns(raw)


AGENT_SHORT = {"VALIDATION": "Validation", "RECONCILIATION": "Reconciliation",
               "TRANSFORMATION_REVIEW": "Transformation", "KPI_ASSURANCE": "KPI"}


def _table_options(editing, search=None, state=None):
    """Checklist options: every registered table, with its agents and current domain."""
    needle = (search or "").strip().lower()
    options = []
    for c in ads.table_choices(editing, state):
        if needle and needle not in c["fqn"]:
            continue
        where = None
        if c["domain"] and c["domain"] != editing:
            where = html.Span(f"now in {c['domain']} - ticking moves it here", className="apd-tbl-other")
        options.append({
            "value": c["fqn"],
            "label": html.Span([
                html.Span(c["fqn"], className="font-monospace"),
                html.Span(", ".join(AGENT_SHORT.get(a, a) for a in c["agents"]), className="apd-tbl-agents"),
                where,
            ], className="apd-tbl-label"),
        })
    return options


def _access_banner(user, editable):
    admins = ads.admin_emails()
    if not admins:
        return warning_alert(
            "Admin list is not configured, so anyone who can open this app can change these "
            "switches. Set DATA_SENTINEL_ADMINS (comma-separated emails) in the app settings "
            "to restrict changes to admins."
        )
    if editable:
        return success_alert(f"Signed in as {user}. You are an admin and can change these switches.")
    return info_alert(
        f"Signed in as {user or 'an unknown user'}. You can view these switches; only an admin can change them."
    )


def _setup_card(state, editable):
    if state["ready"]:
        return None
    if state["setup_needed"]:
        return None  # the settings tables are created automatically on the first switch change
    return error_alert(
        f"Could not read the switches ({state['error']}). Every agent keeps running for every table until this is fixed."
    )


def _grid_state(state):
    """Saved domains plus suggested ones for tables no domain covers yet.

    Suggested rows work like saved ones: the first switch change saves the
    domain automatically, so an admin never has to fill in a form first.
    """
    suggested = []  # auto-suggested domains are not shown; only saved domains get cards
    extra = [
        {"domain_name": s["domain_name"], "description": "",
         "table_patterns": json.dumps(s["table_patterns"]), "is_active": True}
        for s in suggested
    ]
    grid = dict(state)
    grid["domains"] = list(state["domains"]) + extra
    return grid, {s["domain_name"] for s in suggested}


def _caption(domain, agent, state):
    """(text, className) shown under a switch."""
    if not is_domain_agent_enabled(domain, agent, state["settings"]):
        row = state["settings"].get((domain, agent)) or {}
        who = row.get("changed_by") or "unknown"
        return f"Off by {who} · {_short_time(row.get('changed_timestamp'))}", "apd-tile-status apd-off"
    n = len(ads.tables_in_domain(domain, agent, state))
    return (f"Running · {n} table{'s' if n != 1 else ''}" if n else "Running · no tables yet"), "apd-tile-status apd-on"


def _switch_cell(domain, agent, state, editable):
    tables = ads.tables_in_domain(domain, agent, state)
    enabled = is_domain_agent_enabled(domain, agent, state["settings"])
    text, cls = _caption(domain, agent, state)
    detail = html.Small(text, id={"type": "apd-caption", "domain": domain, "agent": agent},
                        className=cls, style={"fontSize": "11px"})
    return html.Td(html.Div([
        dbc.Switch(
            id={"type": "apd-switch", "domain": domain, "agent": agent},
            value=bool(enabled), disabled=not editable, className="mb-0",
            input_style={"cursor": "pointer", "transform": "scale(1.3)"},
        ),
        detail,
    ], className="d-flex flex-column align-items-center gap-1"), className="text-center align-middle")


def _section(title, body):
    """Light collapsible section (native <details>, unaffected by the app's accordion theme)."""
    return html.Details([
        html.Summary(title, className="fw-semibold",
                     style={"cursor": "pointer", "padding": "10px 14px", "fontSize": "15px"}),
        html.Div(body, style={"padding": "4px 14px 14px"}),
    ], className="mb-2", style={"border": "1px solid #e5e7eb", "borderRadius": "8px",
                               "background": "#ffffff"})


def _apply_cell(domain, state, editable):
    return html.Td(html.Div([
        dbc.Button("Apply", id={"type": "apd-apply", "domain": domain}, color="primary",
                   size="sm", n_clicks=0),
        html.Small(id={"type": "apd-row-note", "domain": domain}, className="text-warning",
                   style={"fontSize": "11px"}),
        html.Small(id={"type": "apd-row-msg", "domain": domain}, style={"fontSize": "11px"}),
    ], className="d-flex flex-column align-items-center gap-1") if editable else None,
        className="text-center align-middle")


def _agent_tile(domain, agent, state, editable):
    icon, color = AGENT_ICONS[agent]
    enabled = is_domain_agent_enabled(domain, agent, state["settings"])
    text, cls = _caption(domain, agent, state)
    return dbc.Col(html.Div([
        html.Div(style={"height": "4px", "background": color, "borderRadius": "10px 10px 0 0"}),
        html.Div([
            html.Div([
                html.Span(html.I(className=f"bi {icon}"), className="apd-tile-icon",
                          style={"color": color, "background": "#f3f4f6"}),
                dbc.Switch(
                    id={"type": "apd-switch", "domain": domain, "agent": agent},
                    value=bool(enabled), disabled=not editable, className="mb-0 apd-switch",
                ),
            ], className="d-flex justify-content-between align-items-center"),
            html.Div(f"{AGENT_LABELS[agent]} agent", className="apd-tile-name"),
            html.Div(text, id={"type": "apd-caption", "domain": domain, "agent": agent},
                     className=cls),
        ], className="apd-tile-body"),
    ], className="apd-tile", title=AGENT_BLURB[agent]), xs=12, sm=6, xl=3, className="mb-2")


def _matrix(state, editable, suggested=()):
    domains = active_domains(state["domains"])
    if not domains:
        return html.Div([
            html.I(className="bi bi-diagram-2 fs-3 text-muted"),
            html.P("No registered tables yet. Domains appear here as soon as tables are onboarded.",
                   className="text-muted mt-2 mb-0"),
        ], className="text-center py-4")
    cards = []
    for d in domains:
        name = d["domain_name"]
        total = len({t for a in AGENT_KEYS for t in ads.tables_in_domain(name, a, state)})
        off = [a for a in AGENT_KEYS if not is_domain_agent_enabled(name, a, state["settings"])]
        status = (dbc.Badge("All agents on", color="success", pill=True) if not off else
                  dbc.Badge(f"{len(off)} agent{'s' if len(off) != 1 else ''} off", color="warning", pill=True))
        new = html.Span("Suggested", className="apd-pill ms-2") if name in suggested else None
        cards.append(html.Div([
            html.Div([
                html.Div([
                    html.Span(html.I(className="bi bi-diagram-3-fill"), className="apd-domain-icon"),
                    html.Div([
                        html.Div([html.Span(name, className="apd-domain-name"), new]),
                        html.Div([
                            html.Span(f"{total} table{'s' if total != 1 else ''}", className="apd-pill me-2"),
                            html.Span(", ".join(_patterns_of(d)) or "no pattern", className="apd-pattern"),
                        ], className="mt-1"),
                    ]),
                ], className="d-flex align-items-center gap-3"),
                status,
            ], className="apd-domain-head", title=d.get("description") or ""),
            dbc.Row([_agent_tile(name, a, state, editable) for a in AGENT_KEYS], className="g-3 apd-tiles"),
            html.Div([
                html.Div([
                    html.Div(id={"type": "apd-row-note", "domain": name}, className="apd-unsaved"),
                    html.Div(id={"type": "apd-row-msg", "domain": name}, className="apd-rowmsg"),
                ]),
                dbc.Button([html.I(className="bi bi-check2-circle me-1"), "Apply changes"],
                           id={"type": "apd-apply", "domain": name}, color="primary", n_clicks=0)
                if editable else html.Span("View only", className="apd-pill"),
            ], className="apd-domain-foot"),
        ], className="apd-domain-card"))
    return html.Div(cards)


def _stat(icon, label, value, hint, tone="plain"):
    return html.Div([
        html.Span(html.I(className=f"bi {icon}"), className=f"apd-stat-icon apd-tone-{tone}"),
        html.Div([html.Div(value, className="apd-stat-value"), html.Div(label, className="apd-stat-label"),
                  html.Div(hint, className="apd-stat-hint")]),
    ], className="apd-stat")


def _summary(state):
    domains = ads.domains_active(state)
    pairs = [(d["domain_name"], a) for d in domains for a in AGENT_KEYS]
    off = [(d, a) for d, a in pairs if not is_domain_agent_enabled(d, a, state["settings"])]
    hidden = [AGENT_LABELS[a] for a in AGENT_KEYS if not ads.agent_visible(a, None, state)]
    return dbc.Row([
        dbc.Col(_stat("bi-diagram-3", "Domains", str(len(domains)), "groups of tables"), md=3, className="mb-3"),
        dbc.Col(_stat("bi-toggle-on", "Switches on", str(len(pairs) - len(off)), f"of {len(pairs)} domain and agent pairs",
                      "good"), md=3, className="mb-3"),
        dbc.Col(_stat("bi-toggle-off", "Switches off", str(len(off)), "skipped on the next run",
                      "warn" if off else "plain"), md=3, className="mb-3"),
        dbc.Col(_stat("bi-eye-slash", "Hidden from menu", str(len(hidden)),
                      ", ".join(hidden) if hidden else "every agent is visible",
                      "warn" if hidden else "plain"), md=3, className="mb-3"),
    ])


def _how_it_works():
    steps = [
        ("bi-skip-forward-circle", "Skips that domain's tables",
         "On its next run the agent leaves out every table in the domain. Other domains are untouched."),
        ("bi-eye-slash", "Hides it from the menu and results",
         "Pick a domain in the Viewing box (left menu) to see only its agents. Results of switched-off agents are hidden."),
        ("bi-pause-circle", "Pauses the schedule when it is off everywhere",
         "Each agent runs as one scheduled job for all domains. Its schedule pauses once it is off for every domain, and resumes when you switch it back on."),
    ]
    return html.Div([
        html.Div([
            html.Span(html.I(className=f"bi {icon}"), className="apd-how-icon"),
            html.Div([html.Div(t, className="apd-how-title"), html.Div(d, className="apd-how-text")]),
        ], className="apd-how-step") for icon, t, d in steps
    ], className="apd-how")


def _jobs_panel(rows):
    if not rows:
        return html.Small("Could not look up the scheduled jobs.", className="text-muted")
    body = []
    for r in rows:
        if not r["found"]:
            badge, note = dbc.Badge("Not created", color="secondary", pill=True), "No job with this name in the workspace"
        elif r["paused"] is None:
            badge, note = dbc.Badge("No schedule", color="secondary", pill=True), "Runs only when started by hand"
        elif r["paused"]:
            badge = dbc.Badge("Paused", color="warning", pill=True)
            note = "Paused by an agent switch" if r["by_switch"] else "Paused outside this app"
        else:
            badge, note = dbc.Badge("Scheduled", color="success", pill=True), "Runs on its schedule"
        body.append(html.Tr([html.Td(AGENT_LABELS.get(r["agent"], r["agent"])), html.Td(r["job"], className="font-monospace small"),
                             html.Td(badge), html.Td(note, className="text-muted small")]))
    return dbc.Table([html.Thead(html.Tr([html.Th(h) for h in ("Agent", "Job", "Status", "Note")])), html.Tbody(body)],
                     size="sm", hover=True, responsive=True, className="mb-0")


def _unassigned(state):
    tables = ads.unassigned_tables(state)
    if not tables:
        return html.Small("Every registered table belongs to a domain.", className="text-muted")
    return html.Div([
        html.Small(f"{len(tables)} registered table{'s' if len(tables) != 1 else ''} belong to no domain. "
                   "Every agent always runs for these.", className="text-muted d-block mb-1"),
        html.Ul([html.Li(t, className="font-monospace small") for t in tables[:25]], className="mb-0"),
        html.Small(f"...and {len(tables) - 25} more", className="text-muted") if len(tables) > 25 else None,
    ])


def _history(state):
    if not state["log"]:
        return html.Small("No changes yet.", className="text-muted")
    body = []
    for r in state["log"][:20]:
        on = str(r.get("is_enabled")).lower() not in ("false", "0")
        body.append(html.Tr([
            html.Td(_short_time(r.get("changed_timestamp"))),
            html.Td(r.get("domain_name")),
            html.Td(f"{AGENT_LABELS.get(r.get('agent_key'), r.get('agent_key'))} Agent"),
            html.Td(dbc.Badge("Switched on" if on else "Switched off", color="success" if on else "danger")),
            html.Td(r.get("changed_by")),
            html.Td(r.get("change_reason") or "", className="text-muted"),
        ]))
    return dbc.Table([html.Thead(html.Tr([html.Th(h) for h in ("When", "Domain", "Agent", "Change", "By", "Reason")])),
                      html.Tbody(body)], size="sm", hover=True, responsive=True, className="mb-0")


def _suggestion_buttons(state, editable):
    sugg = []  # suggestions are switched off
    if not sugg:
        return None
    return html.Div([
        html.Small("Suggested from registered tables (click to fill the form, then review and save):",
                   className="text-muted d-block mb-1"),
        html.Div([
            dbc.Button(f"{s['domain_name']} ({s.get('table_count', len(s.get('tables', [])))} tables)",
                       id={"type": "apd-suggest", "index": i}, size="sm", outline=True, color="secondary",
                       className="me-2 mb-1", disabled=not editable)
            for i, s in enumerate(sugg)
        ]),
    ], className="mb-3")


# ── Layout ─────────────────────────────────────────────────────────────────────────────

def _card(title, icon, body, subtitle=None):
    return dbc.Card([
        dbc.CardHeader(html.Div([
            html.H5([html.I(className=f"bi {icon} me-2"), title], className="mb-0"),
            html.Small(subtitle, className="text-muted") if subtitle else None,
        ])),
        dbc.CardBody(body),
    ], className="mb-3 shadow-sm")


layout = dbc.Container([
    dcc.Store(id="apd-refresh", data=0),
    dcc.Store(id="apd-suggest-store"),
    dcc.Store(id="apd-saved-all", data={}),
    html.H2("Agents per domain"),
    html.P("Choose which agents run for each domain. Nothing is deleted: registrations and earlier results "
           "stay, and switching an agent back on resumes it.", className="text-muted mb-3"),
    html.Div(id="apd-summary"),
    panel("How switching works", _how_it_works(), collapsed=True),
    html.Div(id="apd-access", className="mb-3"),
    html.Div(id="apd-setup"),
    html.Div(id="apd-msg", className="mb-2"),
    html.Div(id="apd-matrix"),
    html.Small("Change the switches on a domain, then click Apply changes to save them. Every change is logged with your email.",
               className="text-muted d-block mt-2 mb-4"),
    _section("Scheduled jobs", html.Div(id="apd-jobs")),
    _section("Change which tables belong to a domain", [
            html.Div(id="apd-suggestions"),
            dbc.Label("Domain", html_for="apd-edit-select", className="small"),
            dcc.Dropdown(id="apd-edit-select", value=NEW_DOMAIN, clearable=False, className="mb-2"),
            dbc.Label("Name (lowercase letters, digits, underscores)", html_for="apd-name", className="small"),
            dbc.Input(id="apd-name", placeholder="barrows", className="mb-2"),
            dbc.Label("Description", html_for="apd-desc", className="small"),
            dbc.Input(id="apd-desc", placeholder="Barrows campaign, placement and measurement tables", className="mb-2"),
            dbc.Label("Tables in this domain", html_for="apd-tables", className="small mb-0"),
            html.Small("Tick every table that belongs to this domain. Untick a table to take it out of the domain; "
                       "its registrations and results are kept.", className="text-muted d-block mb-1"),
            dbc.Input(id="apd-table-search", placeholder="Filter the list, e.g. barrows", size="sm",
                      debounce=True, className="mb-1"),
            html.Div(dbc.Checklist(id="apd-tables", options=[], value=[], className="apd-table-list"),
                     className="apd-table-box mb-2"),
            dbc.Label("Also add new tables automatically when their name matches (optional)",
                      html_for="apd-auto", className="small mb-0"),
            html.Small("For example comms_media_prd.exposure_data_asset.*barrows*. A table you untick stays out "
                       "even if it matches.", className="text-muted d-block mb-1"),
            dbc.Input(id="apd-auto", placeholder="comms_media_prd.exposure_data_asset.*barrows*",
                      className="mb-2 font-monospace"),
            html.Div(id="apd-preview", className="mb-2"),
            html.Div([
                dbc.Button([html.I(className="bi bi-save me-1"), "Save domain"], id="apd-save-btn", color="primary",
                           size="sm", className="me-2"),
                dcc.ConfirmDialogProvider(
                    dbc.Button([html.I(className="bi bi-archive me-1"), "Retire domain"], color="outline-danger",
                               size="sm", id="apd-retire-inner"),
                    id="apd-retire-confirm",
                    message="Retire this domain? Its tables will run with every agent again. History is kept and "
                            "you can restore it later by saving a domain with the same name.",
                ),
            ]),
    ]),
    _section("Tables without a domain", html.Div(id="apd-unassigned")),
    _section("Recent changes", html.Div(id="apd-history")),
], fluid=True)


# ── Callbacks ──────────────────────────────────────────────────────────────────────────

@callback(
    Output("apd-access", "children"),
    Output("apd-setup", "children"),
    Output("apd-matrix", "children"),
    Output("apd-unassigned", "children"),
    Output("apd-history", "children"),
    Output("apd-edit-select", "options"),
    Output("apd-suggestions", "children"),
    Output("apd-suggest-store", "data"),
    Output("apd-saved-all", "data"),
    Output("apd-summary", "children"),
    Output("apd-jobs", "children"),
    Input("apd-refresh", "data"),
)
def render(_refresh):
    state = ads.load_state(force=bool(_refresh))
    user = ads.current_user()
    editable = ads.can_edit(user)
    options = [{"label": "New domain", "value": NEW_DOMAIN}] + [
        {"label": d["domain_name"], "value": d["domain_name"]} for d in ads.domains_active(state)
    ]
    sugg = ads.suggestions(state)
    grid, suggested = _grid_state(state)
    return (
        _access_banner(user, editable),
        _setup_card(state, editable),
        _matrix(grid, editable, suggested),
        _unassigned(state),
        _history(state),
        options,
        _suggestion_buttons(state, editable),
        sugg,
        _saved_map(grid),
        _summary(state),
        _jobs_panel(ads.job_status(state)),
    )


def _saved_map(state):
    """{domain: {agent: saved on/off}} for every row in the grid."""
    return {d["domain_name"]: {a: is_domain_agent_enabled(d["domain_name"], a, state["settings"])
                               for a in AGENT_KEYS}
            for d in active_domains(state["domains"])}


def _toast(ok, msg):
    return dbc.Alert(msg, color="success" if ok else "danger", dismissable=True,
                     duration=4000 if ok else None, className="py-2 mb-0")


@callback(
    Output({"type": "apd-row-note", "domain": ALL}, "children"),
    Input({"type": "apd-switch", "domain": ALL, "agent": ALL}, "value"),
    Input("apd-saved-all", "data"),
    prevent_initial_call=True,
)
def mark_unsaved(values, saved):
    """Show 'Unsaved changes' on rows whose switches differ from what is saved. Saves nothing."""
    saved = saved or {}
    dirty = set()
    for spec, value in zip(ctx.inputs_list[0], values or []):
        d, a = spec["id"]["domain"], spec["id"]["agent"]
        if bool(value) != bool(saved.get(d, {}).get(a, True)):
            dirty.add(d)
    return ["Unsaved changes - click Apply" if o["id"]["domain"] in dirty else ""
            for o in ctx.outputs_list]


@callback(
    Output("apd-saved-all", "data", allow_duplicate=True),
    Output("agent-switch-version", "data"),
    Output({"type": "apd-row-msg", "domain": ALL}, "children"),
    Output({"type": "apd-row-msg", "domain": ALL}, "className"),
    Output({"type": "apd-caption", "domain": ALL, "agent": ALL}, "children"),
    Output({"type": "apd-caption", "domain": ALL, "agent": ALL}, "className"),
    Input({"type": "apd-apply", "domain": ALL}, "n_clicks"),
    State({"type": "apd-switch", "domain": ALL, "agent": ALL}, "value"),
    State("apd-saved-all", "data"),
    State("agent-switch-version", "data"),
    prevent_initial_call=True,
)
def apply_row(_clicks, values, saved_all, version):
    """Save one domain's switches when that row's Apply button is clicked."""
    msg_ids = [o["id"] for o in ctx.outputs_list[2]]
    caption_ids = [o["id"] for o in ctx.outputs_list[4]]
    keep_msgs = [no_update] * len(msg_ids)
    keep_caps = [no_update] * len(caption_ids)
    trig = ctx.triggered_id
    if not isinstance(trig, dict) or not any(t.get("value") for t in ctx.triggered):
        return no_update, no_update, keep_msgs, list(keep_msgs), keep_caps, list(keep_caps)  # drawn, not clicked
    domain = trig["domain"]
    wanted = {spec["id"]["agent"]: bool(v)
              for spec, v in zip(ctx.states_list[0], values or []) if spec["id"]["domain"] == domain}

    def row_result(note, cls, saved=no_update, captions=None, bump=no_update):
        msgs = [note if i["domain"] == domain else no_update for i in msg_ids]
        classes = [cls if i["domain"] == domain else no_update for i in msg_ids]
        if captions is None:
            return saved, bump, msgs, classes, keep_caps, list(keep_caps)
        texts = [captions[i["agent"]][0] if i["domain"] == domain else no_update for i in caption_ids]
        caps = [captions[i["agent"]][1] if i["domain"] == domain else no_update for i in caption_ids]
        return saved, bump, msgs, classes, texts, caps

    state = ads.load_state(force=True)
    errors = []
    if domain not in {d["domain_name"] for d in ads.domains_active(state)}:
        sugg = next((s for s in ads.suggestions(state) if s["domain_name"] == domain), None)
        ok, msg = (ads.save_domain(domain, "", sugg["table_patterns"]) if sugg
                   else (False, f"Domain '{domain}' is no longer available. Reload the page."))
        if not ok:
            return row_result(f"Not saved: {msg}", "text-danger")
        state = ads.load_state(force=True)

    changed = []
    for agent, on in wanted.items():
        if on == is_domain_agent_enabled(domain, agent, state["settings"]):
            continue
        ok, msg = ads.save_switch(domain, agent, on, "")
        if ok:
            changed.append(f"{AGENT_LABELS.get(agent, agent)} {'on' if on else 'off'}")
        else:
            errors.append(msg)

    fresh, _ = _grid_state(ads.load_state(force=True))
    saved_all = dict(saved_all or {})
    saved_all[domain] = {a: is_domain_agent_enabled(domain, a, fresh["settings"]) for a in AGENT_KEYS}
    captions = {a: _caption(domain, a, fresh) for a in AGENT_KEYS}
    if errors:
        note, cls = "Not saved: " + "; ".join(errors), "text-danger"
    elif changed:
        note = "Applied: " + ", ".join(changed) + ". Takes effect on each agent's next run."
        try:
            jobs = ads.sync_job_schedules(ads.load_state(force=True))
        except Exception:  # never let a schedule problem hide a saved switch
            jobs = []
        if jobs:
            note += " " + " ".join(jobs)
        cls = "text-success"
    else:
        note, cls = "No changes to apply.", "text-muted"
    return row_result(note, cls, saved_all, captions, bump=(version or 0) + 1)


@callback(
    Output("apd-tables", "options"),
    Input("apd-edit-select", "value"),
    Input("apd-table-search", "value"),
    Input("apd-refresh", "data"),
)
def table_options(selected, search, _refresh):
    """Only the list changes here; ticks are kept (also for tables hidden by the filter)."""
    return _table_options(None if selected in (None, NEW_DOMAIN) else selected, search)


@callback(
    Output("apd-name", "value"),
    Output("apd-name", "disabled"),
    Output("apd-desc", "value"),
    Output("apd-tables", "value"),
    Output("apd-auto", "value"),
    Input("apd-edit-select", "value"),
    Input({"type": "apd-suggest", "index": ALL}, "n_clicks"),
    Input("apd-refresh", "data"),
    State("apd-suggest-store", "data"),
    prevent_initial_call=True,
)
def fill_form(selected, _clicks, _refresh, sugg):
    """Picking a domain ticks the tables that belong to it today."""
    trig = ctx.triggered_id
    if isinstance(trig, dict) and trig.get("type") == "apd-suggest":
        if not ctx.triggered or not ctx.triggered[0]["value"]:
            return (no_update,) * 5
        s = (sugg or [])[trig["index"]] if trig["index"] < len(sugg or []) else None
        if not s:
            return (no_update,) * 5
        pats = s.get("table_patterns") or s.get("patterns") or []
        ticked = [c["fqn"] for c in ads.table_choices() if any(matches(c["fqn"], p) for p in pats)]
        auto = ", ".join(p for p in pats if any(ch in p for ch in "*?"))
        return s["domain_name"], False, s.get("description") or "", ticked, auto
    if selected in (None, NEW_DOMAIN):
        return "", False, "", [], ""
    row = next((d for d in ads.domains_active() if d["domain_name"] == selected), None)
    if not row:
        return "", False, "", [], ""
    ticked, extra = ads.split_domain_patterns(selected)
    return selected, True, row.get("description") or "", ticked, ", ".join(extra)


@callback(
    Output("apd-preview", "children"),
    Input("apd-tables", "value"),
    Input("apd-auto", "value"),
    State("apd-edit-select", "value"),
)
def preview(ticked, auto, selected):
    editing = None if selected in (None, NEW_DOMAIN) else selected
    if not ticked and not (auto or "").strip():
        return html.Small("Tick the tables of this domain to see what it will cover.", className="text-muted")
    patterns = ads.compose_patterns(ticked, auto)
    p = ads.preview_patterns(patterns, editing=editing)
    if editing:
        before = set(ads.domain_tables(editing))
        after = {t for ts in p["per_agent"].values() for t in ts}
        removed = sorted(before - after)
    else:
        removed = []
    if not p["total"]:
        return warning_alert("No registered table is ticked or matches yet. You can still save the pattern.")
    lines = [html.Small(f"Covers {p['total']} registered table{'s' if p['total'] != 1 else ''}:", className="d-block")]
    if removed:
        lines.append(html.Small(f"Taken out of {editing}: " + ", ".join(removed[:5])
                                + (f" and {len(removed) - 5} more" if len(removed) > 5 else ""),
                                className="d-block text-danger"))
    for agent, tables in p["per_agent"].items():
        lines.append(html.Small(f"{AGENT_LABELS.get(agent, agent)} Agent: {len(tables)}", className="d-block text-muted"))
    if p["moved"]:
        lines.append(html.Small("Would move from another domain: " + ", ".join(p["moved"][:5]),
                                className="d-block text-warning"))
    if p["kept_elsewhere"]:
        lines.append(html.Small("Stay in a more specific domain: " + ", ".join(p["kept_elsewhere"][:5]),
                                className="d-block text-muted"))
    return html.Div(lines, className="border rounded p-2 bg-light")


@callback(
    Output("apd-msg", "children", allow_duplicate=True),
    Output("apd-refresh", "data", allow_duplicate=True),
    Input("apd-save-btn", "n_clicks"),
    Input("apd-retire-confirm", "submit_n_clicks"),
    State("apd-edit-select", "value"),
    State("apd-name", "value"),
    State("apd-desc", "value"),
    State("apd-tables", "value"),
    State("apd-auto", "value"),
    State("apd-refresh", "data"),
    prevent_initial_call=True,
)
def write_domain(_save, _retire, selected, name, desc, ticked, auto, refresh):
    trig = ctx.triggered_id
    if not ctx.triggered or not ctx.triggered[0]["value"]:
        return no_update, no_update
    editing = None if selected in (None, NEW_DOMAIN) else selected
    if trig == "apd-save-btn":
        ok, msg = ads.save_domain_tables(name, desc or "", ticked or [], auto or "", editing=editing)
    elif trig == "apd-retire-confirm":
        if not editing:
            return warning_alert("Pick an existing domain under Domain first."), no_update
        ok, msg = ads.retire_domain(editing)
    else:
        return no_update, no_update
    return (success_alert(msg) if ok else error_alert(msg)), (refresh or 0) + 1
