# app.py

import dash
import dash_bootstrap_components as dbc
import dash_mantine_components as dmc
import diskcache
from components.navbar_dbc import create_navbar
from components.sidebar import create_sidebar
from config.settings import validate_config
from config.settings import TARGET_CATALOG, TARGET_SCHEMA
import logging
import threading
import plotly.graph_objects as go
import plotly.io as pio
from dash import html, dcc, Input, Output, State, DiskcacheManager
from db.schema_check import get_schema_snapshot
from db.connection import execute_write

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# One look for every chart: clean white base, Inter font, a calm colour sequence.
# Charts that set their own colours (status colours etc.) keep them.
pio.templates["sentinel"] = go.layout.Template(
    layout=dict(
        font=dict(family="Inter, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif", color="#374151"),
        colorway=["#542082", "#2563eb", "#0891b2", "#64748b", "#9ca3af", "#f59e0b", "#e11d48"],
        xaxis=dict(gridcolor="#eceef2", linecolor="#e5e7eb", zerolinecolor="#e5e7eb"),
        yaxis=dict(gridcolor="#eceef2", linecolor="#e5e7eb", zerolinecolor="#e5e7eb"),
        hoverlabel=dict(bgcolor="#111827", font=dict(color="#ffffff")),
    )
)
pio.templates.default = "plotly_white+sentinel"

config_valid = validate_config()
_schema_snapshot = {"details": [], "missing": {}, "available": {}}
_schema_lock = threading.Lock()

# Backs the wizard "background=True" callbacks (e.g. onboarding execution):
# Databricks Apps' reverse proxy hard-kills any single HTTP request past 120s
# with no way to configure it, so long onboarding runs must execute out of
# request/response cycle. Dash polls job status itself with short requests,
# so no request-level change is needed beyond marking those callbacks
# background=True. /tmp is guaranteed writable in the app container; the
# source code path is not.
background_callback_manager = DiskcacheManager(
    diskcache.Cache("/tmp/data_sentinel_cache")
)

app = dash.Dash(
    __name__,
    use_pages=True,
    external_stylesheets=[
        dbc.themes.BOOTSTRAP,
        "https://cdn.jsdelivr.net/npm/bootstrap-icons@1.11.3/font/bootstrap-icons.min.css",
    ],
    suppress_callback_exceptions=True,
    background_callback_manager=background_callback_manager,
)

server = app.server


def get_config_banner():
    alerts = []
    if not config_valid:
        alerts.append(
            dmc.Alert(
                title="Configuration Warning",
                children=(
                    "Database environment variables are not set. "
                    "Please configure DATABRICKS_HOST, DATABRICKS_TOKEN, "
                    "and DATABRICKS_HTTP_PATH in the Databricks Apps settings."
                ),
                color="yellow",
                variant="filled",
                withCloseButton=True,
                radius=0,
                mb=8,
            )
        )
    with _schema_lock:
        details = list((_schema_snapshot or {}).get("details") or [])
    if details:
        alerts.append(
            dmc.Alert(
                title="Database setup is incomplete",
                children=html.Ul(
                    [
                        html.Li(
                            f"Database setup is incomplete: missing column "
                            f"{item.get('table')}.{item.get('column')}. "
                            f"Run migration {item.get('migration')}."
                        )
                        for item in details
                    ],
                    className="mb-0",
                ),
                color="red",
                variant="filled",
                withCloseButton=False,
                radius=0,
                mb=0,
            )
        )
    return html.Div(alerts) if alerts else html.Div()


app.layout = dmc.MantineProvider(
    forceColorScheme="light",
    theme={
        "primaryColor": "brand",
        "primaryShade": 7,
        "fontFamily": "Inter, -apple-system, BlinkMacSystemFont, Segoe UI, Roboto, sans-serif",
        "colors": {
            # 84.51 purple scale (lightest to darkest) shared with assets/custom.css.
            "brand": [
                "#f5f1f9", "#e8dff1", "#d4c3e5", "#bba0d3", "#9c78bc",
                "#7d52a3", "#65398d", "#542082", "#431a68", "#34134f",
            ],
        },
        "components": {
            "Card": {"defaultProps": {"radius": "md", "withBorder": True}},
            "Button": {"defaultProps": {"radius": "md"}},
            "TextInput": {"defaultProps": {"radius": "md"}},
            "Select": {"defaultProps": {"radius": "md"}},
            "Badge": {"defaultProps": {"radius": "sm"}},
            "Paper": {"defaultProps": {"radius": "md"}},
        },
    },
    children=[
        dcc.Store(id="nav-mode-store", storage_type="local", data="vertical"),
        dcc.Store(id="domain-scope-store", storage_type="local", data="ALL"),
        dcc.Store(id="agent-switch-version", data=0),
        dcc.Location(id="app-location", refresh=False),
        # Reloads the page after the Viewing domain changes, so every page
        # re-reads its data for the new domain (the choice travels in a cookie).
        dcc.Location(id="app-scope-reload", refresh=True),
        dcc.Interval(id="app-setup-banner-poll", interval=15 * 1000, n_intervals=0),
        html.Div(
            id="app-navbar-container",
            children=[create_navbar()],
        ),
        html.Div(
            [
                html.Div(id="app-sidebar-container", children=[create_sidebar()]),
                html.Div(
                    id="app-page-content",
                    children=[
                        html.Div(id="app-setup-banner", children=get_config_banner()),
                        html.Div(id="app-agent-guard"),
                        html.Div(dash.page_container, id="app-page-body"),
                    ],
                ),
            ],
            id="app-shell-body",
        ),
    ]
)


def _run_startup_date_advice_cache_migration() -> None:
    try:
        table_name = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_date_column_profile_b"
        execute_write(
            f"""
            CREATE TABLE IF NOT EXISTS {table_name} (
                fully_qualified_name STRING,
                profiled_at TIMESTAMP,
                sample_percent DOUBLE,
                recommended_column STRING,
                profile_json STRING,
                duration_ms BIGINT
            )
            """
        )
        logger.info("Startup migration ensured %s exists.", table_name)
    except Exception:
        logger.exception("Startup migration for uc1_date_column_profile_b failed.")


threading.Thread(
    target=_run_startup_date_advice_cache_migration,
    name="date-advice-cache-migration-startup",
    daemon=True,
).start()


def _run_startup_schema_check() -> None:
    global _schema_snapshot
    snapshot = get_schema_snapshot(force=True, ttl_seconds=300)
    with _schema_lock:
        _schema_snapshot = snapshot
    for item in snapshot.get("details") or []:
        logger.error(
            "Missing required column %s.%s. Run migration %s.",
            item.get("table"),
            item.get("column"),
            item.get("migration"),
        )


threading.Thread(target=_run_startup_schema_check, name="schema-check-startup", daemon=True).start()


@app.callback(
    Output("app-setup-banner", "children"),
    Input("app-setup-banner-poll", "n_intervals"),
    Input("app-location", "pathname"),
    prevent_initial_call=False,
)
def refresh_setup_banner(_n_intervals, _pathname):
    return get_config_banner()


# ── Navbar / sidebar mode switching ─────────────────────────────────────────

# ── Menus follow the agent switches ──────────────────────────────────────────

def _menu_inputs(_store_scope=None, force=False):
    """(visible agent keys or None, domain names, scope). Fails open to every agent.

    The scope comes from the Viewing cookie, the same value every data query
    uses, so the menus and the data always agree.
    """
    try:
        from utils import agent_domain_state as ads
        state = ads.load_state(force=force)
        domains = [d["domain_name"] for d in ads.domains_active(state)]
        scope = ads.current_scope(state)
        return ads.visible_agents(scope, state), domains, scope
    except Exception:
        logger.exception("Could not read agent switches for the menu; showing every agent.")
        return None, [], "ALL"


@app.callback(
    Output("domain-scope-store", "data"),
    Output("app-scope-reload", "href"),
    Input("domain-scope-select-side", "value"),
    Input("domain-scope-select-top", "value"),
    State("app-location", "pathname"),
    State("app-location", "search"),
    prevent_initial_call=True,
)
def remember_domain_scope(side, top, pathname, search):
    """Viewing box changed: keep the domain in a cookie and reload the page."""
    from utils import agent_domain_state as ads
    value = side if dash.ctx.triggered_id == "domain-scope-select-side" else top
    if not value or value == ads.current_scope():
        return dash.no_update, dash.no_update  # menus redrawn, nothing picked
    dash.callback_context.response.set_cookie(
        ads.SCOPE_COOKIE, str(value), max_age=365 * 24 * 3600, samesite="Lax", secure=True, path="/")
    return value, f"{pathname or '/'}{search or ''}"


@app.callback(
    Output("app-agent-guard", "children"),
    Output("app-page-body", "style"),
    Input("app-location", "pathname"),
    Input("agent-switch-version", "data"),
)
def guard_agent_pages(pathname, _version):
    """An agent switched off for the Viewing domain: its pages show a notice instead."""
    try:
        from utils import agent_domain_state as ads
        agent = ads.agent_for_path(pathname)
        if not agent:
            return None, None
        state = ads.load_state()
        scope = ads.current_scope(state)
        if ads.agent_visible(agent, scope, state):
            return None, None
        label = ads.AGENT_LABELS.get(agent, agent)
        where = f"the {scope} domain" if scope != ads.SCOPE_ALL else "every domain"
        notice = dmc.Alert(
            title=f"{label} Agent is switched off for {where}",
            children=html.Span([
                "An admin switched this agent off, so its pages and results are hidden. ",
                "Pick another domain in the Viewing box, or ask an admin to switch it on under ",
                dcc.Link("Agents per Domain", href="/agents-per-domain"), ".",
            ]),
            color="gray", variant="light", radius="md", m="md",
        )
        return notice, {"display": "none"}
    except Exception:
        logger.exception("Agent page guard failed; showing the page.")
        return None, None


@app.callback(
    Output("app-sidebar-container", "children"),
    Output("app-navbar-container", "children"),
    Input("domain-scope-store", "data"),
    Input("agent-switch-version", "data"),
)
def rebuild_menus(scope, version):
    visible, domains, scope = _menu_inputs(scope or "ALL", force=bool(version))
    return create_sidebar(visible, domains, scope), create_navbar(visible, domains, scope)


@app.callback(
    Output("nav-mode-store", "data"),
    Input("toggle-to-vertical-btn", "n_clicks"),
    Input("toggle-to-horizontal-btn", "n_clicks"),
    prevent_initial_call=True,
)
def switch_nav_mode(_to_vertical, _to_horizontal):
    # Buttons are re-created whenever the menus are rebuilt; that must not count as a click.
    if not any(t.get("value") for t in (dash.ctx.triggered or [])):
        return dash.no_update
    trigger = dash.ctx.triggered_id
    if trigger == "toggle-to-vertical-btn":
        return "vertical"
    if trigger == "toggle-to-horizontal-btn":
        return "horizontal"
    return dash.no_update


@app.callback(
    Output("app-navbar-container", "style"),
    Output("app-sidebar-container", "style"),
    Output("app-shell-body", "className"),
    Input("app-location", "pathname"),
    Input("nav-mode-store", "data"),
)
def toggle_navbar(pathname, nav_mode):
    """
    Hides the Dash navbar/sidebar on the user guide page because the
    guide has its own sticky sidebar navigation. Otherwise, shows
    exactly one of the navbar/sidebar based on nav_mode.
    """
    if pathname == "/user-guide":
        return {"display": "none"}, {"display": "none"}, "ds-shell-body"

    is_vertical = nav_mode == "vertical"
    navbar_style = {"display": "none"} if is_vertical else {"display": "block"}
    sidebar_style = {"display": "block"} if is_vertical else {"display": "none"}
    body_class = "ds-shell-body ds-shell-vertical" if is_vertical else "ds-shell-body"
    return navbar_style, sidebar_style, body_class


if __name__ == "__main__":
    app.run(debug=False, host="0.0.0.0", port=8050)