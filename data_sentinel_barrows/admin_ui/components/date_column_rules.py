# components/date_column_rules.py
#
# Fast, deterministic suggestion for the "Date Column" of the onboarding wizard.
# Needs only the table name and its schema (one DESCRIBE TABLE), no data scan and
# no LLM, so the suggestion appears instantly. The slower profiling + LLM analysis
# in components/date_column_advisor.py stays available behind the "Deep analyse"
# button.
#
# Order of decision:
#   1. TEAM RULES (DATE_COLUMN_RULES): known tables of this platform. Edit the
#      list below to add a table family; the first matching rule whose column
#      exists in the table wins.
#   2. HEURISTIC: rank the date-like columns of the schema (type, name hints).
#   3. NONE: nothing date-like found -> user can pick any column or "no date".
#
# Pure Python (no Dash / Spark imports) so it is unit-testable.

import re

# (rule name, regex on the TABLE NAME, date column, reason shown to the user)
# Source: Vasu - "_start_at for campaign and placement, date for measurement".
DATE_COLUMN_RULES = [
    (
        "barrows-bronze-campaign-placement",
        r"^bronze_barrows_(campaign|placement)$",
        "__START_AT",
        "Team rule: campaign and placement tables are versioned (SCD2); "
        "__START_AT is when each version landed.",
    ),
    (
        "barrows-bronze-measurement",
        r"^bronze_barrows_measurement$",
        "date",
        "Team rule: measurement tables are partitioned by their business 'date' column.",
    ),
    (
        "barrows-silver-gold-measurement",
        r"^(silver|gold)_barrows_measurement$",
        "measurement_date",
        "Business date of each measurement row (silver/gold measurement tables).",
    ),
]

SYSTEM_DATE_COLUMNS = {"__start_at", "__end_at", "_commit_timestamp"}
DATE_TYPES = {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ", "DATETIME"}
STRING_TYPES = {"STRING", "VARCHAR", "CHAR"}
COMPLEX_BASES = {"MAP", "STRUCT", "ARRAY", "VARIANT", "OBJECT"}

_DATE_NAME_RE = re.compile(
    r"(date|time|timestamp|created|updated|modified|_at$|_dt$|^start$|^end$|^start_|^end_)",
    re.IGNORECASE,
)

# Best-first preference when ranking by name (earlier = better).
_NAME_PRIORITY = [
    "business_date", "measurement_date", "transaction_date", "event_date", "report_date",
    "load_date", "partition_date", "record_date", "file_date", "run_date",
    "start_date", "created_date", "created_at", "created", "updated_at", "updated",
    "modified_date", "__start_at", "_commit_timestamp",
]


def _base(dtype: str) -> str:
    return (dtype or "").upper().split("<")[0].split("(")[0].strip()


def _is_date_like(name: str, dtype: str) -> bool:
    base = _base(dtype)
    if base in DATE_TYPES:
        return True
    return base in STRING_TYPES and bool(_DATE_NAME_RE.search(name or ""))


def _rank(name: str, dtype: str) -> float:
    low = (name or "").lower()
    score = 0.0
    if _base(dtype) in DATE_TYPES:
        score += 3.0
    if _DATE_NAME_RE.search(low):
        score += 2.0
    if low in _NAME_PRIORITY:
        score += 2.0 + (len(_NAME_PRIORITY) - _NAME_PRIORITY.index(low)) / len(_NAME_PRIORITY)
    if low == "__end_at":
        score -= 4.0          # mostly NULL by design
    return score


def _why(name: str, dtype: str) -> str:
    low = (name or "").lower()
    base = _base(dtype)
    if low == "__start_at":
        return "arrival timestamp of each row version (SCD2)"
    if low == "__end_at":
        return "version end; NULL for current rows, not a good business date"
    if low == "_commit_timestamp":
        return "CDC commit time, not a business date"
    if base in DATE_TYPES:
        return f"{base.lower()} column"
    return "text column with a date-like name; parsed as a date"


def suggest_date_column(table_name: str, columns: list) -> dict:
    """
    columns: [{"name": str, "dtype": str}, ...] from DESCRIBE TABLE.
    Returns a dict compatible with the wizard's date-analysis store:
      recommended_column, recommended_source ('rule'|'heuristic'|'none'), explanation,
      candidates=[{name, dtype, why, recommended}], other_columns=[{name, dtype}],
      is_scd2, use_current_versions_only, suggested_validation_lag_days, fast=True
    """
    cols = [
        {"name": c["name"], "dtype": c.get("dtype", "")}
        for c in (columns or [])
        if c.get("name") and _base(c.get("dtype", "")) not in COMPLEX_BASES
    ]
    by_lower = {c["name"].lower(): c for c in cols}
    lower_names = set(by_lower)
    is_scd2 = "__start_at" in lower_names and "__end_at" in lower_names

    recommended, source, explanation = None, "none", ""
    for rule_name, pattern, column, reason in DATE_COLUMN_RULES:
        if re.match(pattern, table_name or "", re.IGNORECASE) and column.lower() in by_lower:
            recommended = by_lower[column.lower()]["name"]
            source, explanation = "rule", reason
            break

    likely = [c for c in cols if _is_date_like(c["name"], c["dtype"])]
    likely.sort(key=lambda c: (-_rank(c["name"], c["dtype"]), c["name"]))

    if recommended is None and likely:
        recommended = likely[0]["name"]
        source = "heuristic"
        explanation = (
            f"Best date-like column by type and name ({_why(likely[0]['name'], likely[0]['dtype'])}). "
            "No team rule exists for this table."
        )

    candidates = [
        {"name": c["name"], "dtype": c["dtype"], "why": _why(c["name"], c["dtype"]),
         "recommended": c["name"] == recommended}
        for c in likely
    ]
    if recommended and recommended not in {c["name"] for c in candidates}:
        rec_col = by_lower[recommended.lower()]
        candidates.insert(0, {"name": rec_col["name"], "dtype": rec_col["dtype"],
                              "why": explanation, "recommended": True})
    listed = {c["name"] for c in candidates}
    other = [c for c in cols if c["name"] not in listed]

    return {
        "fast": True,
        "recommended_column": recommended,
        "recommended_source": source,
        "explanation": explanation,
        "candidates": candidates,
        "other_columns": other,
        "is_scd2": is_scd2,
        "use_current_versions_only": bool(is_scd2 and (recommended or "").lower() != "__start_at"),
        "suggested_validation_lag_days": 1,
    }
