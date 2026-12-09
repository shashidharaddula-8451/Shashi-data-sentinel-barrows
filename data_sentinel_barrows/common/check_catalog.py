import re
from typing import Dict, List, Optional, Tuple

IMPLEMENTED_COLUMN_CHECKS = {
    "NULL_SPIKE",
    "NUMERIC_RANGE",
    "CATEGORICAL_DOMAIN",
    "CARDINALITY_DRIFT",
    "FORMAT_PATTERN",
    "DATE_VALIDITY",
    "REFERENTIAL_INTEGRITY",
    "DISTRIBUTION_DRIFT",
    "CROSS_COLUMN_CONSISTENCY",
}

IMPLEMENTED_TABLE_CHECKS = {
    "VOLUME_ANOMALY",
    "SCHEMA_CONFORMANCE",
    "DUPLICATE_CHECK",
    "PARTITION_FRESHNESS",
    "MALFORMED_RECORDS",
}

BASELINE_FREE_CHECKS = {
    "DUPLICATE_CHECK",
    "SCHEMA_CONFORMANCE",
    "DATE_VALIDITY",
    "PARTITION_FRESHNESS",
    "CROSS_COLUMN_CONSISTENCY",
    "FORMAT_PATTERN",
    "REFERENTIAL_INTEGRITY",
}

ALIASES = {
    "SCHEMA_DRIFT": "SCHEMA_CONFORMANCE",
    "DUPLICATE_INGESTION": "DUPLICATE_CHECK",
}

SYSTEM_COLUMNS = {"__START_AT", "__END_AT", "_rescued_data", "_metadata", "_object_metadata"}
_SYSTEM_COLUMNS_LOWER = {c.lower() for c in SYSTEM_COLUMNS}

LABELS = {
    "NULL_SPIKE": "Null Spike",
    "NUMERIC_RANGE": "Numeric Range",
    "CATEGORICAL_DOMAIN": "Categorical Domain",
    "CARDINALITY_DRIFT": "Cardinality Drift",
    "FORMAT_PATTERN": "Format Pattern",
    "DATE_VALIDITY": "Date Validity",
    "REFERENTIAL_INTEGRITY": "Referential Integrity",
    "DISTRIBUTION_DRIFT": "Distribution Drift",
    "CROSS_COLUMN_CONSISTENCY": "Cross-column consistency",
    "VOLUME_ANOMALY": "Volume anomaly",
    "SCHEMA_CONFORMANCE": "Schema drift",
    "MALFORMED_RECORDS": "Malformed records",
    "PARTITION_FRESHNESS": "Partition freshness",
    "DUPLICATE_CHECK": "Duplicate check",
    "DUPLICATE_INGESTION": "Duplicate check",
}

CHECK_UNITS = {
    "NULL_SPIKE": "%",
    "NUMERIC_RANGE": "%",
    "CATEGORICAL_DOMAIN": "%",
    "CARDINALITY_DRIFT": "%",
    "FORMAT_PATTERN": "%",
    "DATE_VALIDITY": "%",
    "REFERENTIAL_INTEGRITY": "%",
    "DISTRIBUTION_DRIFT": "PSI",
    "CROSS_COLUMN_CONSISTENCY": "%",
    "VOLUME_ANOMALY": "%",
    "SCHEMA_CONFORMANCE": "%",
    "MALFORMED_RECORDS": "%",
    "PARTITION_FRESHNESS": "days",
    "DUPLICATE_CHECK": "%",
}

DEFAULT_THRESHOLDS = {
    "NULL_SPIKE": (5, 10),
    "CARDINALITY_DRIFT": (20, 50),
    "NUMERIC_RANGE": (1, 5),
    "DATE_VALIDITY": (1, 5),
    "CATEGORICAL_DOMAIN": (1, 5),
    "FORMAT_PATTERN": (1, 5),
    "DISTRIBUTION_DRIFT": (0.1, 0.25),
    "CROSS_COLUMN_CONSISTENCY": (0.1, 1),
}

DATE_NAME_HINTS = {
    "date", "dt", "day", "time", "ts", "timestamp",
    "start", "end", "created", "updated",
}

_ID_LIKE_RE = re.compile(r"^(id)$|(Id|_id|_ID|_key|_KEY)$")
_FREE_TEXT_RE = re.compile(
    r"(name|title|description|comment|url|image|avatar|screenshot|preview|video|email|firstName|lastName)",
    re.IGNORECASE,
)

COLUMN_CHECK_ORDER = [
    "NULL_SPIKE",
    "NUMERIC_RANGE",
    "CATEGORICAL_DOMAIN",
    "CARDINALITY_DRIFT",
    "FORMAT_PATTERN",
    "DATE_VALIDITY",
    "REFERENTIAL_INTEGRITY",
    "DISTRIBUTION_DRIFT",
    "CROSS_COLUMN_CONSISTENCY",
]

TABLE_CHECK_ORDER = [
    "VOLUME_ANOMALY",
    "SCHEMA_CONFORMANCE",
    "DUPLICATE_CHECK",
    "PARTITION_FRESHNESS",
    "MALFORMED_RECORDS",
]

INTEGER_TYPES = {
    "TINYINT", "SMALLINT", "INT", "INTEGER", "BIGINT", "LONG", "SHORT", "BYTE",
}
DECIMAL_TYPES = {"FLOAT", "DOUBLE", "DECIMAL", "REAL"}
STRING_TYPES = {"STRING", "VARCHAR", "CHAR"}
DATETIME_TYPES = {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ"}
CONTAINER_TYPES = {"STRUCT", "ARRAY", "MAP"}


def canonical_check_name(name: str) -> str:
    raw = str(name or "").strip().upper()
    if not raw:
        return ""
    return ALIASES.get(raw, raw)


def threshold_unit(check_name: str) -> str:
    return CHECK_UNITS.get(canonical_check_name(check_name), "%")


def default_thresholds(check_name: str) -> Tuple[float, float]:
    return DEFAULT_THRESHOLDS.get(canonical_check_name(check_name), (5, 10))


def _ordered_subset(candidates: List[str], allowed_set: set) -> List[str]:
    return [c for c in candidates if c in allowed_set]


def _leaf_name(path: str) -> str:
    parts = [p for p in str(path or "").split(".") if p]
    if not parts:
        return ""
    leaf = parts[-1]
    if leaf == "items" and len(parts) > 1:
        return parts[-2]
    return leaf


def is_system_column(path: str) -> bool:
    leaf = _leaf_name(path).strip().lower()
    if not leaf:
        return False
    if leaf == "__table__":
        return False
    if leaf.startswith("__rule__:"):
        return False
    if leaf in _SYSTEM_COLUMNS_LOWER:
        return True
    if leaf.startswith("__"):
        return True
    if leaf.startswith("_rescued"):
        return True
    return False


def _is_system_column(path: str) -> bool:
    return is_system_column(path)


def _dtype_base(dtype: str) -> str:
    return str(dtype or "").upper().split("<")[0].split("(")[0].strip()


def _is_date_like_leaf(leaf: str) -> bool:
    low = str(leaf or "").strip().lower()
    if not low:
        return False
    if low in DATE_NAME_HINTS:
        return True
    return low.endswith("_date") or low.endswith("_at") or low.endswith("_ts")


def _safe_float(value):
    try:
        if value is None:
            return None
        return float(value)
    except Exception:
        return None


def _safe_int(value):
    try:
        if value is None:
            return None
        return int(value)
    except Exception:
        return None


def _normalize_profile(profile: Optional[Dict]) -> Dict:
    return dict(profile or {})


def _profile_few_values(profile: Dict) -> bool:
    p = _normalize_profile(profile)
    approx_distinct = _safe_int(p.get("approx_distinct"))
    distinct_values = p.get("distinct_values")
    if not isinstance(distinct_values, list):
        distinct_values = []
    cleaned = [str(v).strip() for v in distinct_values if str(v).strip()]
    if not cleaned:
        return False
    return approx_distinct is not None and 1 <= approx_distinct <= 50


def _profile_has_numeric(profile: Dict) -> bool:
    p = _normalize_profile(profile)
    min_value = _safe_float(p.get("min_value"))
    max_value = _safe_float(p.get("max_value"))
    return min_value is not None and max_value is not None


def eligible_column_checks(
    path: str,
    dtype: str,
    is_in_array: bool = False,
    profile: Optional[Dict] = None,
    selected_date_col: Optional[str] = None,
) -> Tuple[List[str], List[str], str]:
    if str(path or "").startswith("__rule__:"):
        allowed = ["CROSS_COLUMN_CONSISTENCY"]
        defaults = ["CROSS_COLUMN_CONSISTENCY"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), ""
    if _is_system_column(path):
        return [], [], "System column - not checked"

    leaf = _leaf_name(path)
    base = _dtype_base(dtype)
    note = "Measured per array element; empty arrays count as null" if is_in_array else ""
    few_values = _profile_few_values(profile or {})
    is_selected_date_col = (
        str(path or "").strip().lower() == str(selected_date_col or "").strip().lower()
        and str(selected_date_col or "").strip() != ""
    )
    is_id_like = bool(_ID_LIKE_RE.search(leaf))

    if base in CONTAINER_TYPES:
        allowed = ["NULL_SPIKE"]
        defaults = ["NULL_SPIKE"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    if is_id_like and (base in STRING_TYPES or base in INTEGER_TYPES):
        allowed = ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY"]
        defaults = ["NULL_SPIKE", "CARDINALITY_DRIFT"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    if base in STRING_TYPES:
        if _is_date_like_leaf(leaf) or is_selected_date_col:
            allowed = ["NULL_SPIKE", "DATE_VALIDITY", "CARDINALITY_DRIFT", "FORMAT_PATTERN"]
            defaults = ["NULL_SPIKE"]
        elif _FREE_TEXT_RE.search(leaf):
            allowed = ["NULL_SPIKE", "FORMAT_PATTERN", "CARDINALITY_DRIFT"]
            defaults = ["NULL_SPIKE"]
        elif few_values:
            allowed = ["NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT", "FORMAT_PATTERN"]
            defaults = ["NULL_SPIKE", "CATEGORICAL_DOMAIN"]
        else:
            allowed = ["NULL_SPIKE", "CARDINALITY_DRIFT", "FORMAT_PATTERN"]
            defaults = ["NULL_SPIKE", "CARDINALITY_DRIFT"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    if base in INTEGER_TYPES:
        allowed = ["NULL_SPIKE", "NUMERIC_RANGE", "CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"]
        defaults = ["NULL_SPIKE", "NUMERIC_RANGE"]
        if few_values:
            allowed.append("CATEGORICAL_DOMAIN")
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    if base in DECIMAL_TYPES:
        allowed = ["NULL_SPIKE", "NUMERIC_RANGE", "CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"]
        defaults = ["NULL_SPIKE", "NUMERIC_RANGE"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    if base == "BOOLEAN":
        allowed = ["NULL_SPIKE", "CARDINALITY_DRIFT", "CATEGORICAL_DOMAIN"]
        defaults = ["NULL_SPIKE"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    if base in DATETIME_TYPES:
        allowed = ["NULL_SPIKE", "DATE_VALIDITY", "CARDINALITY_DRIFT"]
        defaults = ["NULL_SPIKE"]
        return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

    allowed = ["NULL_SPIKE"]
    defaults = ["NULL_SPIKE"]
    return _ordered_subset(allowed, IMPLEMENTED_COLUMN_CHECKS), _ordered_subset(defaults, IMPLEMENTED_COLUMN_CHECKS), note

