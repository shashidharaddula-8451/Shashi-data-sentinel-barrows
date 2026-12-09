"""App-side state for 'Agents per domain'.

Loads domains, the latest on/off switch per (domain, agent) and the tables
registered with each agent; filters result rows of switched-off domains;
saves switch changes and domain edits with the signed-in user.

Everything fails open: if the tables are missing or a query fails, every
agent counts as ON and result pages are shown unfiltered.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from typing import Dict, List, Optional, Tuple

import json

import requests

try:
    from common.agent_domains import (
        AGENT_KEYS, AGENT_LABELS, DOMAIN_AGENT_SETTINGS_TABLE, DOMAIN_REGISTRY_TABLE,
        active_domains, is_domain_agent_enabled, latest_settings, matches,
        normalize_domain_name, parse_patterns, resolve_domain, suggest_domains,
        validate_patterns,
    )
except ImportError:  # pragma: no cover - running from the repo root
    from admin_ui.common.agent_domains import (  # type: ignore
        AGENT_KEYS, AGENT_LABELS, DOMAIN_AGENT_SETTINGS_TABLE, DOMAIN_REGISTRY_TABLE,
        active_domains, is_domain_agent_enabled, latest_settings, matches,
        normalize_domain_name, parse_patterns, resolve_domain, suggest_domains,
        validate_patterns,
    )

from config.settings import TARGET_CATALOG, TARGET_SCHEMA
from db import connection as _conn

logger = logging.getLogger(__name__)

PREFIX = f"{TARGET_CATALOG}.{TARGET_SCHEMA}"
DOMAIN_TABLE = f"{PREFIX}.{DOMAIN_REGISTRY_TABLE}"
SETTINGS_TABLE = f"{PREFIX}.{DOMAIN_AGENT_SETTINGS_TABLE}"
MIGRATION_FILE = "migration/create_uc0_domain_agent_tables.sql"
CACHE_TTL_SECONDS = 30

# Result tables name their table in one of these columns. When a query result
# has several, the first one listed decides which agent the rows belong to.
FQN_COLUMN_AGENT: List[Tuple[str, str]] = [
    ("target_fully_qualified_name", "TRANSFORMATION_REVIEW"),
    ("gold_fully_qualified_name", "KPI_ASSURANCE"),
    ("source_fully_qualified_name", "RECONCILIATION"),
    ("fully_qualified_name", "VALIDATION"),
]
AGENT_FQN_COLUMN: Dict[str, str] = {agent: col for col, agent in FQN_COLUMN_AGENT}

# Pages that belong to one agent (used for the sidebar and the page notice).
AGENT_PAGES: Dict[str, List[str]] = {
    "VALIDATION": ["/table-registry", "/column-registry", "/validations", "/baselines",
                   "/baseline-explorer", "/validation-results"],
    "RECONCILIATION": ["/layer-registry", "/recon-config", "/reconciliation"],
    "TRANSFORMATION_REVIEW": ["/transformation-registry", "/sql-review"],
    "KPI_ASSURANCE": ["/kpi-registry", "/kpi-baselines", "/kpi-validation"],
}

_REGISTERED_TABLES_SQL = f"""
    SELECT 'VALIDATION' AS agent_key, fully_qualified_name AS fqn
    FROM {PREFIX}.uc1_table_registry_b WHERE is_active = true
    UNION
    SELECT 'RECONCILIATION', source_fully_qualified_name
    FROM {PREFIX}.uc2_layer_registry_b WHERE is_active = true
    UNION
    SELECT 'RECONCILIATION', layer_fully_qualified_name
    FROM {PREFIX}.uc2_layer_registry_b WHERE is_active = true
    UNION
    SELECT 'TRANSFORMATION_REVIEW', target_fully_qualified_name
    FROM {PREFIX}.uc3_transformation_registry_b WHERE is_active = true
    UNION
    SELECT 'KPI_ASSURANCE', gold_fully_qualified_name
    FROM {PREFIX}.uc4_kpi_registry_b WHERE is_active = true
"""

_lock = threading.Lock()
_cache: Dict[str, object] = {"at": 0.0, "state": None}


_scope_guard = threading.local()


class _unscoped:
    """Run the queries inside without the Viewing-domain scope.

    The switches themselves (domains, settings, registered tables) must always
    be read in full, otherwise the scope would be computed from scoped data.
    """

    def __enter__(self):
        _scope_guard.depth = getattr(_scope_guard, "depth", 0) + 1

    def __exit__(self, *exc):
        _scope_guard.depth -= 1
        return False


def scoping_suspended() -> bool:
    return getattr(_scope_guard, "depth", 0) > 0


def _query(sql: str, params: Optional[dict] = None):
    # Looked up at call time so tests can monkeypatch db.connection.
    with _unscoped():
        return _conn.execute_query(sql, params) if params else _conn.execute_query(sql)


def _write(sql: str, params: Optional[dict] = None) -> bool:
    return _conn.execute_write(sql, params) if params else _conn.execute_write(sql)


def _records(df) -> List[dict]:
    if df is None or getattr(df, "empty", True):
        return []
    clean = df.astype(object).where(df.notna(), None)
    return clean.to_dict("records")


def _is_missing_table(err: Exception) -> bool:
    text = str(err).upper()
    return "TABLE_OR_VIEW_NOT_FOUND" in text or "DOES NOT EXIST" in text or "CANNOT BE FOUND" in text


def setup_statements(prefix: str = PREFIX) -> List[str]:
    """The two CREATE TABLE statements, kept separate (comments contain ';')."""
    text = setup_sql(prefix)
    return [s.strip().rstrip(";").strip() for s in text.split(";\n\n") if s.strip()]


def setup_sql(prefix: str = PREFIX) -> str:
    """DDL for the two tables (same as migration/create_uc0_domain_agent_tables.sql)."""
    return f"""CREATE TABLE IF NOT EXISTS {prefix}.{DOMAIN_REGISTRY_TABLE} (
    domain_name        STRING    NOT NULL COMMENT 'lower_snake_case domain key, e.g. barrows',
    description        STRING             COMMENT 'What the domain covers',
    table_patterns     STRING    NOT NULL COMMENT 'JSON array of catalog.schema.table patterns; * and ? are wildcards',
    is_active          BOOLEAN   NOT NULL COMMENT 'false = domain retired; its tables then match no domain and all agents run',
    created_by         STRING             COMMENT 'Signed-in user who created the domain',
    created_timestamp  TIMESTAMP          COMMENT 'When the domain was created',
    updated_by         STRING             COMMENT 'Signed-in user who last edited the domain',
    updated_timestamp  TIMESTAMP          COMMENT 'When the domain was last edited'
)
COMMENT 'Domains (groups of tables) used to switch agents on or off per domain.';

CREATE TABLE IF NOT EXISTS {prefix}.{DOMAIN_AGENT_SETTINGS_TABLE} (
    setting_id         STRING    NOT NULL COMMENT 'UUID of this change',
    domain_name        STRING    NOT NULL COMMENT 'uc0_domain_registry_b.domain_name',
    agent_key          STRING    NOT NULL COMMENT 'VALIDATION | RECONCILIATION | TRANSFORMATION_REVIEW | KPI_ASSURANCE',
    is_enabled         BOOLEAN   NOT NULL COMMENT 'true = agent runs for this domain',
    changed_by         STRING             COMMENT 'Signed-in user who made the change',
    changed_timestamp  TIMESTAMP NOT NULL COMMENT 'When the change was made; latest per domain and agent wins',
    change_reason      STRING             COMMENT 'Optional reason entered by the admin'
)
COMMENT 'Append-only log of agent on/off switches per domain.';
"""


# ── Loading ───────────────────────────────────────────────────────────────────────

def _empty_state() -> dict:
    return {
        "ready": False,          # both tables readable
        "setup_needed": False,   # tables do not exist yet
        "error": None,
        "domains": [],           # active + retired rows
        "settings": {},          # {(domain, agent): latest row}
        "log": [],               # newest first
        "tables": {a: [] for a in AGENT_KEYS},
        "loaded_at": time.time(),
    }


def load_state(force: bool = False) -> dict:
    """Cached for CACHE_TTL_SECONDS; writes through this module clear it."""
    with _lock:
        cached = _cache.get("state")
        if not force and cached is not None and time.time() - float(_cache["at"]) < CACHE_TTL_SECONDS:
            return cached  # type: ignore[return-value]

    state = _empty_state()
    try:
        for row in _records(_query(_REGISTERED_TABLES_SQL)):
            agent, fqn = row.get("agent_key"), row.get("fqn")
            if agent in state["tables"] and fqn:
                state["tables"][agent].append(str(fqn).strip().lower())
        for agent in state["tables"]:
            state["tables"][agent] = sorted(set(state["tables"][agent]))
    except Exception as e:
        logger.warning("Agents per domain: could not list registered tables: %s", e)

    try:
        state["domains"] = _records(_query(
            f"SELECT domain_name, description, table_patterns, is_active, created_by, "
            f"CAST(created_timestamp AS STRING) AS created_timestamp, updated_by, "
            f"CAST(updated_timestamp AS STRING) AS updated_timestamp FROM {DOMAIN_TABLE} ORDER BY domain_name"
        ))
        log_rows = _records(_query(
            f"SELECT setting_id, domain_name, agent_key, is_enabled, changed_by, "
            f"CAST(changed_timestamp AS STRING) AS changed_timestamp, change_reason "
            f"FROM {SETTINGS_TABLE} ORDER BY changed_timestamp DESC LIMIT 5000"
        ))
        state["settings"] = latest_settings(list(reversed(log_rows)))  # oldest first; latest wins
        state["log"] = log_rows[:50]
        state["ready"] = True
    except Exception as e:
        if _is_missing_table(e):
            state["setup_needed"] = True
        else:
            state["error"] = str(e)[:300]
            logger.warning("Agents per domain: could not read switches, all agents treated as on: %s", e)

    with _lock:
        _cache["state"] = state
        _cache["at"] = time.time()
    return state


def clear_cache() -> None:
    with _lock:
        _cache["state"] = None
        _cache["at"] = 0.0


# ── Reading the switches ───────────────────────────────────────────────────────────

def domains_active(state: Optional[dict] = None) -> List[dict]:
    return active_domains((state or load_state())["domains"])


def is_enabled(agent_key: str, fqn: str, state: Optional[dict] = None) -> bool:
    state = state or load_state()
    if not state["ready"]:
        return True
    return is_domain_agent_enabled(resolve_domain(fqn, state["domains"]), agent_key, state["settings"])


def switched_off(state: Optional[dict] = None) -> List[Tuple[str, str]]:
    """[(domain, agent)] currently switched off, for active domains only."""
    state = state or load_state()
    if not state["ready"]:
        return []
    names = {d["domain_name"] for d in domains_active(state)}
    return sorted(
        (d, a) for (d, a) in state["settings"]
        if d in names and not is_domain_agent_enabled(d, a, state["settings"])
    )


def tables_in_domain(domain: str, agent_key: str, state: Optional[dict] = None) -> List[str]:
    state = state or load_state()
    return [t for t in state["tables"].get(agent_key, []) if resolve_domain(t, state["domains"]) == domain]


def unassigned_tables(state: Optional[dict] = None) -> List[str]:
    state = state or load_state()
    every = sorted({t for ts in state["tables"].values() for t in ts})
    return [t for t in every if resolve_domain(t, state["domains"]) is None]


def agent_fully_off(agent_key: str, state: Optional[dict] = None) -> bool:
    """True only when the agent has registered tables and every one is switched off."""
    state = state or load_state()
    tables = state["tables"].get(agent_key, [])
    if not state["ready"] or not tables:
        return False
    return not any(is_enabled(agent_key, t, state) for t in tables)


def hidden_note(agent_key: str, state: Optional[dict] = None) -> Optional[str]:
    """One-line notice for pages of an agent that is off for some domain."""
    state = state or load_state()
    off = [d for d, a in switched_off(state) if a == agent_key]
    if not off:
        return None
    names = ", ".join(off)
    label = AGENT_LABELS.get(agent_key, agent_key)
    plural = "domains" if len(off) > 1 else "domain"
    return (
        f"{label} is switched off for {plural} {names}. Those tables are skipped on the "
        f"agent's next run and hidden from results here."
    )


# ── Filtering results ───────────────────────────────────────────────────────────────

def filter_visible(df, agent_key: Optional[str] = None, state: Optional[dict] = None):
    """Drop rows whose table belongs to a domain where its agent is switched off.

    The agent is taken from ``agent_key`` or worked out from the table-name
    column the result has (see FQN_COLUMN_AGENT). Results without such a
    column (counts, totals) are returned unchanged.
    """
    if df is None or getattr(df, "empty", True):
        return df
    try:
        return _filter_visible(df, agent_key, state)
    except Exception as e:  # never break a page because of the filter
        logger.warning("Agents per domain filter skipped: %s", e)
        return df


def _filter_visible(df, agent_key: Optional[str], state: Optional[dict]):
    state = state or load_state()
    if not state["ready"] or not switched_off(state):
        return df

    column = None
    if agent_key:
        # A named agent only ever filters on its own column, so one agent's
        # switch can never hide another agent's rows.
        column = AGENT_FQN_COLUMN.get(agent_key)
        if column not in df.columns:
            return df
    else:
        for col, agent in FQN_COLUMN_AGENT:
            if col in df.columns:
                column, agent_key = col, agent
                break
    if column is None or agent_key is None:
        return df

    decided: Dict[str, bool] = {}

    def keep(value) -> bool:
        key = str(value or "")
        if key not in decided:
            decided[key] = (not key) or is_enabled(agent_key, key, state)
        return decided[key]

    mask = df[column].map(keep)
    if bool(mask.all()):
        return df
    return df[mask].reset_index(drop=True)


def query_for(agent_key: str):
    """execute_query for one agent's page: hides only that agent's switched-off rows.

    Rows are filtered on the agent's own table-name column only, so a page that
    also reads another agent's tables is never affected by that agent's switch.
    """
    if agent_key not in AGENT_FQN_COLUMN:
        raise ValueError(f"Unknown agent {agent_key}")

    def execute_query(query: str, params: Optional[dict] = None, conn=None):
        df = _conn.execute_query(query, params, conn=conn) if conn is not None else (
            _conn.execute_query(query, params) if params else _conn.execute_query(query))
        return filter_visible(df, agent_key)

    execute_query.__doc__ = f"db.connection.execute_query filtered by the {agent_key} switches."
    return execute_query


def query_visible(query: str, params: Optional[dict] = None, conn=None):
    """Drop-in for db.connection.execute_query on result pages."""
    if conn is not None:
        df = _conn.execute_query(query, params, conn=conn)
    elif params:
        df = _conn.execute_query(query, params)
    else:
        df = _conn.execute_query(query)
    try:
        return filter_visible(df)
    except Exception as e:  # never break a page because of the filter
        logger.warning("Agents per domain filter skipped: %s", e)
        return df


# ── Viewing scope: the whole app for one domain ────────────────────────────────────────────────
#
# The domain picked in the Viewing box is kept in a cookie, so every request the
# browser sends carries it. db.connection.execute_query asks scope_sql() to
# rewrite each read of a Data Sentinel table into "only the rows of tables in
# the selected domain, and only for agents switched on for it". Because the
# query itself is rewritten, counts and totals are scoped too, not just lists.
# With "All domains" only the switched-off (domain, agent) rows are removed.

SCOPE_COOKIE = "ds_viewing_domain"

# Every table that stores rows per monitored table: name -> (column naming the table, agent).
SCOPED_TABLES: Dict[str, Tuple[str, str]] = {
    "uc1_baseline_metrics_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_column_registry_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_column_validation_registry_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_config_change_log_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_date_column_profile_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_table_registry_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_table_validation_registry_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_validation_results_b": ("fully_qualified_name", "VALIDATION"),
    "uc1_validation_run_b": ("fully_qualified_name", "VALIDATION"),
    "uc2_layer_check_config_b": ("source_fully_qualified_name", "RECONCILIATION"),
    "uc2_layer_registry_b": ("source_fully_qualified_name", "RECONCILIATION"),
    "uc2_reconciliation_metric_config_b": ("source_fully_qualified_name", "RECONCILIATION"),
    "uc2_reconciliation_results_b": ("source_fully_qualified_name", "RECONCILIATION"),
    "uc2_reconciliation_run_b": ("source_fully_qualified_name", "RECONCILIATION"),
    "uc3_review_results_b": ("target_fully_qualified_name", "TRANSFORMATION_REVIEW"),
    "uc3_transformation_registry_b": ("target_fully_qualified_name", "TRANSFORMATION_REVIEW"),
    "uc4_kpi_baseline_metrics_b": ("gold_fully_qualified_name", "KPI_ASSURANCE"),
    "uc4_kpi_registry_b": ("gold_fully_qualified_name", "KPI_ASSURANCE"),
    "uc4_kpi_validation_results_b": ("gold_fully_qualified_name", "KPI_ASSURANCE"),
    "uc4_kpi_validation_run_b": ("gold_fully_qualified_name", "KPI_ASSURANCE"),
}

# Wizard pages that only serve one agent (hidden together with it).
AGENT_WIZARD_PAGES: Dict[str, List[str]] = {
    "VALIDATION": ["/onboarding", "/threshold-wizard"],
    "RECONCILIATION": ["/layer-onboarding"],
    "TRANSFORMATION_REVIEW": ["/transformation-onboarding"],
    "KPI_ASSURANCE": [],
}

_SAFE_FQN = re.compile(r"^[a-z0-9_\-]+\.[a-z0-9_\-]+\.[a-z0-9_\-]+$")
_SQL_WORDS = {
    "WHERE", "ON", "JOIN", "LEFT", "RIGHT", "INNER", "FULL", "CROSS", "OUTER", "NATURAL", "ANTI",
    "SEMI", "GROUP", "ORDER", "LIMIT", "UNION", "EXCEPT", "INTERSECT", "MINUS", "HAVING", "USING",
    "WINDOW", "QUALIFY", "LATERAL", "PIVOT", "UNPIVOT", "TABLESAMPLE", "VERSION", "TIMESTAMP",
    "SORT", "CLUSTER", "DISTRIBUTE", "OFFSET", "FETCH", "WHEN", "SET", "VALUES", "AS",
}


def _table_regex() -> "re.Pattern":
    cat, sch = (re.escape(p) for p in PREFIX.split(".", 1))
    names = "|".join(sorted((re.escape(t) for t in SCOPED_TABLES), key=len, reverse=True))
    return re.compile(
        rf"(?P<kw>\b(?:FROM|JOIN)\s+)"
        rf"(?P<tbl>`?{cat}`?\.`?{sch}`?\.`?(?P<name>{names})`?)(?![\w`.])"
        rf"(?P<alias>\s+(?:AS\s+)?(?P<an>[A-Za-z_]\w*))?",
        re.IGNORECASE,
    )


_TABLE_RE = None


def agent_for_path(path: Optional[str]) -> Optional[str]:
    path = (path or "").rstrip("/") or "/"
    for agent in AGENT_KEYS:
        if path in AGENT_PAGES.get(agent, []) or path in AGENT_WIZARD_PAGES.get(agent, []):
            return agent
    return None


def current_scope(state: Optional[dict] = None) -> str:
    """The domain picked in the Viewing box for this request (SCOPE_ALL if none)."""
    try:
        from flask import has_request_context, request
        if not has_request_context():
            return SCOPE_ALL
        raw = (request.cookies.get(SCOPE_COOKIE) or "").strip().lower()
    except Exception:
        return SCOPE_ALL
    if not raw or raw == SCOPE_ALL.lower():
        return SCOPE_ALL
    names = {d["domain_name"] for d in domains_active(state or load_state())}
    return raw if raw in names else SCOPE_ALL


def domain_tables(domain: str, state: Optional[dict] = None) -> List[str]:
    """Every registered table (any agent) that belongs to ``domain``."""
    state = state or load_state()
    every = sorted({t for ts in state["tables"].values() for t in ts})
    return [t for t in every if resolve_domain(t, state["domains"]) == domain]


def _literals(tables: List[str]) -> str:
    return ", ".join(f"'{t}'" for t in tables if _SAFE_FQN.match(t))


def scope_conditions(scope: Optional[str] = None, state: Optional[dict] = None) -> Dict[str, Optional[str]]:
    """{agent: SQL condition on '{col}'} for the scope; None = nothing to hide."""
    state = state or load_state()
    if not state["ready"]:
        return {a: None for a in AGENT_KEYS}  # fail open
    scope = scope or current_scope(state)
    every = sorted({t for ts in state["tables"].values() for t in ts})
    out: Dict[str, Optional[str]] = {}
    if scope == SCOPE_ALL:
        for agent in AGENT_KEYS:
            off = [t for t in every if not is_enabled(agent, t, state)]
            lits = _literals(off)
            out[agent] = f"lower({{col}}) NOT IN ({lits})" if lits else None
        return out
    lits = _literals(domain_tables(scope, state))
    for agent in AGENT_KEYS:
        on = is_domain_agent_enabled(scope, agent, state["settings"])
        out[agent] = f"lower({{col}}) IN ({lits})" if (on and lits) else "1 = 0"
    return out


def _is_single_table_lookup(params: Optional[dict]) -> bool:
    """A query asking about one named table (duplicate checks, detail views)."""
    for value in (params or {}).values():
        if isinstance(value, str) and _SAFE_FQN.match(value.strip().strip("`").lower()):
            return True
    return False


def scope_sql(query: str, params: Optional[dict] = None, state: Optional[dict] = None,
              scope: Optional[str] = None) -> str:
    """Rewrite reads of Data Sentinel tables for the Viewing scope. Never raises."""
    global _TABLE_RE
    try:
        if not query or scoping_suspended() or "uc" not in query.lower():
            return query
        if _is_single_table_lookup(params):
            return query
        with _unscoped():
            state = state or load_state()
            conditions = scope_conditions(scope, state)
        if not any(conditions.values()):
            return query
        if _TABLE_RE is None:
            _TABLE_RE = _table_regex()

        def repl(m):
            name = m.group("name").lower()
            col, agent = SCOPED_TABLES[name]
            cond = conditions.get(agent)
            if not cond:
                return m.group(0)
            alias, tail = name, ""
            if m.group("an"):
                if m.group("an").upper() in _SQL_WORDS:
                    tail = m.group("alias")  # a keyword, not an alias: keep it
                else:
                    alias = m.group("an")
            return f"{m.group('kw')}(SELECT * FROM {m.group('tbl')} WHERE {cond.format(col=col)}) AS {alias}{tail}"

        return _TABLE_RE.sub(repl, query)
    except Exception as e:  # never break a page because of the scope
        logger.warning("Viewing scope not applied: %s", e)
        return query


def filter_scope(df, state: Optional[dict] = None, scope: Optional[str] = None):
    """Row-level fallback of scope_sql for a result that was read unscoped."""
    if df is None or getattr(df, "empty", True):
        return df
    try:
        with _unscoped():
            state = state or load_state()
        scope = scope or current_scope(state)
        if not state["ready"]:
            return df
        for col, agent in FQN_COLUMN_AGENT:
            if col in df.columns:
                break
        else:
            return df
        if scope == SCOPE_ALL:
            return filter_visible(df, agent, state)
        if not is_domain_agent_enabled(scope, agent, state["settings"]):
            return df.iloc[0:0]
        allowed = set(domain_tables(scope, state))
        mask = df[col].map(lambda v: str(v or "").strip().lower() in allowed)
        return df[mask].reset_index(drop=True)
    except Exception as e:
        logger.warning("Viewing scope row filter skipped: %s", e)
        return df


# ── Picking the tables of a domain (checklist) ──────────────────────────────────────────────────

def table_choices(editing: Optional[str] = None, state: Optional[dict] = None) -> List[dict]:
    """Every registered table with its agents and current domain, for the checklist."""
    state = state or load_state()
    agents: Dict[str, List[str]] = {}
    for agent, tables in state["tables"].items():
        for t in tables:
            agents.setdefault(t, []).append(agent)
    return [
        {"fqn": t, "agents": sorted(a, key=AGENT_KEYS.index), "domain": resolve_domain(t, state["domains"])}
        for t, a in sorted(agents.items())
    ]


def split_domain_patterns(domain: str, state: Optional[dict] = None) -> Tuple[List[str], List[str]]:
    """(tables ticked for ``domain``, extra patterns kept in the 'add automatically' box)."""
    state = state or load_state()
    row = next((d for d in domains_active(state) if d["domain_name"] == domain), None)
    if not row:
        return [], []
    registered = {c["fqn"] for c in table_choices(domain, state)}
    ticked = [c["fqn"] for c in table_choices(domain, state) if c["domain"] == domain]
    extra = [p for p in row["table_patterns"]
             if not p.startswith("!") and (any(ch in p for ch in "*?") or p not in registered)]
    return ticked, extra


def compose_patterns(ticked, auto_raw, state: Optional[dict] = None) -> List[str]:
    """Ticked tables by name + optional wildcard patterns + exclusions for unticked matches."""
    state = state or load_state()
    ticked = sorted({str(t).strip().lower() for t in (ticked or []) if str(t).strip()})
    auto = [p for p in parse_patterns(auto_raw) if not p.startswith("!")]
    every = {c["fqn"] for c in table_choices(None, state)}
    excluded = sorted(t for t in every if t not in ticked and any(matches(t, p) for p in auto))
    return ticked + [p for p in auto if p not in ticked] + [f"!{t}" for t in excluded]


def save_domain_tables(name_raw, description: str, ticked, auto_raw, user: Optional[str] = None,
                       editing: Optional[str] = None) -> Tuple[bool, str]:
    """Save a domain from the checklist. Ticked tables that belong to another
    domain are moved here (excluded from the other one)."""
    if not ticked and not [p for p in parse_patterns(auto_raw) if not p.startswith("!")]:
        return False, "Tick at least one table (or add a name pattern) for this domain."
    state = load_state(force=True)
    patterns = compose_patterns(ticked, auto_raw, state)
    ok, msg = save_domain(name_raw, description, patterns, user=user, editing=editing)
    if not ok:
        return ok, msg
    name, _ = normalize_domain_name(editing or name_raw)
    state = load_state(force=True)
    moved = []
    for other in domains_active(state):
        if other["domain_name"] == name:
            continue
        steal = [t for t in patterns if not t.startswith("!") and not any(c in t for c in "*?")
                 and resolve_domain(t, state["domains"]) == other["domain_name"]]
        if not steal:
            continue
        kept = [p for p in other["table_patterns"] if p not in steal]
        kept += [f"!{t}" for t in steal if f"!{t}" not in kept]
        if not [p for p in kept if not p.startswith("!")]:
            continue  # would leave the other domain empty; keep it as is
        ok2, msg2 = save_domain(other["domain_name"], other.get("description") or "", kept,
                                user=user, editing=other["domain_name"])
        if ok2:
            moved.append(f"{len(steal)} from {other['domain_name']}")
        else:
            return False, f"{msg} But moving tables out of {other['domain_name']} failed: {msg2}"
    clear_cache()
    n = len([p for p in patterns if not p.startswith("!") and not any(c in p for c in "*?")])
    note = f" Moved {', '.join(moved)}." if moved else ""
    return True, f"{msg} {n} table{'s' if n != 1 else ''} ticked.{note}"


# ── Who may change the switches ─────────────────────────────────────────────────────

def admin_emails() -> List[str]:
    raw = os.environ.get("DATA_SENTINEL_ADMINS")
    if raw is None:
        try:
            from config.settings import DATA_SENTINEL_ADMINS as raw  # code default
        except Exception:
            raw = ""
    return [e.strip().lower() for e in raw.replace(";", ",").split(",") if e.strip()]


def current_user() -> Optional[str]:
    try:
        from utils.transformation_registration import current_request_user
        return current_request_user()
    except Exception:
        return None


def can_edit(user: Optional[str]) -> bool:
    admins = admin_emails()
    if not admins:
        return True  # access control not configured; the page says so
    return bool(user) and user.strip().lower() in admins


def _check_editor(user: Optional[str]) -> Optional[str]:
    if not can_edit(user):
        return "Only app admins can change this. Ask an admin listed in DATA_SENTINEL_ADMINS."
    return None


# ── Writes ────────────────────────────────────────────────────────────────────────

def _ready_state() -> Tuple[Optional[dict], Optional[str]]:
    """Fresh state for a write. Creates the two settings tables on first use.

    The app writes with its own identity (the token in app.yaml), which owns
    the schema, so admins do not need CREATE TABLE themselves.
    """
    state = load_state(force=True)
    if state["ready"]:
        return state, None
    if state["setup_needed"]:
        ok, msg = create_tables()
        if not ok:
            return None, msg
        state = load_state(force=True)
        if state["ready"]:
            return state, None
        return None, (
            "The settings tables were created but could not be read back: "
            f"{state.get('error') or 'unknown error'}"
        )
    return None, (
        f"Could not read the settings tables ({state.get('error') or 'unknown error'}). "
        "Nothing was saved; every agent keeps running for every table."
    )


def create_tables() -> Tuple[bool, str]:
    try:
        for statement in setup_statements():
            _write(statement)
    except Exception as e:
        return False, (
            f"Could not create the tables ({str(e)[:200]}). Ask someone with CREATE TABLE "
            f"on {PREFIX} to run {MIGRATION_FILE}."
        )
    clear_cache()
    return True, "Tables created. You can now add domains."


def save_switch(domain: str, agent_key: str, enabled: bool, reason: str = "",
                user: Optional[str] = None) -> Tuple[bool, str]:
    user = user if user is not None else current_user()
    err = _check_editor(user)
    if err:
        return False, err
    state, err = _ready_state()
    if err:
        return False, err
    if agent_key not in AGENT_KEYS:
        return False, f"Unknown agent {agent_key}."
    if domain not in {d["domain_name"] for d in domains_active(state)}:
        return False, f"Domain '{domain}' does not exist or is retired."
    if is_domain_agent_enabled(domain, agent_key, state["settings"]) == bool(enabled):
        return True, "No change: the switch was already in that position."
    try:
        _write(
            f"INSERT INTO {SETTINGS_TABLE} (setting_id, domain_name, agent_key, is_enabled, "
            f"changed_by, changed_timestamp, change_reason) VALUES (:setting_id, :domain_name, "
            f":agent_key, :is_enabled, :changed_by, current_timestamp(), :change_reason)",
            {
                "setting_id": str(uuid.uuid4()),
                "domain_name": domain,
                "agent_key": agent_key,
                "is_enabled": bool(enabled),
                "changed_by": user or "unknown",
                "change_reason": (reason or "").strip()[:500] or None,
            },
        )
    except Exception as e:
        return False, f"Could not save the change: {str(e)[:200]}"
    clear_cache()
    label = AGENT_LABELS.get(agent_key, agent_key)
    return True, f"{label} switched {'on' if enabled else 'off'} for {domain}."


def preview_patterns(patterns_raw, editing: Optional[str] = None, state: Optional[dict] = None) -> dict:
    """Which registered tables a set of patterns would cover, per agent.

    ``moved`` lists tables that today belong to another domain and would move
    to this one (or the reverse is impossible because the other pattern is
    more specific - those are in ``kept_elsewhere``).
    """
    state = state or load_state()
    patterns = parse_patterns(patterns_raw)
    others = [d for d in domains_active(state) if d["domain_name"] != editing]
    trial_name = editing or "__new__"
    trial = others + [{"domain_name": trial_name, "table_patterns": patterns, "is_active": True}]
    per_agent: Dict[str, List[str]] = {}
    moved, kept_elsewhere = [], []
    for agent, tables in state["tables"].items():
        for t in tables:
            if not any(matches(t, p) for p in patterns):
                continue
            now = resolve_domain(t, others)
            after = resolve_domain(t, trial)
            if after == trial_name:
                per_agent.setdefault(agent, []).append(t)
                if now:
                    moved.append(f"{t} (from {now})")
            elif after:
                kept_elsewhere.append(f"{t} (stays in {after})")
    return {
        "patterns": patterns,
        "per_agent": per_agent,
        "total": len({t for ts in per_agent.values() for t in ts}),
        "moved": sorted(set(moved)),
        "kept_elsewhere": sorted(set(kept_elsewhere)),
    }


def save_domain(name_raw, description: str, patterns_raw, user: Optional[str] = None,
                editing: Optional[str] = None) -> Tuple[bool, str]:
    """Create a domain, edit one (``editing`` = its name), or bring back a retired one."""
    user = user if user is not None else current_user()
    err = _check_editor(user)
    if err:
        return False, err
    name, err = normalize_domain_name(editing or name_raw)
    if err:
        return False, err
    patterns = parse_patterns(patterns_raw)
    err = validate_patterns(patterns)
    if err:
        return False, err
    state, err = _ready_state()
    if err:
        return False, err
    existing = {str(d.get("domain_name") or "").lower(): d for d in state["domains"]}
    row = existing.get(name)
    active = row is not None and str(row.get("is_active")).lower() not in ("false", "0")
    if not editing and active:
        return False, f"A domain called '{name}' already exists. Pick it under Edit to change it."
    if editing and row is None:
        return False, f"Domain '{name}' no longer exists."
    params = {
        "domain_name": name,
        "description": (description or "").strip()[:500] or None,
        "table_patterns": json.dumps(patterns),
        "user": user or "unknown",
    }
    try:
        if row is None:
            _write(
                f"INSERT INTO {DOMAIN_TABLE} (domain_name, description, table_patterns, is_active, "
                f"created_by, created_timestamp, updated_by, updated_timestamp) VALUES (:domain_name, "
                f":description, :table_patterns, true, :user, current_timestamp(), :user, current_timestamp())",
                params,
            )
            verb = "created"
        else:
            _write(
                f"UPDATE {DOMAIN_TABLE} SET description = :description, table_patterns = :table_patterns, "
                f"is_active = true, updated_by = :user, updated_timestamp = current_timestamp() "
                f"WHERE domain_name = :domain_name",
                params,
            )
            verb = "updated" if active else "restored"
    except Exception as e:
        return False, f"Could not save the domain: {str(e)[:200]}"
    clear_cache()
    return True, f"Domain '{name}' {verb}. Every agent is on for it unless you switch one off." if verb == "created" else f"Domain '{name}' {verb}."


def retire_domain(name: str, user: Optional[str] = None) -> Tuple[bool, str]:
    """Soft-retire: its tables match no domain, so every agent runs for them again."""
    user = user if user is not None else current_user()
    err = _check_editor(user)
    if err:
        return False, err
    try:
        _write(
            f"UPDATE {DOMAIN_TABLE} SET is_active = false, updated_by = :user, "
            f"updated_timestamp = current_timestamp() WHERE domain_name = :domain_name",
            {"domain_name": name, "user": user or "unknown"},
        )
    except Exception as e:
        return False, f"Could not retire the domain: {str(e)[:200]}"
    clear_cache()
    return True, f"Domain '{name}' retired. Its tables now run with every agent; switch history is kept."


def suggestions(state: Optional[dict] = None) -> List[dict]:
    state = state or load_state()
    every = sorted({t for ts in state["tables"].values() for t in ts})
    return suggest_domains(every, state["domains"])


# ── What the menu shows ───────────────────────────────────────────────────────────────

SCOPE_ALL = "ALL"


def agent_visible(agent_key: str, scope: Optional[str] = None, state: Optional[dict] = None) -> bool:
    """Should this agent's pages appear in the menu?

    ``scope`` is a domain name, or None / "ALL" for every domain. For "all" an
    agent is shown while it is on for at least one domain, or while it has
    registered tables that belong to no domain (those always run). Fails open.
    """
    state = state or load_state()
    if not state["ready"]:
        return True
    if scope and scope != SCOPE_ALL:
        return is_domain_agent_enabled(scope, agent_key, state["settings"])
    domains = domains_active(state)
    if not domains:
        return True
    if any(is_domain_agent_enabled(d["domain_name"], agent_key, state["settings"]) for d in domains):
        return True
    return any(resolve_domain(t, state["domains"]) is None for t in state["tables"].get(agent_key, []))


def visible_agents(scope: Optional[str] = None, state: Optional[dict] = None) -> List[str]:
    state = state or load_state()
    return [a for a in AGENT_KEYS if agent_visible(a, scope, state)]


# ── Scheduled jobs follow the switches ────────────────────────────────────────────────
#
# Every agent runs as ONE job that loops over all registered tables, so a single
# domain being switched off is handled inside the run (the agent skips that
# domain's tables). A job schedule can only be paused as a whole, so it is paused
# when the agent is off for EVERY domain and resumed when it is switched back on.
# A job is only resumed if this app paused it (tag below), so a schedule someone
# paused on purpose stays paused.

AGENT_JOBS: Dict[str, List[str]] = {
    "VALIDATION": ["agent1-validation", "agent1-baseline-computation"],
    "RECONCILIATION": ["agent2_cross_layer_reconciliation"],
    # Daily 04:00 America/New_York job (two tasks: sql_review -> alert_dispatcher).
    # The old name agent3_silver_sql_review (agent3/infrastructure/01_create_workflow)
    # was never created.
    "TRANSFORMATION_REVIEW": ["agent3-sql-review"],
    "KPI_ASSURANCE": ["agent4_gold_kpi_validation"],
}
PAUSED_BY_TAG = "datasentinel_paused_by_agent_switch"


def _jobs_conn() -> Tuple[str, Dict[str, str]]:
    host = (os.environ.get("DATABRICKS_HOST") or "").strip().rstrip("/")
    if host and not host.startswith("http"):
        host = "https://" + host
    token = (os.environ.get("DATABRICKS_TOKEN") or "").strip()
    return host, {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _find_job(name: str, host: str, headers: Dict[str, str]) -> Optional[dict]:
    resp = requests.get(f"{host}/api/2.1/jobs/list", headers=headers,
                        params={"name": name, "limit": 25}, timeout=30)
    resp.raise_for_status()
    for job in (resp.json() or {}).get("jobs") or []:
        if str((job.get("settings") or {}).get("name") or "").strip() == name:
            return job
    return None


def job_status(state: Optional[dict] = None) -> List[dict]:
    """Read-only: [{agent, job, found, paused, by_switch}] for the page."""
    host, headers = _jobs_conn()
    out: List[dict] = []
    for agent, names in AGENT_JOBS.items():
        for name in names:
            row = {"agent": agent, "job": name, "found": False, "paused": None, "by_switch": False}
            if host and headers["Authorization"] != "Bearer ":
                try:
                    job = _find_job(name, host, headers)
                    if job:
                        settings = job.get("settings") or {}
                        sched = settings.get("schedule") or {}
                        row.update(found=True, paused=str(sched.get("pause_status") or "").upper() == "PAUSED"
                                   if sched else None,
                                   by_switch=PAUSED_BY_TAG in (settings.get("tags") or {}))
                except Exception as e:  # pragma: no cover - network
                    logger.warning("Job status lookup failed for %s: %s", name, e)
            out.append(row)
    return out


def sync_job_schedules(state: Optional[dict] = None) -> List[str]:
    """Pause or resume agent schedules to match the switches. Never raises.

    Returns short human-readable lines about what changed (empty = nothing to do).
    """
    state = state or load_state(force=True)
    if not state["ready"]:
        return []
    host, headers = _jobs_conn()
    if not host or headers["Authorization"] == "Bearer ":
        return []
    notes: List[str] = []
    for agent, names in AGENT_JOBS.items():
        want_running = agent_visible(agent, None, state)
        label = AGENT_LABELS.get(agent, agent)
        for name in names:
            try:
                job = _find_job(name, host, headers)
                if not job:
                    continue
                settings = job.get("settings") or {}
                schedule = dict(settings.get("schedule") or {})
                if not schedule.get("quartz_cron_expression"):
                    continue  # no schedule to pause
                tags = dict(settings.get("tags") or {})
                paused = str(schedule.get("pause_status") or "").upper() == "PAUSED"
                if not want_running and not paused:
                    schedule["pause_status"] = "PAUSED"
                    tags[PAUSED_BY_TAG] = "true"
                    new_settings = {"schedule": schedule, "tags": tags}
                    verb = "paused"
                elif want_running and paused and PAUSED_BY_TAG in tags:
                    schedule["pause_status"] = "UNPAUSED"
                    tags.pop(PAUSED_BY_TAG, None)
                    new_settings = {"schedule": schedule}
                    verb = "resumed"
                else:
                    continue
                body = {"job_id": job["job_id"], "new_settings": new_settings}
                if verb == "resumed" and not tags:
                    body["fields_to_remove"] = ["tags"]
                elif verb == "resumed":
                    body["new_settings"]["tags"] = tags
                r = requests.post(f"{host}/api/2.1/jobs/update", headers=headers, json=body, timeout=30)
                r.raise_for_status()
                notes.append(f"{label}: schedule of '{name}' {verb}.")
            except Exception as e:
                logger.warning("Could not sync schedule for %s: %s", name, e)
                notes.append(f"{label}: could not update the schedule of '{name}' ({str(e)[:80]}).")
    return notes
