# components/sidebar.py — vertical left-nav alternative to navbar_dbc.py

import dash_bootstrap_components as dbc
from dash import dcc, html

from config.settings import TARGET_CATALOG, TARGET_SCHEMA

# Pastel badge / saturated icon color pairs, reused across nav links and
# accordion group headers so each functional area reads as one color story.
_PALETTE = {
    "blue":   {"bg": "#d0ebff", "fg": "#1971c2"},
    "teal":   {"bg": "#c3fae8", "fg": "#0ca678"},
    "green":  {"bg": "#d3f9d8", "fg": "#10b981"},
    "orange": {"bg": "#ffe8cc", "fg": "#e8590c"},
    "purple": {"bg": "#e5dbff", "fg": "#7048e8"},
    "red":    {"bg": "#ffe3e3", "fg": "#e03131"},
    "yellow": {"bg": "#fff3bf", "fg": "#f59e0b"},
    "gray":   {"bg": "#e9ecef", "fg": "#495057"},
}


def _icon_badge(bi_class, color="blue"):
    tone = _PALETTE.get(color, _PALETTE["gray"])
    return html.Span(
        html.I(className=f"bi {bi_class}"),
        className="ds-icon-badge",
        style={"backgroundColor": tone["bg"], "color": tone["fg"]},
    )


def _link(label, href, bi_class=None, color="blue"):
    children = []
    if bi_class:
        children.append(_icon_badge(bi_class, color))
    children.append(html.Span(label, className="ds-nav-label"))
    return dbc.NavLink(children, href=href, active="exact", className="ds-nav-link-icon")


def _group_title(text, bi_class, color):
    return html.Span(
        [_icon_badge(bi_class, color), html.Span(text, className="ds-group-label")],
        className="ds-group-title",
    )


def _group(title, bi_class, color, links):
    heading = _group_title(title, bi_class, color)
    return dbc.AccordionItem(
        dbc.Nav(links, vertical=True, pills=False),
        title=heading,
        item_id=title,
    )


def _agent_group(key, title, icon, color, links):
    return key, _group(title, icon, color, links)


def _scope_picker(domains, scope, picker_id):
    """'Viewing' selector: show the whole app for one domain (its tables and switched-on agents)."""
    if not domains:
        return None
    options = [{"label": "All domains", "value": "ALL"}] + [{"label": d, "value": d} for d in domains]
    return html.Div(
        [
            html.Div("Viewing", className="ds-scope-label"),
            dcc.Dropdown(id=picker_id, options=options, value=scope or "ALL", clearable=False,
                         searchable=False, className="ds-scope-dropdown"),
        ],
        className="ds-scope-picker",
    )


def create_sidebar(visible=None, domains=(), scope="ALL"):
    """``visible`` = agent keys to show (None = all). Fails open to every agent."""
    show = (lambda k: True) if visible is None else (lambda k: k in visible)
    groups = [
        g for key, g in [
            _agent_group("VALIDATION", "Validation Agent", "bi-patch-check-fill", "green", [
                _link("Table Registry", "/table-registry"),
                _link("Column Registry", "/column-registry"),
                _link("Validations", "/validations"),
                _link("Baselines", "/baselines"),
                _link("Baseline Explorer", "/baseline-explorer"),
                _link("Validation Results", "/validation-results"),
            ]),
            _agent_group("RECONCILIATION", "Reconciliation Agent", "bi-arrow-repeat", "blue", [
                _link("Layer Registry", "/layer-registry"),
                _link("Reconciliation Config", "/recon-config"),
                _link("Reconciliation Results", "/reconciliation"),
            ]),
            _agent_group("TRANSFORMATION_REVIEW", "Transformation Agent", "bi-gear-wide-connected", "orange", [
                _link("Transformation Registry", "/transformation-registry"),
                _link("SQL Review", "/sql-review"),
            ]),
            _agent_group("KPI_ASSURANCE", "KPI Assurance Agent", "bi-graph-up-arrow", "teal", [
                _link("KPI Registry", "/kpi-registry"),
                _link("KPI Baselines", "/kpi-baselines"),
                _link("KPI Validation", "/kpi-validation"),
            ]),
        ] if show(key)
    ]
    agent_block = [
        html.Div("Agent Modules", className="ds-sidebar-tier-label"),
        dbc.Accordion(groups, start_collapsed=True, flush=True, className="ds-sidebar-accordion"),
    ] if groups else [
        html.Div("Agent Modules", className="ds-sidebar-tier-label"),
        html.Div("No agents are switched on. Turn one on under Agents per Domain.", className="ds-sidebar-empty"),
    ]
    return html.Div(
        [
            html.Div(
                [
                    html.Span(html.I(className="bi bi-shield-check"), className="ds-logo-tile"),
                    html.Div(
                        [
                            html.Div("DataSentinel", className="ds-brand-name"),
                            html.Div("Data quality platform", className="ds-brand-caption"),
                        ]
                    ),
                ],
                className="ds-sidebar-brand",
            ),

            _scope_picker(domains, scope, "domain-scope-select-side"),

            html.Div(
                [
                dbc.Nav(
                    [
                        _link("Dashboard", "/", "bi-house-door-fill", "blue"),
                        _link("Control Plane", "/control-plane", "bi-diagram-3-fill", "green"),
                        _link("AI Insights", "/ai-insights", "bi-cpu-fill", "purple"),
                        _link("Quality Score", "/quality-score", "bi-bar-chart-line-fill", "teal"),
                        _link("Status", "/status", "bi-broadcast", "orange"),
                        _link("Pipeline Health", "/pipeline-health", "bi-activity", "red"),
                        _link("Agents per Domain", "/agents-per-domain", "bi-toggles", "purple"),
                    ],
                    vertical=True,
                    className="mb-2",
                ),

                html.Div("Wizards", className="ds-sidebar-tier-label"),
                dbc.Accordion(
                    [
                        # Each wizard serves one agent and is hidden with it.
                        _group("Wizards", "bi-magic", "purple", [
                            link for key, link in [
                                ("VALIDATION", _link("Table Onboarding Wizard", "/onboarding", "bi-table")),
                                ("RECONCILIATION", _link("Layer Recon Wizard", "/layer-onboarding", "bi-link-45deg")),
                                ("TRANSFORMATION_REVIEW",
                                 _link("Transformation Wizard", "/transformation-onboarding", "bi-shuffle")),
                                (None, _link("Onboarding History", "/onboarding-history", "bi-clock-history")),
                                ("VALIDATION", _link("Threshold Management", "/threshold-wizard", "bi-sliders")),
                            ] if key is None or show(key)
                        ]),
                    ],
                    start_collapsed=True,
                    flush=True,
                    className="ds-sidebar-accordion",
                ),

                *agent_block,

                html.Div("Reports", className="ds-sidebar-tier-label"),
                dbc.Accordion(
                    [
                        _group("Reports", "bi-folder2-open", "red", [
                            _link("Financial Report", "/financial-report", "bi-cash-coin"),
                            _link("Weekly Report", "/weekly-report", "bi-calendar-week"),
                            _link("Investigation", "/sentinel-investigation", "bi-search"),
                            _link("Cost Analysis", "/cost", "bi-currency-dollar"),
                        ]),
                    ],
                    start_collapsed=True,
                    flush=True,
                    className="ds-sidebar-accordion",
                ),

                dbc.Nav(
                    [_link("Guide", "/user-guide", "bi-book-half", "gray")],
                    vertical=True,
                    className="mt-2",
                ),
                ],
                className="ds-sidebar-scroll",
            ),

            html.Div(
                [
                html.Div(
                    [
                        html.Span(className="ds-env-dot"),
                        html.Div(
                            [
                                html.Div("Workspace data", className="ds-env-label"),
                                html.Div(f"{TARGET_CATALOG}.{TARGET_SCHEMA}", className="ds-env-value"),
                            ],
                            className="ds-env-text",
                        ),
                    ],
                    className="ds-env-chip",
                    title="Catalog and schema this app reads and writes",
                ),

                dbc.Button(
                    [html.I(className="bi bi-layout-text-window me-1"), "Top menu"],
                    id="toggle-to-horizontal-btn",
                    size="sm",
                    outline=True,
                    color="secondary",
                    className="w-100 mt-3",
                ),
                ],
                className="ds-sidebar-foot",
            ),
        ],
        className="ds-sidebar",
    )
