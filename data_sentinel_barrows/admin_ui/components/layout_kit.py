# components/layout_kit.py — small display helpers shared by the busiest pages.
# They only arrange components that already exist; no ids, callbacks or data change.

import dash_bootstrap_components as dbc
from dash import html


def show_more(items, n=5, noun="more"):
    """First n items always visible; the rest sit behind a 'Show k more' toggle."""
    items = list(items)
    if len(items) <= n:
        return html.Div(items)
    rest = items[n:]
    return html.Div([
        *items[:n],
        html.Details(
            [html.Summary(f"Show {len(rest)} {noun}"), *rest],
            className="ds-more",
        ),
    ])


def tabbed(panels, active=None, tabs_id=None):
    """panels: list of (label, children). Every panel stays mounted, only one is shown."""
    tabs = [
        dbc.Tab(html.Div(children, className="pt-3"), label=label, tab_id=f"t{i}")
        for i, (label, children) in enumerate(panels)
    ]
    kw = {"id": tabs_id} if tabs_id else {}
    return dbc.Tabs(tabs, active_tab=active or "t0", className="ds-tabs", **kw)


def panel(title, children, hint=None, collapsed=False, className=""):
    """A titled card. The header toggles it (see assets/ds_sections.js)."""
    head = [html.H5(title, className="mb-0")]
    if hint:
        head.append(html.Div(hint, className="text-muted small mt-1"))
    return dbc.Card(
        [dbc.CardHeader(head), dbc.CardBody(children)],
        className=("mb-3 " + className + (" ds-start-collapsed" if collapsed else "")).strip(),
    )


_TONES = {"ok": "#047857", "warn": "#b45309", "bad": "#be123c", "info": "#542082", None: "#1f2937"}


def stat_strip(items, health=None):
    """A row of compact KPI tiles. items: list of (label, value, tone) where tone is
    ok / warn / bad / info / None. health: optional (passed, total) draws a thin bar."""
    tiles = []
    for label, value, *rest in items:
        tone = rest[0] if rest else None
        tiles.append(html.Div(
            [html.Div(str(value), className="ds-kpi-value", style={"color": _TONES.get(tone, _TONES[None])}),
             html.Div(label, className="ds-strip-label")],
            className=f"ds-strip-tile ds-tone-{tone or 'none'}",
        ))
    kids = [html.Div(tiles, className="ds-strip")]
    if health and health[1]:
        pct = max(0, min(100, round(100 * health[0] / health[1])))
        kids.append(html.Div(html.Div(style={"width": f"{pct}%"}), className="ds-health",
                             title=f"{pct}% passing"))
    return html.Div(kids, className="ds-strip-wrap mb-3")


def empty_state(title, hint=None):
    """Friendly replacement for a bare 'nothing here yet' line."""
    return html.Div([html.Div(className="ds-empty-mark"), html.Div(title, className="ds-empty-title"),
                     html.Div(hint, className="ds-empty-hint") if hint else None], className="ds-empty")


def toolbar(children):
    """Filters and actions on one tidy bar."""
    return html.Div(children, className="ds-toolbar")


def section(title, hint, children, num=None):
    """Numbered group card used inside wizards (same look as the onboarding wizard)."""
    badge = [html.Span(str(num), className="ob-section-num")] if num is not None else []
    head = [*badge, html.Div([html.Div(title, className="ob-section-title"),
                              html.Div(hint, className="ob-section-hint")], style={"flex": "1"})]
    return html.Div([html.Div(head, className="ob-section-head"),
                     html.Div(children, className="ob-section-body")], className="ob-section")


def page_head(title, sub=None, right=None):
    """Compact page heading: title and one-line purpose, optional controls on the right."""
    return html.Div([
        html.Div([html.Div(title, className="ds-ph-title"),
                  html.Div(sub, className="ds-ph-sub") if sub else None]),
        html.Div(right, className="ds-ph-right") if right is not None else None,
    ], className="ds-ph")


def gauge(value, color, label="Overall", size=132):
    """Circular score gauge drawn with CSS only. value is 0..100 or None."""
    pct = 0 if value is None else max(0, min(100, float(value)))
    return html.Div(
        html.Div([html.Div("—" if value is None else f"{value:g}", className="ds-gauge-num ds-count", style={"color": color}),
                  html.Div(label, className="ds-gauge-label")], className="ds-gauge-in"),
        className="ds-gauge",
        style={"width": f"{size}px", "height": f"{size}px",
               "background": f"conic-gradient({color} {pct * 3.6}deg, #efe9f8 0deg)"},
    )
