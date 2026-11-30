# components/column_check_rules.py
#
# Which column-level checks make sense for which column?
#
# The wizard classifies every column into a "kind" from its data type, its
# name and (optionally) a small data profile, then offers ONLY the checks that
# are meaningful for that kind. Pure Python (no Dash / Spark imports) so the
# rules can be unit-tested.
#
#   kind        examples                         checks offered
#   ----------  -------------------------------  -----------------------------------------------
#   SYSTEM      _rescued_data, __START_AT        none (table-level Malformed Records covers it)
#   ID          id, placementId, campaign_id     NULL_SPIKE, CARDINALITY_DRIFT, REFERENTIAL_INTEGRITY
#                                                (+ FORMAT_PATTERN for string ids)
#   DATE        DATE / TIMESTAMP columns         NULL_SPIKE, DATE_VALIDITY, CROSS_COLUMN_CONSISTENCY
#   DATE_STRING STRING holding dates             same as DATE
#   BOOLEAN     test, hasSensor                  NULL_SPIKE, DISTRIBUTION_DRIFT
#   NUMBER      spotPlays, budget, uptime        NULL_SPIKE, NUMERIC_RANGE, DISTRIBUTION_DRIFT,
#                                                CROSS_COLUMN_CONSISTENCY
#                                                (+ CATEGORICAL_DOMAIN, CARDINALITY_DRIFT for
#                                                 low-cardinality integers)
#   CATEGORY    status, media_format             NULL_SPIKE, CATEGORICAL_DOMAIN, CARDINALITY_DRIFT
#   TEXT        names, urls                      NULL_SPIKE, FORMAT_PATTERN
#   TEXT_OR_CAT string, no profile available     NULL_SPIKE, CATEGORICAL_DOMAIN, CARDINALITY_DRIFT,
#                                                FORMAT_PATTERN
#   COMPLEX     STRUCT / ARRAY / MAP             NULL_SPIKE (nested leaves are classified on
#                                                their own type)

import json
import re

KIND_SYSTEM = "SYSTEM"
KIND_SYSTEM_TS = "SYSTEM_TS"   # SCD2 / CDC timestamps that do deserve integrity checks
KIND_ID = "ID"
KIND_DATE = "DATE"
KIND_DATE_STRING = "DATE_STRING"
KIND_BOOLEAN = "BOOLEAN"
KIND_NUMBER = "NUMBER"
KIND_CATEGORY = "CATEGORY"
KIND_TEXT = "TEXT"
KIND_TEXT_OR_CAT = "TEXT_OR_CAT"
KIND_COMPLEX = "COMPLEX"

# Columns written by ingestion / CDC machinery, not business data.
SYSTEM_COLUMNS = {
    "_rescued_data", "__start_at", "__end_at",
    "_change_type", "_commit_version", "_commit_timestamp",
}

# Of the system columns, these timestamps carry meaning worth checking (valid dates,
# never-null arrival time, end >= start). Everything else in SYSTEM_COLUMNS gets no checks.
SYSTEM_TS_CHECKS = {
    "__start_at": ["NULL_SPIKE", "DATE_VALIDITY"],
    "__end_at": ["DATE_VALIDITY", "CROSS_COLUMN_CONSISTENCY"],
    "_commit_timestamp": ["DATE_VALIDITY"],
}
# Zero tolerance by default: any bad value warns, 1% or more is critical.
SYSTEM_TS_THRESHOLDS = (0.0, 1.0)

ID_NAME_REGEX = r"^(id)$|(Id|_id|_ID|_key|_KEY)$"
DATE_NAME_REGEX = (
    r"(date|time|timestamp|created|updated|modified|_at$|_dt$|^start$|^end$|^start_|^end_)"
)
# Columns that must not hold future timestamps (checked by DATE_VALIDITY).
NO_FUTURE_NAME_REGEX = r"(created|updated|modified|_at$|_dt$|timestamp|load|ingest)"

COMPLEX_BASES = {"MAP", "STRUCT", "ARRAY", "VARIANT", "OBJECT"}
INTEGER_TYPES = {"TINYINT", "SMALLINT", "INT", "INTEGER", "BIGINT", "LONG", "SHORT", "BYTE"}
DECIMAL_TYPES = {"FLOAT", "DOUBLE", "DECIMAL", "REAL", "NUMERIC", "DEC"}
STRING_TYPES = {"STRING", "VARCHAR", "CHAR"}
DATE_TYPES = {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "DATETIME"}

# Profile thresholds (profile = one cheap sample query, see build_profile_sql)
PROFILE_MIN_ROWS = 20           # fewer non-null sample values -> not enough to decide
DATE_STRING_MIN_RATIO = 0.80    # share of values that parse as dates
CATEGORY_MAX_DISTINCT = 50      # at most this many distinct values ...
CATEGORY_MAX_RATIO = 0.20       # ... and at most this share of the sampled rows
PROFILE_SAMPLE_ROWS = 20000
PROFILE_MAX_COLUMNS = 80

CHECK_LABELS = {
    "NULL_SPIKE": "Null spike",
    "NUMERIC_RANGE": "Range",
    "DISTRIBUTION_DRIFT": "Distribution",
    "FORMAT_PATTERN": "Format",
    "CATEGORICAL_DOMAIN": "Domain",
    "CARDINALITY_DRIFT": "Cardinality",
    "CROSS_COLUMN_CONSISTENCY": "Cross-column",
    "DATE_VALIDITY": "Date validity",
    "REFERENTIAL_INTEGRITY": "Referential integrity",
}

CHECK_HELP = {
    "NULL_SPIKE": "Null rate rises above its baseline.",
    "NUMERIC_RANGE": "Values outside the range seen in the baseline (or a fixed min/max).",
    "DISTRIBUTION_DRIFT": "The daily average shifts away from its baseline.",
    "FORMAT_PATTERN": "Values whose shape differs from the shapes seen in the baseline.",
    "CATEGORICAL_DOMAIN": "Values never seen in the baseline.",
    "CARDINALITY_DRIFT": "Number of distinct values changes vs baseline.",
    "CROSS_COLUMN_CONSISTENCY": "A rule between two columns is broken (e.g. start <= end).",
    "DATE_VALIDITY": "Unparseable, out-of-range or (for audit columns) future dates.",
    "REFERENTIAL_INTEGRITY": "Values missing from the parent table's key column.",
}

# Checks that need extra input from the user.
CHECKS_WITH_PARAMS = ("REFERENTIAL_INTEGRITY", "CROSS_COLUMN_CONSISTENCY")
CROSS_OPERATORS = ["<=", "<", "=", ">=", ">", "!="]

_BASE_CHECKS = {
    KIND_SYSTEM: [],
    KIND_ID: ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY"],
    KIND_DATE: ["NULL_SPIKE", "DATE_VALIDITY", "CROSS_COLUMN_CONSISTENCY"],
    KIND_DATE_STRING: ["NULL_SPIKE", "DATE_VALIDITY", "CROSS_COLUMN_CONSISTENCY"],
    KIND_BOOLEAN: ["NULL_SPIKE", "DISTRIBUTION_DRIFT"],
    KIND_NUMBER: ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT",
                  "CROSS_COLUMN_CONSISTENCY"],
    KIND_CATEGORY: ["NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT"],
    KIND_TEXT: ["NULL_SPIKE", "FORMAT_PATTERN"],
    KIND_TEXT_OR_CAT: ["NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT",
                       "FORMAT_PATTERN"],
    KIND_COMPLEX: ["NULL_SPIKE"],
}

_DEFAULT_CHECKS = {
    KIND_SYSTEM: [],
    KIND_ID: ["NULL_SPIKE", "CARDINALITY_DRIFT"],
    KIND_DATE: ["NULL_SPIKE", "DATE_VALIDITY"],
    KIND_DATE_STRING: ["NULL_SPIKE", "DATE_VALIDITY"],
    KIND_BOOLEAN: ["NULL_SPIKE"],
    KIND_NUMBER: ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT"],
    KIND_CATEGORY: ["NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT"],
    KIND_TEXT: ["NULL_SPIKE"],
    KIND_TEXT_OR_CAT: ["NULL_SPIKE", "CARDINALITY_DRIFT"],
    KIND_COMPLEX: ["NULL_SPIKE"],
}


# ── Helpers ────────────────────────────────────────────────────────────────

def _base_type(dtype: str) -> str:
    return (dtype or "STRING").upper().split("<")[0].split("(")[0].strip()


def _leaf_name(column_name: str) -> str:
    """Last meaningful segment of a (possibly nested) column path."""
    parts = [p for p in re.split(r"[.\[\]]+", column_name or "") if p]
    if not parts:
        return ""
    if parts[-1] == "items" and len(parts) > 1:
        return parts[-2]
    return parts[-1]


def is_system_column(column_name: str) -> bool:
    return (column_name or "").strip().lower() in SYSTEM_COLUMNS


def looks_like_id(column_name: str) -> bool:
    return bool(re.search(ID_NAME_REGEX, _leaf_name(column_name)))


def looks_like_date_name(column_name: str) -> bool:
    return bool(re.search(DATE_NAME_REGEX, _leaf_name(column_name).lower()))


def future_dates_not_allowed(column_name: str) -> bool:
    return bool(re.search(NO_FUTURE_NAME_REGEX, _leaf_name(column_name).lower()))


# ── Classification ─────────────────────────────────────────────────────────

def classify_column(column_name: str, dtype: str, profile: dict = None) -> str:
    """
    Return the column kind. `profile` is optional and looks like
    {"non_null": int, "distinct": int, "date_parse_ratio": float | None}.
    """
    base = _base_type(dtype)
    profile = profile or {}

    if is_system_column(column_name) and "." not in (column_name or ""):
        if (column_name or "").strip().lower() in SYSTEM_TS_CHECKS:
            return KIND_SYSTEM_TS
        return KIND_SYSTEM
    if base in COMPLEX_BASES:
        return KIND_COMPLEX
    if base in DATE_TYPES:
        return KIND_DATE
    if base == "BOOLEAN":
        return KIND_BOOLEAN
    if looks_like_id(column_name) and base in (STRING_TYPES | INTEGER_TYPES):
        return KIND_ID

    non_null = int(profile.get("non_null") or 0)
    distinct = int(profile.get("distinct") or 0)
    enough = non_null >= PROFILE_MIN_ROWS

    if base in INTEGER_TYPES:
        if enough and distinct <= CATEGORY_MAX_DISTINCT and distinct <= non_null * CATEGORY_MAX_RATIO:
            return KIND_CATEGORY  # e.g. a small code column stored as an int
        return KIND_NUMBER
    if base in DECIMAL_TYPES:
        return KIND_NUMBER

    # STRING-like (and anything unknown is treated as text)
    ratio = profile.get("date_parse_ratio")
    if enough and ratio is not None and ratio >= DATE_STRING_MIN_RATIO:
        return KIND_DATE_STRING
    if (not enough or ratio is None) and looks_like_date_name(column_name):
        return KIND_DATE_STRING
    if enough:
        if distinct <= CATEGORY_MAX_DISTINCT and distinct <= non_null * CATEGORY_MAX_RATIO:
            return KIND_CATEGORY
        return KIND_TEXT
    return KIND_TEXT_OR_CAT


def available_checks(column_name: str, dtype: str, profile: dict = None) -> list:
    """Checks that apply to this column (nothing here is 'coming soon')."""
    kind = classify_column(column_name, dtype, profile)
    if kind == KIND_SYSTEM_TS:
        return list(SYSTEM_TS_CHECKS[(column_name or "").strip().lower()])
    checks = list(_BASE_CHECKS.get(kind, ["NULL_SPIKE"]))

    base = _base_type(dtype)
    if kind == KIND_ID and base in STRING_TYPES:
        checks.append("FORMAT_PATTERN")
    if kind == KIND_NUMBER and base in INTEGER_TYPES:
        profile = profile or {}
        non_null = int(profile.get("non_null") or 0)
        distinct = int(profile.get("distinct") or 0)
        if non_null >= PROFILE_MIN_ROWS and distinct <= CATEGORY_MAX_DISTINCT:
            checks += ["CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT"]
    return checks


def default_checks(column_name: str, dtype: str, profile: dict = None) -> list:
    kind = classify_column(column_name, dtype, profile)
    if kind == KIND_SYSTEM_TS:
        return list(SYSTEM_TS_CHECKS[(column_name or "").strip().lower()])
    allowed = set(available_checks(column_name, dtype, profile))
    return [c for c in _DEFAULT_CHECKS.get(kind, ["NULL_SPIKE"]) if c in allowed]


# ── Data profile (one cheap query, best effort) ────────────────────────────

def _q(identifier: str) -> str:
    return "`" + str(identifier).replace("`", "``") + "`"


def profile_candidates(columns: list) -> list:
    """Top-level STRING / INTEGER columns worth profiling: [(name, dtype), ...]."""
    out = []
    for c in columns or []:
        name, dtype = c.get("name", ""), c.get("dtype", "")
        base = _base_type(dtype)
        if not name or "." in name or "[" in name or is_system_column(name):
            continue
        if base in STRING_TYPES or base in INTEGER_TYPES:
            out.append((name, dtype))
        if len(out) >= PROFILE_MAX_COLUMNS:
            break
    return out


def build_profile_sql(fqn: str, candidates: list):
    """
    One query over a bounded sample. Returns (sql, aliases) where aliases maps
    column name -> (non_null_alias, distinct_alias, date_alias_or_None).
    `fqn` must already be validated by the caller (three safe parts).
    """
    if not candidates:
        return None, {}
    parts, aliases = [], {}
    for i, (name, dtype) in enumerate(candidates):
        col = _q(name)
        nn, nd = f"nn_{i}", f"nd_{i}"
        parts.append(f"count({col}) AS {nn}")
        parts.append(f"approx_count_distinct({col}) AS {nd}")
        dt_alias = None
        if _base_type(dtype) in STRING_TYPES:
            dt_alias = f"dt_{i}"
            parts.append(f"count_if(try_to_timestamp({col}) IS NOT NULL) AS {dt_alias}")
        aliases[name] = (nn, nd, dt_alias)
    cols_sql = ", ".join(_q(n) for n, _ in candidates)
    sql = (
        f"SELECT {', '.join(parts)} FROM "
        f"(SELECT {cols_sql} FROM {fqn} LIMIT {PROFILE_SAMPLE_ROWS})"
    )
    return sql, aliases


def parse_profile_row(row: dict, aliases: dict) -> dict:
    """Turn the single result row into {column: {non_null, distinct, date_parse_ratio}}."""
    out = {}
    for name, (nn, nd, dt) in aliases.items():
        try:
            non_null = int(row.get(nn) or 0)
            distinct = int(row.get(nd) or 0)
            ratio = None
            if dt is not None and non_null > 0:
                ratio = int(row.get(dt) or 0) / non_null
        except (TypeError, ValueError):
            continue
        out[name] = {"non_null": non_null, "distinct": distinct, "date_parse_ratio": ratio}
    return out


# ── Per-check parameters (stored in custom_parameters JSON) ────────────────

_FQN_RE = re.compile(r"^[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+$")
_COL_RE = re.compile(r"^[A-Za-z0-9_\.\[\]\-]+$")


def validate_check_params(check: str, params: dict, own_column: str = None):
    """Return an error string, or None when the parameters are usable."""
    params = params or {}
    if check == "REFERENTIAL_INTEGRITY":
        table = str(params.get("ref_table") or "").strip()
        col = str(params.get("ref_column") or "").strip()
        if not table or not col:
            return "enter the parent table and parent column"
        if not _FQN_RE.match(table):
            return "parent table must be catalog.schema.table"
        if not _COL_RE.match(col):
            return "parent column has invalid characters"
    elif check == "CROSS_COLUMN_CONSISTENCY":
        other = str(params.get("other_column") or "").strip()
        op = str(params.get("operator") or "").strip()
        if not other or not op:
            return "choose the other column and the operator"
        if op not in CROSS_OPERATORS:
            return "unsupported operator"
        if own_column and other == own_column:
            return "the other column must be different"
    return None


def clean_check_params(check: str, params: dict) -> dict:
    """Keep only the keys a check understands, trimmed."""
    params = params or {}
    if check == "REFERENTIAL_INTEGRITY":
        keys = ("ref_table", "ref_column")
    elif check == "CROSS_COLUMN_CONSISTENCY":
        keys = ("other_column", "operator")
    else:
        return {}
    return {k: str(params.get(k)).strip() for k in keys if params.get(k) not in (None, "")}


def params_to_json(check: str, params: dict):
    cleaned = clean_check_params(check, params)
    return json.dumps(cleaned, sort_keys=True) if cleaned else None


def params_from_json(raw) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw) if isinstance(raw, str) else dict(raw)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


# ── Column defaults that depend on the column itself ───────────────────────

def default_thresholds(column_name: str):
    """(warn, crit) a column starts with; None means use the wizard default."""
    if (column_name or "").strip().lower() in SYSTEM_TS_CHECKS:
        return SYSTEM_TS_THRESHOLDS
    return None


def default_params(column_name: str, all_column_names) -> dict:
    """Pre-filled check settings, e.g. __END_AT must not be before __START_AT."""
    if (column_name or "").strip().lower() == "__end_at":
        for name in all_column_names or []:
            if str(name).lower() == "__start_at":
                return {"CROSS_COLUMN_CONSISTENCY": {"other_column": str(name), "operator": ">="}}
    return {}


def enabled_by_default(column_name: str, dtype: str, profile: dict = None) -> bool:
    """Columns with no applicable check start switched off (nothing to configure)."""
    return bool(available_checks(column_name, dtype, profile))
