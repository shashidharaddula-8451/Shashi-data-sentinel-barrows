"""Per-domain agent switches, shared by the admin app and the agent notebooks.

A domain is a named group of tables (for example ``barrows``), defined by
table-name patterns such as ``comms_media_prd.exposure_data_asset.*barrows*``.
An admin can switch each agent on or off per domain. A switched-off agent
skips that domain's tables on its next run; nothing is deleted.

Rules that keep this safe for every agent:

* Fail open: if the settings tables are missing or unreadable, or a domain has
  no recorded setting, the agent is ON. Switching an agent off is always an
  explicit admin action.
* Tables that match no domain are never skipped.
* If a table matches several domains, the most specific pattern wins.
* Settings are an append-only log; the latest row per (domain, agent) wins,
  so every change keeps who made it and when.

This module has no Spark or Dash imports so both sides can use it.
Keep ``common/agent_domains.py`` and ``admin_ui/common/agent_domains.py``
identical (enforced by tests/test_check_catalog_sync.py).
"""

from __future__ import annotations

import fnmatch
import json
import re
from collections import Counter, OrderedDict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# (agent_key, label shown in the app, agent number)
AGENTS: List[Tuple[str, str, int]] = [
    ("VALIDATION", "Validation", 1),
    ("RECONCILIATION", "Reconciliation", 2),
    ("TRANSFORMATION_REVIEW", "Transformation review", 3),
    ("KPI_ASSURANCE", "KPI Assurance", 4),
]
AGENT_KEYS: List[str] = [a[0] for a in AGENTS]
AGENT_LABELS: Dict[str, str] = {a[0]: a[1] for a in AGENTS}

DOMAIN_REGISTRY_TABLE = "uc0_domain_registry_b"
DOMAIN_AGENT_SETTINGS_TABLE = "uc0_domain_agent_settings_b"

_DOMAIN_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_PATTERN_RE = re.compile(r"^[a-z0-9_*?\-]+(\.[a-z0-9_*?\-]+){0,2}$")

# Words that describe a layer or a project prefix, not a business domain.
_NON_DOMAIN_TOKENS = {
    "bronze", "silver", "gold", "raw", "stg", "staging", "tmp", "temp",
    "uc0", "uc1", "uc2", "uc3", "uc4", "b", "v", "daily", "weekly",
    "monthly", "dim", "fact", "fct", "agg", "summary", "metrics", "table",
}


# ── Validation / normalisation ────────────────────────────────────────────────

def normalize_domain_name(raw) -> Tuple[Optional[str], Optional[str]]:
    """Return (name, error). Names are lower_snake_case, 2-40 characters."""
    name = re.sub(r"[\s\-]+", "_", str(raw or "").strip().lower())
    if not name:
        return None, "Enter a domain name."
    if not _DOMAIN_NAME_RE.match(name):
        return None, (
            "Domain names use lower-case letters, digits and underscores, "
            "start with a letter and are 2-40 characters long."
        )
    return name, None


def parse_patterns(raw) -> List[str]:
    """Accept a JSON list, a Python list, or comma/newline separated text."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        text = str(raw).strip()
        if not text:
            return []
        items = None
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    items = parsed
            except ValueError:
                items = None
        if items is None:
            items = re.split(r"[,\n;]+", text)
    out: List[str] = []
    for item in items:
        p = str(item or "").strip().strip('"').strip("'").strip().lower()
        if p and p not in out:
            out.append(p)
    return out


def validate_patterns(patterns: Sequence[str]) -> Optional[str]:
    """Return an error message, or None when every pattern is usable."""
    if not [p for p in (patterns or []) if not p.startswith("!")]:
        return "Add at least one table pattern, for example catalog.schema.*barrows*."
    for raw in patterns:
        p = raw[1:] if raw.startswith("!") else raw  # "!table" excludes a table
        if not _PATTERN_RE.match(p):
            return (
                f"'{p}' is not a valid pattern. Use catalog.schema.table with "
                "* as a wildcard, for example comms_media_prd.exposure_data_asset.*barrows*."
            )
        if p.replace(".", "").replace("*", "").replace("?", "") == "":
            return f"'{p}' would match every table. Make it more specific."
    return None


def _full_pattern(p: str) -> str:
    """A pattern with fewer than three parts matches everything below it."""
    parts = p.split(".")
    while len(parts) < 3:
        parts.append("*")
    return ".".join(parts)


def pattern_specificity(p: str) -> Tuple[int, int]:
    """Higher is more specific: more literal characters, fewer wildcards."""
    full = _full_pattern(p)
    literal = len(full.replace("*", "").replace("?", ""))
    wildcards = full.count("*") + full.count("?")
    return literal, -wildcards


def matches(fqn: str, pattern: str) -> bool:
    if not fqn or not pattern:
        return False
    return fnmatch.fnmatchcase(str(fqn).strip().lower(), _full_pattern(pattern.lower()))


# ── Resolution ────────────────────────────────────────────────────────────────

def active_domains(domains: Iterable[dict]) -> List[dict]:
    out = []
    for d in domains or []:
        if d is None:
            continue
        active = d.get("is_active")
        if active is False or str(active).lower() == "false":
            continue
        name = str(d.get("domain_name") or "").strip().lower()
        if not name:
            continue
        out.append({**d, "domain_name": name, "table_patterns": parse_patterns(d.get("table_patterns"))})
    return out


def resolve_domain(fqn: str, domains: Iterable[dict]) -> Optional[str]:
    """Return the domain a table belongs to, or None when it matches none."""
    best: Optional[Tuple[Tuple[int, int], str]] = None
    for d in active_domains(domains):
        # "!pattern" entries remove tables from this domain even when another
        # pattern of the same domain matches them (e.g. one unticked table).
        if any(p.startswith("!") and matches(fqn, p[1:]) for p in d["table_patterns"]):
            continue
        for p in d["table_patterns"]:
            if p.startswith("!"):
                continue
            if matches(fqn, p):
                key = (pattern_specificity(p), d["domain_name"])
                # Most specific wins; ties go to the alphabetically first name
                # so the answer never depends on row order.
                if best is None or key[0] > best[0] or (key[0] == best[0] and key[1] < best[1]):
                    best = key
    return best[1] if best else None


def latest_settings(rows: Iterable[dict]) -> Dict[Tuple[str, str], dict]:
    """Latest row per (domain, agent) from the append-only settings log."""
    latest: Dict[Tuple[str, str], dict] = {}
    for r in rows or []:
        domain = str(r.get("domain_name") or "").strip().lower()
        agent = str(r.get("agent_key") or "").strip().upper()
        if not domain or agent not in AGENT_KEYS:
            continue
        key = (domain, agent)
        ts = str(r.get("changed_timestamp") or "")
        current = latest.get(key)
        if current is None or ts >= str(current.get("changed_timestamp") or ""):
            latest[key] = r
    return latest


def _enabled_value(row: Optional[dict]) -> bool:
    if row is None:
        return True
    value = row.get("is_enabled")
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("false", "0", "no", "off")


def is_domain_agent_enabled(domain: Optional[str], agent_key: str, settings: Dict[Tuple[str, str], dict]) -> bool:
    if not domain:
        return True
    return _enabled_value((settings or {}).get((domain, agent_key)))


def is_agent_enabled_for_table(fqn: str, agent_key: str, domains: Iterable[dict], settings: Dict[Tuple[str, str], dict]) -> bool:
    return is_domain_agent_enabled(resolve_domain(fqn, domains), agent_key, settings)


def split_by_switch(
    fqns: Iterable[str],
    agent_key: str,
    domains: Iterable[dict],
    settings: Dict[Tuple[str, str], dict],
) -> Tuple[List[str], List[Tuple[str, str]]]:
    """Return (tables to process, [(skipped table, domain)]). Order is kept."""
    domains = active_domains(domains)
    keep: List[str] = []
    skipped: List[Tuple[str, str]] = []
    for fqn in fqns or []:
        domain = resolve_domain(fqn, domains)
        if is_domain_agent_enabled(domain, agent_key, settings):
            keep.append(fqn)
        else:
            skipped.append((fqn, domain))
    return keep, skipped


# ── Suggestions ───────────────────────────────────────────────────────────────

def _tokens(table_name: str) -> set:
    return {t for t in re.split(r"[_\W]+", table_name.lower()) if t and t not in _NON_DOMAIN_TOKENS and not t.isdigit()}


def suggest_domains(fqns: Iterable[str], existing_domains: Iterable[dict] = ()) -> List[dict]:
    """Suggest domains for registered tables that no domain covers yet.

    Tables are grouped by catalog.schema. If one word appears in every table
    name of the group (for example 'barrows'), that word becomes the domain;
    otherwise the schema name does. Suggestions are only a starting point the
    admin can rename or edit before saving.
    """
    existing = active_domains(existing_domains)
    taken = {d["domain_name"] for d in existing}
    groups: "OrderedDict[str, List[str]]" = OrderedDict()
    for fqn in sorted({str(f).strip().lower() for f in fqns or [] if f}):
        parts = fqn.split(".")
        if len(parts) != 3 or resolve_domain(fqn, existing):
            continue
        groups.setdefault(f"{parts[0]}.{parts[1]}", []).append(fqn)

    suggestions: List[dict] = []
    for prefix, tables in groups.items():
        counts: Counter = Counter()
        for t in tables:
            counts.update(_tokens(t.split(".")[-1]))
        shared = sorted(tok for tok, c in counts.items() if c == len(tables) and len(tok) >= 3)
        if shared:
            token = shared[0]
            name, pattern = token, f"{prefix}.*{token}*"
        else:
            schema = prefix.split(".")[1]
            name, pattern = re.sub(r"[^a-z0-9_]", "_", schema), f"{prefix}.*"
        if not name[:1].isalpha():
            name = f"d_{name}"
        base, n = name[:40], 2
        while name in taken:
            name = f"{base[:37]}_{n}"
            n += 1
        taken.add(name)
        suggestions.append({"domain_name": name, "table_patterns": [pattern], "tables": tables})
    return suggestions


# ── Spark loader for agent notebooks ──────────────────────────────────────────

def load_state_spark(spark, catalog: str, schema: str):
    """Return (domains, settings, note). Never raises: fails open to 'all on'."""
    prefix = f"{catalog}.{schema}"
    try:
        domains = [r.asDict() for r in spark.table(f"{prefix}.{DOMAIN_REGISTRY_TABLE}").collect()]
    except Exception as e:  # table missing or unreadable
        return [], {}, f"Domain switches not set up ({type(e).__name__}); every table is processed."
    try:
        rows = [r.asDict() for r in spark.table(f"{prefix}.{DOMAIN_AGENT_SETTINGS_TABLE}").collect()]
    except Exception as e:
        return domains, {}, f"Domain switch log unreadable ({type(e).__name__}); every table is processed."
    return domains, latest_settings(rows), None


def apply_domain_switches(spark, catalog: str, schema: str, agent_key: str, fqns: Iterable[str], log=print):
    """Notebook helper: filter tables for one agent and print what was skipped."""
    fqns = list(fqns or [])
    domains, settings, note = load_state_spark(spark, catalog, schema)
    if note:
        log(note)
        return fqns, []
    keep, skipped = split_by_switch(fqns, agent_key, domains, settings)
    for fqn, domain in skipped:
        log(f"Skipping {fqn}: {AGENT_LABELS.get(agent_key, agent_key)} is switched off for domain '{domain}'.")
    return keep, skipped
