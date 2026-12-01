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
# After a column is chosen, ONE aggregate query (about a second) justifies it: how many
# rows fall on how many different days. No LLM anywhere.
#
# Pure Python (no Dash / Spark imports) so it is unit-testable.

import re

# (rule name, regex on the TABLE NAME, date column, reason shown to the user)
# The reason is what the user reads under the column, so it says why the column works.
# Measurement rows keep arriving days or weeks after their 'date' (median 3 days, up to
# 92), while __START_AT (arrival time) is never more than 1 day late in any of the three
# bronze tables, so a day is complete once its load has landed.
DATE_COLUMN_RULES = [
    (
        "barrows-bronze-campaign-placement",
        r"^bronze_barrows_(campaign|placement)$",
        "__START_AT",
        "Each row is stamped with the time it arrived, and it has never arrived more than a day "
        "late, so each day's data is complete after the next morning's load.",
    ),
    (
        "barrows-bronze-measurement",
        r"^bronze_barrows_measurement$",
        "__START_AT",
        "Rows are added days or weeks after their 'date', so 'date' would never be complete. "
        "The arrival time is, so every day can be checked once its load has landed.",
    ),
    (
        "barrows-silver-gold-measurement",
        r"^(silver|gold)_barrows_measurement$",
        "measurement_date",
        "The business date of each measurement row.",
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
            f"Best date column found in this table ({_why(likely[0]['name'], likely[0]['dtype'])})."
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


# ── Justification for the chosen column ────────────────────────────────────

MIN_ROWS_PER_DAY = 5       # a day with fewer rows is too thin to judge
MIN_DISTINCT_DAYS = 7      # fewer different days cannot give a baseline
MIN_VALID_RATIO = 0.90     # share of rows whose value parses as a date


def build_date_stats_sql(quoted_fqn: str, column: str, current_versions_only: bool = False) -> str:
    """One aggregate query. `column` must already be checked against the table's
    candidate list; it is still backtick-quoted here."""
    col = "`" + str(column).replace("`", "``") + "`"
    where = " WHERE `__END_AT` IS NULL" if current_versions_only else ""
    return (
        f"SELECT count(*) AS total_rows, "
        f"count(try_cast({col} AS DATE)) AS valid_dates, "
        f"count(DISTINCT try_cast({col} AS DATE)) AS days, "
        f"cast(min(try_cast({col} AS DATE)) AS string) AS first_day, "
        f"cast(max(try_cast({col} AS DATE)) AS string) AS last_day "
        f"FROM {quoted_fqn}{where}"
    )


def evaluate_date_column(column: str, stats: dict) -> dict:
    """Turn the aggregate row into a verdict a user can read at a glance."""
    stats = stats or {}
    total = int(stats.get("total_rows") or 0)
    valid = int(stats.get("valid_dates") or 0)
    days = int(stats.get("days") or 0)
    first_day, last_day = stats.get("first_day"), stats.get("last_day")
    avg = valid / days if days else 0.0
    ratio = valid / total if total else 0.0

    warnings = []
    if total == 0:
        warnings.append("The table has no rows.")
    elif ratio < MIN_VALID_RATIO:
        warnings.append(f"Only {ratio * 100:.0f}% of rows hold a valid date in this column.")
    if days and days < MIN_DISTINCT_DAYS:
        warnings.append(
            f"Only {days} different days - too few for a reliable baseline "
            f"(aim for at least {MIN_DISTINCT_DAYS}).")
    if days and avg < MIN_ROWS_PER_DAY:
        warnings.append(
            f"About {avg:.1f} rows per day is below {MIN_ROWS_PER_DAY}; "
            "daily rates and ranges will be unreliable.")
    if str(column).lower() == "__end_at":
        warnings.append("__END_AT is NULL for current rows, so it rarely works as a business date.")

    ok = not warnings
    return {
        "ok": ok,
        "headline": f"{column} splits the data into days" if ok
                    else f"{column} may not be a good date column",
        "detail": (f"{valid:,} rows fall on {days} different days "
                   f"(about {avg:.1f} rows per day)." if days else "No valid dates found."),
        "range": f"Dates run from {first_day} to {last_day}." if first_day and last_day else "",
        "warnings": warnings,
        "rows_per_day": round(avg, 1),
        "days": days,
    }
