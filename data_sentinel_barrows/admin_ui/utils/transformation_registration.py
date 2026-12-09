"""Agent 3 transformation registration, shared by every page that registers one.

The Transformation Onboarding wizard, the Transformation Registry page and the
SQL Review page all register into uc3_transformation_registry_b. They used to
each do their own (partial) validation; this module is the single place that
decides whether a registration is valid, so the three pages behave the same:

* the notebook path is a workspace path (browser links are rejected with a
  hint), the notebook exists and, if a function name is given, defines it;
* the expected survival rate is accepted as 92 or 0.92;
* only known checks are stored, in a fixed order;
* the same transformation cannot be registered twice while active;
* the business-date column of the source and target table is resolved
  (explicit choice > layer registry > detection) so ROW_COUNT_RATIO can run;
* registered_by is the signed-in user, not a hardcoded or typed name.

Database and API access are passed in, so the logic is unit-testable.
"""
from __future__ import annotations

import base64
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

CHECK_IDS: Tuple[str, ...] = ("JOIN_FANOUT", "NULL_FILTER", "AGGREGATION_ORDER", "ROW_COUNT_RATIO")
STATIC_CHECK_IDS: Tuple[str, ...] = ("JOIN_FANOUT", "NULL_FILTER", "AGGREGATION_ORDER")

# Name-based fallbacks, most specific first.
DATE_NAME_CANDIDATES: Tuple[str, ...] = (
    "business_date", "transaction_date", "measurement_date", "event_date",
    "partition_date", "load_date", "date", "dt",
)
DATE_TYPES: Tuple[str, ...] = ("DATE", "TIMESTAMP", "TIMESTAMP_NTZ")
# Audit / pipeline columns are dates but never the business date.
_NON_BUSINESS_DATE = re.compile(
    r"^(__start_at|__end_at|_commit_timestamp|_rescued_data|updated|.*_updated|"
    r"created(_at|_timestamp)?|ingest\w*|load_timestamp|.*_ts)$",
    re.IGNORECASE,
)
_URL_RE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_SOURCE_EXTENSIONS = (".ipynb", ".py", ".sql", ".scala", ".r")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_\-]+$")

SIGNED_IN_USER_HEADERS: Tuple[str, ...] = (
    "X-Forwarded-Email", "X-Forwarded-Preferred-Username", "X-Forwarded-User",
)


# ── Field normalisation ───────────────────────────────────────────────────────

def normalize_notebook_path(raw: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Return (workspace_path, error).

    Accepts /Users/..., /Workspace/Users/..., /Repos/... and Git-folder file
    paths with an extension. Browser links are rejected because the review
    agent reads code through the Workspace API, which needs a path.
    """
    path = (raw or "").strip().strip('"').strip("'").strip()
    if not path:
        return None, "Enter the notebook's workspace path."
    if _URL_RE.match(path) or "/editor/notebooks/" in path or "#notebook/" in path:
        return None, (
            "That is a browser link, not a workspace path. Open the notebook, "
            "use the menu next to its name > Copy path, and paste that here "
            "(for example /Workspace/Users/you@8451.com/my_notebook)."
        )
    if not path.startswith("/"):
        return None, "The notebook path must start with / (for example /Users/you@8451.com/my_notebook)."
    path = re.sub(r"/{2,}", "/", path).rstrip("/")
    if path == "/Workspace" or path.startswith("/Workspace/"):
        path = path[len("/Workspace"):] or "/"
    lowered = path.lower()
    for ext in _SOURCE_EXTENSIONS:
        if lowered.endswith(ext):
            path = path[: -len(ext)]
            break
    if path in ("", "/"):
        return None, "Enter the full path to the notebook, not a folder."
    return path, None


def normalize_survival_rate(value: Any) -> Tuple[Optional[float], Optional[str]]:
    """Accept 92 (percent) or 0.92 (fraction); return a fraction in (0, 1]."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "Enter the expected survival rate (for example 92)."
    try:
        rate = float(str(value).strip().rstrip("%"))
    except (TypeError, ValueError):
        return None, "Survival rate must be a number, for example 92 (percent) or 0.92."
    if rate > 1:
        rate = rate / 100.0
    if not 0 < rate <= 1:
        return None, "Survival rate must be greater than 0% and at most 100%."
    return round(rate, 6), None


def normalize_checks(checks: Optional[Iterable[str]]) -> Tuple[List[str], Optional[str]]:
    """Known checks only, de-duplicated, in the agent's fixed order."""
    chosen = {str(c).strip().upper() for c in (checks or []) if str(c).strip()}
    unknown = sorted(chosen - set(CHECK_IDS))
    ordered = [c for c in CHECK_IDS if c in chosen]
    if unknown:
        return ordered, f"Unknown check(s): {', '.join(unknown)}."
    if not ordered:
        return ordered, "Select at least one check to enable."
    return ordered, None


def parse_checks_enabled(raw: Any) -> List[str]:
    """Read checks_enabled as stored (JSON list or comma text). Empty -> all checks."""
    if raw is None:
        return list(CHECK_IDS)
    items: Sequence[Any]
    if isinstance(raw, (list, tuple)):
        items = raw
    else:
        text = str(raw).strip()
        if not text:
            return list(CHECK_IDS)
        try:
            parsed = json.loads(text)
            items = parsed if isinstance(parsed, list) else [parsed]
        except ValueError:
            items = [t for t in re.split(r"[,\s]+", text) if t]
    chosen, _ = normalize_checks(items)
    return chosen or list(CHECK_IDS)


def split_fqn(fqn: Optional[str]) -> Optional[Tuple[str, str, str]]:
    parts = [p.strip().strip("`") for p in str(fqn or "").split(".")]
    if len(parts) != 3 or not all(parts) or not all(_IDENTIFIER.match(p) for p in parts):
        return None
    return parts[0], parts[1], parts[2]


def function_is_defined(source: str, function_name: str, language: str = "PYTHON") -> bool:
    if not function_name:
        return True
    if (language or "PYTHON").upper() == "PYTHON":
        return re.search(rf"^\s*def\s+{re.escape(function_name)}\s*\(", source or "", re.MULTILINE) is not None
    return function_name in (source or "")


def signed_in_user(headers: Optional[Mapping[str, str]]) -> Optional[str]:
    """Databricks Apps forwards the signed-in user in these headers."""
    if not headers:
        return None
    for name in SIGNED_IN_USER_HEADERS:
        value = headers.get(name)
        if value and str(value).strip():
            return str(value).strip()
    return None


def current_request_user() -> Optional[str]:
    try:
        from flask import has_request_context, request
    except ImportError:  # pragma: no cover - flask ships with dash
        return None
    if not has_request_context():
        return None
    return signed_in_user(request.headers)


# ── Date columns ──────────────────────────────────────────────────────────────

def _is_date_type(data_type: str) -> bool:
    return str(data_type or "").upper().split("(")[0] in DATE_TYPES


def suggest_date_column(
    columns: Sequence[Tuple[str, str]],
    preferred: Optional[str] = None,
) -> Optional[str]:
    """Pick the business-date column: preferred if it exists, then a known
    name, then the only/first DATE/TIMESTAMP column that is not an audit column."""
    by_lower = {str(name).lower(): str(name) for name, _ in columns}
    if preferred and str(preferred).lower() in by_lower:
        return by_lower[str(preferred).lower()]
    for candidate in DATE_NAME_CANDIDATES:
        if candidate in by_lower:
            return by_lower[candidate]
    typed = [str(n) for n, t in columns if _is_date_type(t) and not _NON_BUSINESS_DATE.match(str(n))]
    return typed[0] if typed else None


def date_column_options(columns: Sequence[Tuple[str, str]]) -> List[Dict[str, str]]:
    """Dropdown options: likely business-date columns first, then the rest."""
    def rank(item: Tuple[str, str]) -> Tuple[int, str]:
        name, dtype = str(item[0]), str(item[1])
        if name.lower() in DATE_NAME_CANDIDATES:
            return (0, name.lower())
        if _is_date_type(dtype) and not _NON_BUSINESS_DATE.match(name):
            return (1, name.lower())
        if _is_date_type(dtype) or "date" in name.lower():
            return (2, name.lower())
        return (3, name.lower())
    return [
        {"label": f"{name}  ({str(dtype).lower()})", "value": str(name)}
        for name, dtype in sorted(columns, key=rank)
    ]


# ── Database helpers (callables injected) ─────────────────────────────────────

QueryFn = Callable[..., Any]


def load_table_columns(execute_query: QueryFn, fqn: str) -> List[Tuple[str, str]]:
    parts = split_fqn(fqn)
    if not parts:
        return []
    catalog, schema, table = parts
    df = execute_query(
        f"""
        SELECT column_name, data_type
        FROM `{catalog}`.information_schema.columns
        WHERE table_schema = :schema AND table_name = :table
        ORDER BY ordinal_position
        """,
        {"schema": schema.lower(), "table": table.lower()},
    )
    if df is None or getattr(df, "empty", True):
        return []
    return [(str(r["column_name"]), str(r["data_type"])) for _, r in df.iterrows()]


def layer_business_date_column(execute_query: QueryFn, layer_registry: str, fqn: str) -> Optional[str]:
    df = execute_query(
        f"""
        SELECT business_date_column
        FROM {layer_registry}
        WHERE lower(layer_fully_qualified_name) = lower(:fqn)
          AND is_active = true
          AND business_date_column IS NOT NULL
          AND trim(business_date_column) <> ''
        LIMIT 1
        """,
        {"fqn": fqn},
    )
    if df is None or getattr(df, "empty", True):
        return None
    return str(df.iloc[0]["business_date_column"]).strip() or None


def registry_has_date_columns(execute_query: QueryFn, registry_table: str) -> bool:
    """True once migration/add_date_columns_to_transformation_registry.sql ran."""
    parts = split_fqn(registry_table)
    if not parts:
        return False
    cols = {c.lower() for c, _ in load_table_columns(execute_query, registry_table)}
    return {"source_date_column", "target_date_column"} <= cols


def find_active_duplicate(
    rows: Iterable[Mapping[str, Any]],
    target_fqn: str,
    source_fqn: str,
    notebook_path: str,
    function_name: str,
) -> Optional[str]:
    """transformation_id of an active registration of the same code for the
    same tables, comparing normalised paths and case-insensitive names."""
    def key(target: Any, source: Any, path: Any, func: Any) -> Tuple[str, str, str, str]:
        norm_path, _ = normalize_notebook_path(str(path or ""))
        return (
            str(target or "").strip().lower(),
            str(source or "").strip().lower(),
            (norm_path or str(path or "").strip()).lower(),
            str(func or "").strip().lower(),
        )
    wanted = key(target_fqn, source_fqn, notebook_path, function_name)
    for row in rows:
        if not row.get("is_active", True):
            continue
        if key(row.get("target_fully_qualified_name"), row.get("source_fully_qualified_name"),
               row.get("notebook_path"), row.get("function_name")) == wanted:
            return str(row.get("transformation_id"))
    return None


# ── Workspace API ─────────────────────────────────────────────────────────────

def fetch_notebook(host: str, token: str, path: str, http_get: Optional[Callable[..., Any]] = None,
                   timeout: int = 30) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """Return ({'language', 'source'}, None) or (None, error)."""
    if not host or not token:
        return None, "The app has no Databricks host/token configured, so the notebook cannot be checked."
    if http_get is None:
        import requests
        http_get = requests.get
    base = host.rstrip("/")
    if not base.startswith("http"):
        base = f"https://{base}"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        status = http_get(f"{base}/api/2.0/workspace/get-status", headers=headers,
                          params={"path": path}, timeout=timeout)
        if status.status_code == 404:
            return None, f"No notebook found at {path}. Check the path (use Copy path in the notebook menu)."
        if status.status_code == 403:
            return None, f"The app is not allowed to read {path}. Give it at least Can Read on the notebook."
        if status.status_code != 200:
            return None, f"Could not check {path} (HTTP {status.status_code})."
        info = status.json() or {}
        if info.get("object_type") != "NOTEBOOK":
            kind = str(info.get("object_type") or "object").lower()
            return None, f"{path} is a {kind}, not a notebook."
        export = http_get(f"{base}/api/2.0/workspace/export", headers=headers,
                          params={"path": path, "format": "SOURCE"}, timeout=timeout)
        if export.status_code != 200:
            return None, f"Could not read the code of {path} (HTTP {export.status_code})."
        content = (export.json() or {}).get("content") or ""
        source = base64.b64decode(content).decode("utf-8", errors="replace") if content else ""
    except Exception as exc:  # network / JSON errors
        return None, f"Could not check {path}: {exc}"
    if not source.strip():
        return None, f"{path} is empty."
    return {"language": str(info.get("language") or "").upper(), "source": source}, None


# ── Registration ──────────────────────────────────────────────────────────────

@dataclass
class RegistrationRequest:
    target_fqn: str
    source_fqn: str
    notebook_path: str
    checks_enabled: Sequence[str]
    expected_survival_rate: Any
    target_layer: str = "SILVER"
    notebook_language: str = "PYTHON"
    function_name: str = ""
    description: str = ""
    source_date_column: Optional[str] = None
    target_date_column: Optional[str] = None
    registered_by_hint: Optional[str] = None
    # True when the user typed the tables instead of picking them from the
    # Layer Registry. Tables or a notebook the app itself cannot read are then
    # accepted with a warning, because Agent 3 reads them as the user who runs it.
    manual_entry: bool = False


@dataclass
class RegistrationResult:
    ok: bool
    message: str
    transformation_id: Optional[str] = None
    record: Optional[Dict[str, Any]] = None
    warnings: List[str] = field(default_factory=list)


def validate_registration(
    req: RegistrationRequest,
    *,
    execute_query: QueryFn,
    registry_table: str,
    layer_registry_table: str,
    host: str,
    token: str,
    signed_in: Optional[str] = None,
    http_get: Optional[Callable[..., Any]] = None,
) -> RegistrationResult:
    """All checks except the insert. Returns the record to insert when ok."""
    target = str(req.target_fqn or "").strip()
    source = str(req.source_fqn or "").strip()
    if not split_fqn(target):
        return RegistrationResult(False, "Select the target table (catalog.schema.table).")
    if not split_fqn(source):
        return RegistrationResult(False, (
            "Enter the source table as catalog.schema.table." if req.manual_entry else
            "The source table is missing. Pick a target that has an upstream layer in the Layer Registry, "
            "or choose 'Type the table names'."
        ))
    if target.lower() == source.lower():
        return RegistrationResult(False, "Source and target table must be different.")

    path, err = normalize_notebook_path(req.notebook_path)
    if err:
        return RegistrationResult(False, err)
    survival, err = normalize_survival_rate(req.expected_survival_rate)
    if err:
        return RegistrationResult(False, err)
    checks, err = normalize_checks(req.checks_enabled)
    if err:
        return RegistrationResult(False, err)

    function_name = str(req.function_name or "").strip()
    if function_name and not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", function_name):
        return RegistrationResult(False, "Function name must be a plain name such as transform_raw_to_silver (no brackets or spaces).")

    warnings: List[str] = []
    notebook, err = fetch_notebook(host, token, path, http_get=http_get)
    if err:
        # Only a permission refusal is tolerated, and only for typed entries;
        # a wrong path or an empty notebook is still an error.
        if not (req.manual_entry and "not allowed to read" in err):
            return RegistrationResult(False, err)
        warnings.append(
            f"The app cannot open {path}, so the notebook and function name were not checked; "
            "Agent 3 reads it as the person who runs it."
        )
        notebook = {"language": "", "source": ""}
    language = (req.notebook_language or notebook.get("language") or "PYTHON").upper()
    if notebook.get("language") and notebook["language"] != language:
        language = notebook["language"]  # trust the workspace, not the dropdown
    if function_name and notebook["source"] and not function_is_defined(notebook["source"], function_name, language):
        return RegistrationResult(False, f"Function '{function_name}' is not defined in {path}.")

    rows_df = execute_query(
        f"""
        SELECT transformation_id, target_fully_qualified_name, source_fully_qualified_name,
               notebook_path, function_name, is_active
        FROM {registry_table}
        WHERE is_active = true AND lower(target_fully_qualified_name) = lower(:target)
        """,
        {"target": target},
    )
    rows = [] if rows_df is None or getattr(rows_df, "empty", True) else [r.to_dict() for _, r in rows_df.iterrows()]
    duplicate = find_active_duplicate(rows, target, source, path, function_name)
    if duplicate:
        return RegistrationResult(
            False,
            f"This transformation is already registered and active (ID {duplicate}). "
            "Deactivate it first if you want to register it again.",
            transformation_id=duplicate,
        )

    source_date = target_date = None
    if "ROW_COUNT_RATIO" in checks:
        resolved: Dict[str, Optional[str]] = {}
        for side, fqn, chosen in (("source", source, req.source_date_column),
                                  ("target", target, req.target_date_column)):
            columns = load_table_columns(execute_query, fqn)
            if not columns and req.manual_entry:
                typed = str(chosen or "").strip()
                if not typed:
                    return RegistrationResult(
                        False,
                        f"Type the business-date column of the {side} table. "
                        f"The app cannot read {fqn} to suggest one.",
                    )
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", typed):
                    return RegistrationResult(False, f"'{typed}' is not a valid column name.")
                resolved[side] = typed
                warnings.append(
                    f"The app cannot read {fqn}, so '{typed}' was saved as typed; "
                    "Agent 3 checks it when it runs."
                )
                continue
            if not columns:
                return RegistrationResult(False, f"Cannot read the columns of {fqn}. Check the table exists and the app can read it.")
            if chosen:
                match = next((c for c, _ in columns if c.lower() == str(chosen).strip().lower()), None)
                if not match:
                    return RegistrationResult(False, f"Column '{chosen}' does not exist in {fqn}.")
                resolved[side] = match
            else:
                resolved[side] = suggest_date_column(
                    columns, layer_business_date_column(execute_query, layer_registry_table, fqn))
            if not resolved[side]:
                return RegistrationResult(
                    False,
                    f"Pick the business-date column of the {side} table ({fqn.split('.')[-1]}). "
                    "Row Count Ratio compares both tables for one business date.",
                )
        source_date, target_date = resolved["source"], resolved["target"]

    registered_by = signed_in or str(req.registered_by_hint or "").strip() or "unknown"
    record = {
        "transformation_id": str(uuid.uuid4()),
        "target_fully_qualified_name": target,
        "target_layer": (req.target_layer or "SILVER").upper(),
        "notebook_path": path,
        "notebook_language": language,
        "function_name": function_name,
        "source_fully_qualified_name": source,
        "transformation_description": str(req.description or "").strip(),
        "checks_enabled": json.dumps(checks),
        "expected_survival_rate": survival,
        "registered_by": registered_by,
        "source_date_column": source_date,
        "target_date_column": target_date,
    }
    return RegistrationResult(True, "Valid.", transformation_id=record["transformation_id"],
                              record=record, warnings=warnings)


def register_transformation(
    req: RegistrationRequest,
    *,
    execute_query: QueryFn,
    execute_write: QueryFn,
    insert_query_builder: Callable[..., Tuple[str, Dict[str, Any]]],
    registry_table: str,
    layer_registry_table: str,
    host: str,
    token: str,
    signed_in: Optional[str] = None,
    http_get: Optional[Callable[..., Any]] = None,
) -> RegistrationResult:
    result = validate_registration(
        req, execute_query=execute_query, registry_table=registry_table,
        layer_registry_table=layer_registry_table, host=host, token=token,
        signed_in=signed_in, http_get=http_get,
    )
    if not result.ok:
        return result
    record = dict(result.record or {})
    include_dates = registry_has_date_columns(execute_query, registry_table)
    query, params = insert_query_builder(**record, include_date_columns=include_dates)
    execute_write(query, params)
    note = "" if include_dates or "ROW_COUNT_RATIO" not in json.loads(record["checks_enabled"]) else (
        " Date columns were not saved because the registry is missing the new columns; "
        "run migration/add_date_columns_to_transformation_registry.sql."
    )
    extra = (" " + " ".join(result.warnings)) if result.warnings else ""
    return RegistrationResult(
        True,
        f"Transformation registered by {record['registered_by']}. ID: {record['transformation_id']}.{note}{extra}",
        transformation_id=record["transformation_id"],
        record=record,
        warnings=list(result.warnings),
    )


def _app_context() -> Dict[str, Any]:
    """Real dependencies used by the Dash pages (imported lazily)."""
    from config.settings import DATABRICKS_HOST, DATABRICKS_TOKEN, TARGET_CATALOG, TARGET_SCHEMA
    from db.connection import execute_query, execute_write
    prefix = f"{TARGET_CATALOG}.{TARGET_SCHEMA}."
    return {
        "execute_query": execute_query,
        "execute_write": execute_write,
        "registry_table": f"{prefix}uc3_transformation_registry_b",
        "layer_registry_table": f"{prefix}uc2_layer_registry_b",
        "host": DATABRICKS_HOST,
        "token": DATABRICKS_TOKEN,
    }


def validate_in_app(req: RegistrationRequest) -> RegistrationResult:
    ctx = _app_context()
    ctx.pop("execute_write")
    return validate_registration(req, signed_in=current_request_user(), **ctx)


def register_in_app(req: RegistrationRequest) -> RegistrationResult:
    from db.queries import insert_transformation
    return register_transformation(
        req, insert_query_builder=insert_transformation,
        signed_in=current_request_user(), **_app_context(),
    )


def date_column_options_in_app(fqn: Optional[str]) -> Tuple[List[Dict[str, str]], Optional[str]]:
    """(dropdown options, suggested value) for a table's business-date column."""
    if not split_fqn(fqn):
        return [], None
    ctx = _app_context()
    columns = load_table_columns(ctx["execute_query"], str(fqn))
    preferred = layer_business_date_column(ctx["execute_query"], ctx["layer_registry_table"], str(fqn))
    return date_column_options(columns), suggest_date_column(columns, preferred)
