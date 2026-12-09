import re
from itertools import product
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

try:
    import pandas as pd
except Exception:  # pragma: no cover
    pd = None


OPERATORS: Dict[str, str] = {
    "is less than or equal to": "<=",
    "is less than": "<",
    "is equal to": "=",
    "is not equal to": "<>",
    "is greater than or equal to": ">=",
    "is greater than": ">",
}

OPERATOR_LABEL_BY_SQL: Dict[str, str] = {sql: label for label, sql in OPERATORS.items()}

RULE_LIBRARY: List[Dict[str, Any]] = [
    {
        "label_template": "{a} is on or before {b}",
        "kind": "DATE",
        "left_names": ["start", "start_date", "begin", "valid_from", "effective_from", "from_date"],
        "right_names": ["end", "end_date", "finish", "valid_to", "effective_to", "to_date"],
        "operator": "<=",
    },
    {
        "label_template": "{a} is on or before {b}",
        "kind": "DATE",
        "left_names": ["created", "created_at", "created_date", "create_time"],
        "right_names": ["updated", "updated_at", "modified", "modified_at", "last_modified", "update_time"],
        "operator": "<=",
    },
    {
        "label_template": "{a} is not more than {b}",
        "kind": "NUMBER",
        "left_names": ["reach", "unique_users", "unique_visitors"],
        "right_names": ["impressions", "views"],
        "operator": "<=",
    },
    {
        "label_template": "{a} is not more than {b}",
        "kind": "NUMBER",
        "left_names": ["clicks"],
        "right_names": ["impressions"],
        "operator": "<=",
    },
    {
        "label_template": "{a} is not more than {b}",
        "kind": "NUMBER",
        "left_names": ["conversions"],
        "right_names": ["clicks"],
        "operator": "<=",
    },
    {
        "label_template": "{a} is not more than {b}",
        "kind": "NUMBER",
        "left_names": ["selected"],
        "right_names": ["requested"],
        "operator": "<=",
    },
    {
        "label_template": "{a} is not more than {b}",
        "kind": "NUMBER",
        "left_names": ["min_X"],
        "right_names": ["max_X"],
        "operator": "<=",
    },
]

SYSTEM_COLUMNS = {"__start_at", "__end_at", "_rescued_data"}
FORBIDDEN_SQL_WORDS = {
    "select",
    "insert",
    "update",
    "delete",
    "merge",
    "drop",
    "create",
    "alter",
    "grant",
    "revoke",
    "call",
    "exec",
    "union",
    "join",
    "from",
}
KNOWN_SQL_FUNCTIONS = {
    "abs",
    "cast",
    "coalesce",
    "date_add",
    "date_sub",
    "datediff",
    "greatest",
    "least",
    "if",
    "ifnull",
    "isnull",
    "nvl",
    "round",
    "substr",
    "substring",
    "to_date",
    "to_timestamp",
    "try_cast",
    "try_to_timestamp",
    "upper",
    "lower",
}
SQL_KEYWORDS = {
    "and",
    "or",
    "not",
    "is",
    "null",
    "true",
    "false",
    "case",
    "when",
    "then",
    "else",
    "end",
}


def normalize_name(name: str) -> str:
    text = str(name or "").strip()
    if not text:
        return ""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text)
    text = text.replace("-", "_").replace(" ", "_")
    text = re.sub(r"_+", "_", text)
    parts = []
    for raw in text.split("."):
        part = re.sub(r"[^a-zA-Z0-9_]", "", raw).strip("_").lower()
        if part:
            parts.append(part)
    return ".".join(parts)


def make_rule_key(label: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", str(label or "").strip().lower()).strip("_")
    return cleaned[:60]


def operator_sql_from_label(label: str) -> Optional[str]:
    return OPERATORS.get(str(label or "").strip().lower())


def operator_label_from_sql(sql_op: str) -> str:
    return OPERATOR_LABEL_BY_SQL.get(str(sql_op or "").strip(), "is less than or equal to")


def _column_leaf(col_name: str) -> str:
    normalized = normalize_name(col_name)
    if not normalized:
        return ""
    return normalized.split(".")[-1]


def _column_group(col_name: str) -> str:
    normalized = normalize_name(col_name)
    if "." not in normalized:
        return ""
    return ".".join(normalized.split(".")[:-1])


def _is_array_path(col_name: str) -> bool:
    normalized = normalize_name(col_name)
    return ".items." in normalized or normalized.endswith(".items")


def _is_system_column(col_name: str) -> bool:
    norm = normalize_name(col_name)
    if norm in SYSTEM_COLUMNS:
        return True
    return norm.lstrip("_") in {"start_at", "end_at", "rescued_data"}


def _is_id_like(col_name: str) -> bool:
    leaf = _column_leaf(col_name)
    return bool(leaf == "id" or leaf.endswith("id") or leaf.endswith("_id") or leaf.endswith("key"))


def _is_numeric_dtype(dtype: str) -> bool:
    base = str(dtype or "").upper().split("(")[0].split("<")[0].strip()
    return base in {
        "TINYINT",
        "SMALLINT",
        "INT",
        "INTEGER",
        "BIGINT",
        "FLOAT",
        "DOUBLE",
        "DECIMAL",
        "NUMERIC",
        "REAL",
        "LONG",
    }


def _is_date_base_dtype(dtype: str) -> bool:
    base = str(dtype or "").upper().split("(")[0].split("<")[0].strip()
    return base in {"DATE", "TIMESTAMP", "TIMESTAMP_NTZ", "TIMESTAMP_LTZ"}


def _is_string_dtype(dtype: str) -> bool:
    base = str(dtype or "").upper().split("(")[0].split("<")[0].strip()
    return base in {"STRING", "VARCHAR", "CHAR", "TEXT"}


def _is_array_dtype(dtype: str) -> bool:
    return str(dtype or "").upper().strip().startswith("ARRAY")


def _date_like_ratio(values: Sequence[Any]) -> float:
    if pd is None:
        return 0.0
    cleaned = [v for v in values if v is not None and str(v).strip() != ""]
    if not cleaned:
        return 0.0
    series = pd.to_datetime(cleaned, errors="coerce", utc=False)
    return float(series.notna().mean())


def _column_kind(dtype: str, sample_values: Sequence[Any]) -> Optional[str]:
    if _is_numeric_dtype(dtype):
        return "NUMBER"
    if _is_date_base_dtype(dtype):
        return "DATE"
    if _is_string_dtype(dtype) and _date_like_ratio(sample_values) >= 0.8:
        return "DATE"
    return None


def _matches_token(leaf_name: str, token: str) -> bool:
    leaf = normalize_name(leaf_name)
    tok = normalize_name(token)
    if not leaf or not tok:
        return False
    if leaf == tok:
        return True
    if leaf.startswith(tok + "_"):
        return True
    if leaf.endswith("_" + tok):
        return True
    return False


def _min_max_stem(leaf_name: str, expected_prefix: str) -> Optional[str]:
    leaf = normalize_name(leaf_name)
    marker = expected_prefix.lower() + "_"
    if leaf.startswith(marker) and len(leaf) > len(marker):
        return leaf[len(marker):]
    marker_tail = "_" + expected_prefix.lower()
    if leaf.endswith(marker_tail) and len(leaf) > len(marker_tail):
        return leaf[: -len(marker_tail)]
    return None


def _quote_column_path(col_name: str) -> str:
    return ".".join(f"`{part}`" for part in str(col_name or "").split(".") if part)


def _date_expr_for_column(col_name: str, dtype: str, kind: str) -> str:
    quoted = _quote_column_path(col_name)
    if kind == "DATE" and _is_string_dtype(dtype):
        return f"try_to_timestamp({quoted})"
    return quoted


def _coerce_series(values: Sequence[Any], kind: str):
    if pd is None:
        return list(values)
    series = pd.Series(values)
    if kind == "DATE":
        return pd.to_datetime(series, errors="coerce", utc=False)
    if kind == "NUMBER":
        return pd.to_numeric(series, errors="coerce")
    return series


def _evaluate_pass_rate(
    sample_df,
    left_name: str,
    right_name: str,
    operator_sql: str,
    kind: str,
) -> Tuple[int, float]:
    if sample_df is None or pd is None:
        return 0, 0.0
    if left_name not in sample_df.columns or right_name not in sample_df.columns:
        return 0, 0.0

    left = _coerce_series(sample_df[left_name], kind)
    right = _coerce_series(sample_df[right_name], kind)
    valid = left.notna() & right.notna()
    valid_count = int(valid.sum())
    if valid_count <= 0:
        return 0, 0.0
    if operator_sql == "<=":
        passed = (left <= right) & valid
    elif operator_sql == "<":
        passed = (left < right) & valid
    elif operator_sql == "=":
        passed = (left == right) & valid
    elif operator_sql == "<>":
        passed = (left != right) & valid
    elif operator_sql == ">=":
        passed = (left >= right) & valid
    elif operator_sql == ">":
        passed = (left > right) & valid
    else:
        return 0, 0.0
    pass_count = int(passed.sum())
    return valid_count, round((pass_count / valid_count) * 100.0, 4)


def _collect_schema_rows(schema: Any) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    if isinstance(schema, dict):
        for name, dtype in schema.items():
            rows.append({"name": str(name), "dtype": str(dtype or "STRING")})
        return rows
    if isinstance(schema, list):
        for item in schema:
            if isinstance(item, dict):
                name = str(item.get("name") or item.get("column_name") or "")
                dtype = str(item.get("dtype") or item.get("data_type") or "STRING")
                if name:
                    rows.append({"name": name, "dtype": dtype})
    return rows


def suggest_rules(
    table_fqn: str,
    schema: Any,
    profile_sample_df,
) -> List[Dict[str, Any]]:
    schema_rows = _collect_schema_rows(schema)
    if not schema_rows:
        return []

    sample_df = profile_sample_df if pd is not None and hasattr(profile_sample_df, "columns") else None
    column_info: Dict[str, Dict[str, Any]] = {}
    for row in schema_rows:
        name = str(row.get("name") or "").strip()
        dtype = str(row.get("dtype") or "STRING")
        if not name or _is_system_column(name) or _is_id_like(name) or _is_array_path(name) or _is_array_dtype(dtype):
            continue
        sample_values = []
        if sample_df is not None and name in sample_df.columns:
            sample_values = list(sample_df[name].head(200))
        kind = _column_kind(dtype, sample_values)
        if kind not in {"DATE", "NUMBER"}:
            continue
        column_info[name] = {
            "name": name,
            "dtype": dtype,
            "kind": kind,
            "leaf": _column_leaf(name),
            "group": _column_group(name),
        }

    if not column_info:
        return []

    names = list(column_info.keys())
    suggestions: List[Dict[str, Any]] = []
    seen_keys = set()

    for template in RULE_LIBRARY:
        expected_kind = template.get("kind")
        operator_sql = str(template.get("operator") or "<=")
        left_tokens = [normalize_name(t) for t in (template.get("left_names") or [])]
        right_tokens = [normalize_name(t) for t in (template.get("right_names") or [])]
        for left_name, right_name in product(names, names):
            if left_name == right_name:
                continue
            left = column_info[left_name]
            right = column_info[right_name]
            if left["kind"] != expected_kind or right["kind"] != expected_kind:
                continue
            left_group = left.get("group") or ""
            right_group = right.get("group") or ""
            if left_group != right_group:
                continue

            match = False
            if "min_x" in left_tokens and "max_x" in right_tokens:
                left_stem = _min_max_stem(left["leaf"], "min")
                right_stem = _min_max_stem(right["leaf"], "max")
                match = bool(left_stem and right_stem and left_stem == right_stem)
            else:
                match_left = any(_matches_token(left["leaf"], tok) for tok in left_tokens)
                match_right = any(_matches_token(right["leaf"], tok) for tok in right_tokens)
                match = bool(match_left and match_right)
            if not match:
                continue

            sql_left = _date_expr_for_column(left_name, left["dtype"], expected_kind)
            sql_right = _date_expr_for_column(right_name, right["dtype"], expected_kind)
            rule_sql = f"{sql_left} {operator_sql} {sql_right}"
            rule_label = str(template.get("label_template") or "{a} <= {b}").format(a=left_name, b=right_name)
            rule_key = make_rule_key(rule_label)
            if not rule_key or rule_key in seen_keys:
                continue

            sample_rows, sample_pass_pct = _evaluate_pass_rate(
                sample_df,
                left_name=left_name,
                right_name=right_name,
                operator_sql=operator_sql,
                kind=expected_kind,
            )
            if sample_rows < 20 or sample_pass_pct < 99.0:
                continue

            seen_keys.add(rule_key)
            suggestions.append(
                {
                    "rule_label": rule_label,
                    "rule_key": rule_key,
                    "rule": rule_sql,
                    "columns": [left_name, right_name],
                    "left": left_name,
                    "operator": operator_sql,
                    "right": right_name,
                    "mode": "builder",
                    "sample_rows": sample_rows,
                    "sample_pass_pct": sample_pass_pct,
                    "source": "suggested",
                    "table_fqn": table_fqn,
                }
            )

    suggestions.sort(key=lambda item: str(item.get("rule_label") or "").lower())
    return suggestions


def _extract_backticked_identifiers(expr: str) -> Tuple[str, List[str]]:
    matches = re.findall(r"`[^`]+`(?:\s*\.\s*`[^`]+`)*", expr)
    identifiers = []
    for match in matches:
        parts = re.findall(r"`([^`]+)`", match)
        plain = ".".join(parts)
        if plain:
            identifiers.append(plain)
    stripped = expr
    for match in matches:
        stripped = stripped.replace(match, " ")
    return stripped, identifiers


def validate_rule(
    sql: str,
    table_columns: Any,
    fqn: str,
    explain_query_fn: Optional[Callable[[str], Any]] = None,
) -> Tuple[bool, str]:
    rule = str(sql or "").strip()
    if not rule:
        return False, "Rule condition is empty."

    lowered = rule.lower()
    if ";" in rule or "--" in rule or "/*" in rule:
        return False, "Rule condition contains unsafe characters."

    for word in FORBIDDEN_SQL_WORDS:
        if re.search(rf"\b{re.escape(word)}\b", lowered):
            return False, f"Rule condition cannot include '{word}'."

    allowed_columns = set()
    if isinstance(table_columns, dict):
        allowed_columns = {str(k) for k in table_columns.keys()}
    elif isinstance(table_columns, (list, tuple, set)):
        allowed_columns = {str(v) for v in table_columns}
    allowed_columns_norm = {normalize_name(c): c for c in allowed_columns}

    stripped, backticked = _extract_backticked_identifiers(rule)
    for identifier in backticked:
        if normalize_name(identifier) not in allowed_columns_norm:
            return False, f"Unknown column in rule: {identifier}"

    plain_tokens = re.findall(r"\b[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*\b", stripped)
    for token in plain_tokens:
        lowered_token = token.lower()
        if lowered_token in SQL_KEYWORDS or lowered_token in KNOWN_SQL_FUNCTIONS:
            continue
        if normalize_name(token) in allowed_columns_norm:
            continue
        if re.match(r"^\d+$", token):
            continue
        return False, f"Unknown column in rule: {token}"

    explain_sql = f"EXPLAIN SELECT count_if(NOT ({rule})) FROM {fqn}"
    runner = explain_query_fn
    if runner is None:
        try:
            from db.connection import execute_query  # type: ignore
            runner = execute_query
        except Exception:
            runner = None
    if runner is not None:
        try:
            runner(explain_sql)
        except Exception as exc:
            return False, f"Rule condition is not valid SQL: {exc}"

    return True, ""
