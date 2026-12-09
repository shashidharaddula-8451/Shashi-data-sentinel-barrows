# components/navbar_dbc.py  — top header + menu row (look follows the shared Hub style)
#
# Layout:  [ brand ............................ tagline ]   white bar
#          =========================================== purple accent line
#          Dashboard  Control Plane  Wizards v  ...      menu row (underlined active tab)
#
# Ids used elsewhere (keep): navbar-toggler, navbar-collapse, toggle-to-vertical-btn.
# All colours and sizes live in assets/custom.css (classes ds-header*, ds-menu*).

import dash_bootstrap_components as dbc
from dash import dcc, html

from config.settings import TARGET_CATALOG, TARGET_SCHEMA


def _dd_menu(label, items):
    return dbc.DropdownMenu(
        label=label, children=items, nav=True, in_navbar=True,
        toggle_class_name="ds-menu-toggle",
        class_name="ds-menu-dropdown",
    )


def _dd_item(label, href, icon=None):
    # The icon argument is kept so existing calls keep working; menus are text-only.
    return dbc.DropdownMenuItem(label, href=href, class_name="ds-menu-item")


def _dd_header(text):
    return dbc.DropdownMenuItem(text, header=True, class_name="ds-menu-header")


def _dd_divider():
    return dbc.DropdownMenuItem(divider=True)


def _link(label, href, exact=False):
    return dbc.NavItem(
        dbc.NavLink(
            label, href=href, active="exact" if exact else "partial",
            class_name="ds-menu-link",
        )
    )


def create_navbar(visible=None, domains=(), scope="ALL"):
    show = (lambda k: True) if visible is None else (lambda k: k in visible)
    brand = html.Div(
        dbc.Container(
            [
                html.A(
                    [
                        html.Span(html.I(className="bi bi-shield-check"), className="ds-logo-tile"),
                        html.Span("DataSentinel", className="ds-brand-name"),
                        html.Span("Data quality platform", className="ds-brand-caption"),
                    ],
                    href="/",
                    className="ds-brand",
                ),
                *([html.Div(dcc.Dropdown(
                        id="domain-scope-select-top",
                        options=[{"label": "All domains", "value": "ALL"}] + [{"label": d, "value": d} for d in domains],
                        value=scope or "ALL", clearable=False, searchable=False,
                        className="ds-scope-dropdown ds-scope-dropdown-top"),
                        className="ds-scope-picker-top",
                        title="Show the whole app for one domain: its tables and the agents switched on for it")]
                  if domains else []),
                html.Div(
                    [
                        html.Span(className="ds-env-dot"),
                        html.Span(f"{TARGET_CATALOG}.{TARGET_SCHEMA}", className="ds-env-value"),
                    ],
                    className="ds-env-chip ds-env-chip-inline",
                    title="Catalog and schema this app reads and writes",
                ),
                dbc.Button(
                    [html.I(className="bi bi-layout-sidebar me-1"), "Side menu"],
                    id="toggle-to-vertical-btn",
                    size="sm",
                    outline=True,
                    color="secondary",
                    className="ds-menu-switch",
                ),
            ],
            fluid=True,
            className="ds-header-inner",
        ),
        className="ds-header-top",
    )

    menu = dbc.Navbar(
        dbc.Container(
            [
                dbc.NavbarToggler(id="navbar-toggler", class_name="ds-menu-toggler"),
                dbc.Collapse(
                    dbc.Nav(
                        [
                            _link("Dashboard", "/", exact=True),
                            _link("Control Plane", "/control-plane"),

                            # Each wizard serves one agent and is hidden with it.
                            _dd_menu("Wizards", [
                                *([_dd_item("Table Onboarding Wizard", "/onboarding")] if show("VALIDATION") else []),
                                *([_dd_item("Layer Recon Wizard", "/layer-onboarding")] if show("RECONCILIATION") else []),
                                *([_dd_item("Transformation Wizard", "/transformation-onboarding")]
                                  if show("TRANSFORMATION_REVIEW") else []),
                                _dd_item("Onboarding History", "/onboarding-history"),
                                *([_dd_divider(), _dd_item("Threshold Management", "/threshold-wizard")]
                                  if show("VALIDATION") else []),
                            ]),

                            _link("AI Insights", "/ai-insights"),
                            _link("Quality Score", "/quality-score"),
                            _link("Status", "/status"),
                            _link("Health", "/pipeline-health"),
                            _link("Agents per Domain", "/agents-per-domain"),

                            *([
                                _dd_menu("Validation Agent", [
                                _dd_header("Configuration"),
                                _dd_item("Table Registry", "/table-registry"),
                                _dd_item("Column Registry", "/column-registry"),
                                _dd_item("Validations", "/validations"),
                                _dd_item("Baselines", "/baselines"),
                                _dd_item("Baseline Explorer", "/baseline-explorer"),
                                _dd_divider(),
                                _dd_header("Results"),
                                _dd_item("Validation Results", "/validation-results"),
                            ])
                            ] if show("VALIDATION") else []),

                            *([
                                _dd_menu("Reconciliation Agent", [
                                _dd_header("Configuration"),
                                _dd_item("Layer Registry", "/layer-registry"),
                                _dd_item("Reconciliation Config", "/recon-config"),
                                _dd_divider(),
                                _dd_header("Results"),
                                _dd_item("Reconciliation Results", "/reconciliation"),
                            ])
                            ] if show("RECONCILIATION") else []),

                            *([
                                _dd_menu("Transformation Agent", [
                                _dd_header("Configuration"),
                                _dd_item("Transformation Registry", "/transformation-registry"),
                                _dd_divider(),
                                _dd_header("Results"),
                                _dd_item("SQL Review", "/sql-review"),
                            ])
                            ] if show("TRANSFORMATION_REVIEW") else []),

                            *([
                                _dd_menu("KPI Assurance Agent", [
                                _dd_header("Configuration"),
                                _dd_item("KPI Registry", "/kpi-registry"),
                                _dd_item("KPI Baselines", "/kpi-baselines"),
                                _dd_divider(),
                                _dd_header("Results"),
                                _dd_item("KPI Validation", "/kpi-validation"),
                            ])
                            ] if show("KPI_ASSURANCE") else []),

                            _dd_menu("Reports", [
                                _dd_item("Financial Report", "/financial-report"),
                                _dd_item("Weekly Report", "/weekly-report"),
                                _dd_item("Investigation", "/sentinel-investigation"),
                                _dd_divider(),
                                _dd_item("Cost Analysis", "/cost"),
                            ]),

                            _link("Guide", "/user-guide"),

                        ],
                        navbar=True,
                        class_name="ds-menu-nav",
                    ),
                    id="navbar-collapse", navbar=True,
                ),
            ],
            fluid=True,
            className="ds-header-inner",
        ),
        class_name="ds-menu-row",
        color="white",
    )

    return html.Div([brand, menu], className="ds-header")
