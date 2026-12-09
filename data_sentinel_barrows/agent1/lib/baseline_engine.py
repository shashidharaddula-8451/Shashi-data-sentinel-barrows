from __future__ import annotations

import calendar
import json
import logging
import re
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional, Sequence, Tuple

from agent1.lib.dq_constants import RESCUED_METADATA_KEYS
try:
    from common.check_catalog import canonical_check_name
except Exception:  # pragma: no cover - fallback for isolated runtime contexts
    def canonical_check_name(name: str) -> str:
        raw = str(name or "").strip().upper()
        if raw == "SCHEMA_DRIFT":
            return "SCHEMA_CONFORMANCE"
        return raw

try:
    from pyspark.sql import functions as F
    from pyspark.sql.types import (
        ArrayType,
        BooleanType,
        DateType,
        DoubleType,
        IntegerType,
        StringType,
        StructField,
        StructType,
        TimestampType,
    )
except Exception:  # pragma: no cover - allows importing pure window logic in local tests
    F = None
    ArrayType = object
    StructType = object
    StructField = object
    StringType = object
    DateType = object
    TimestampType = object
    DoubleType = object
    IntegerType = object
    BooleanType = object


logger = logging.getLogger(__name__)

ANCHOR_DAYS = (1, 15)
SETTLE_LAG_DAYS: Dict[str, int] = {}
MIN_SAMPLE_DAYS = 7
COMPUTED_BY = "agent1_baseline_engine"
COMPUTED_BY_CUSTOM = "agent1_baseline_engine_custom"
COMPUTED_BY_FULL_HISTORY = "agent1_baseline_engine_full_history"

WINDOW_ROLLING = "ROLLING"
WINDOW_FULL_HISTORY = "FULL_HISTORY"

ARRAY_ELEMENT = "items"
SCD_END_COL = "__END_AT"
ARRIVAL_COL = "__START_AT"
IST_ZONE = ZoneInfo("Asia/Kolkata")


def _ensure_spark_imports() -> None:
    if F is None:
        raise RuntimeError("pyspark is required for baseline execution")


def malformed_expr(column_name: str, ignore_keys: Sequence[str]):
    _ensure_spark_imports()
    keys_sql = ",".join(f"'{str(k)}'" for k in (ignore_keys or [])) or "''"
    safe_col = str(column_name or "_rescued_data").replace("`", "``")
    return (
        F.col(column_name).isNotNull()
        & F.expr(
            "coalesce(size(array_except(json_object_keys(`"
            f"{safe_col}`), array({keys_sql}))), 1) > 0"
        )
    )


def _baseline_schema():
    _ensure_spark_imports()
    return StructType([
        StructField("baseline_id", StringType(), False),
        StructField("fully_qualified_name", StringType(), False),
        StructField("column_name", StringType(), True),
        StructField("check_type", StringType(), False),
        StructField("metric_name", StringType(), False),
        StructField("baseline_date", DateType(), False),
        StructField("baseline_window_days", IntegerType(), False),
        StructField("baseline_window_start", DateType(), True),
        StructField("baseline_window_end", DateType(), True),
        StructField("baseline_mode", StringType(), True),
        StructField("expected_value", DoubleType(), True),
        StructField("mean_value", DoubleType(), True),
        StructField("stddev_value", DoubleType(), True),
        StructField("min_value", DoubleType(), True),
        StructField("max_value", DoubleType(), True),
        StructField("p25_value", DoubleType(), True),
        StructField("p50_value", DoubleType(), True),
        StructField("p75_value", DoubleType(), True),
        StructField("p95_value", DoubleType(), True),
        StructField("sample_count", IntegerType(), False),
        StructField("is_sufficient_data", BooleanType(), False),
        StructField("baseline_status", StringType(), False),
        StructField("baseline_detail", StringType(), True),
        StructField("computed_timestamp", TimestampType(), False),
        StructField("computed_by", StringType(), False),
    ])


def _as_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str) and value.strip():
        return date.fromisoformat(value.strip()[:10])
    raise ValueError(f"Cannot coerce to date: {value!r}")


def _safe_float(value: Any) -> Optional[float]:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _normalize_nested_path(path: str) -> str:
    p = (path or "").replace("[]", f".{ARRAY_ELEMENT}")
    while ".." in p:
        p = p.replace("..", ".")
    return p.strip(".")


def _is_nested_path(column_name: str) -> bool:
    return "." in (column_name or "") or "[]" in (column_name or "")


def _month_bounds_for_previous_month(anchor: date) -> Tuple[date, date]:
    first_of_current = anchor.replace(day=1)
    prev_last = first_of_current - timedelta(days=1)
    prev_first = prev_last.replace(day=1)
    return prev_first, prev_last


def anchor_for(value: Any) -> date:
    d = _as_date(value)
    if d.day >= 15:
        return date(d.year, d.month, 15)
    return date(d.year, d.month, 1)


def _subtract_one_month_same_day(d: date) -> date:
    year = d.year
    month = d.month - 1
    if month == 0:
        month = 12
        year -= 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, last_day))


def window_for(anchor: Any, fqn: Optional[str] = None) -> Tuple[date, date]:
    anchor_dt = _as_date(anchor)
    start_dt = _subtract_one_month_same_day(anchor_dt)
    settle_lag = int(SETTLE_LAG_DAYS.get(str(fqn or ""), 0))
    end_dt = anchor_dt - timedelta(days=1 + settle_lag)
    return start_dt, end_dt


def anchors_between(start: Any, end: Any) -> List[date]:
    start_dt = _as_date(start)
    end_dt = _as_date(end)
    if start_dt > end_dt:
        return []

    month_cursor = date(start_dt.year, start_dt.month, 1)
    anchors: List[date] = []
    while month_cursor <= end_dt:
        for day in ANCHOR_DAYS:
            anchor_dt = date(month_cursor.year, month_cursor.month, day)
            if start_dt <= anchor_dt <= end_dt:
                anchors.append(anchor_dt)
        if month_cursor.month == 12:
            month_cursor = date(month_cursor.year + 1, 1, 1)
        else:
            month_cursor = date(month_cursor.year, month_cursor.month + 1, 1)
    return anchors


def get_baseline_window(mode: str, registration_date: date, run_date: date) -> Tuple[date, date]:
    mode_u = (mode or "").upper()
    reg_dt = _as_date(registration_date)
    run_dt = _as_date(run_date)
    if mode_u == "INITIAL":
        return window_for(anchor_for(reg_dt))
    if mode_u == "MONTHLY":
        return window_for(anchor_for(run_dt))
    raise ValueError(f"Unsupported mode: {mode_u}")


def load_active_tables(spark, table_registry: str, fqn: Optional[str] = None) -> List[Dict[str, Any]]:
    _ensure_spark_imports()
    df = spark.table(table_registry).filter(F.col("is_active") == True)
    if fqn:
        fqn_norm = fqn.strip().lower()
        df = df.filter(F.lower(F.trim(F.col("fully_qualified_name"))) == fqn_norm)
    return [row.asDict() for row in df.collect()]


def load_active_columns(spark, column_registry: str, fqn: str) -> List[str]:
    _ensure_spark_imports()
    rows = (
        spark.table(column_registry)
        .filter(
            (F.col("fully_qualified_name") == fqn)
            & (F.col("is_active") == True)
        )
        .collect()
    )
    return [r["column_name"] for r in rows]


def load_column_validations(spark, column_validation_registry: str, fqn: str) -> Dict[str, set]:
    configs = load_column_validation_configs(spark, column_validation_registry, fqn)
    return {col_name: set(checks.keys()) for col_name, checks in configs.items()}


def load_column_validation_configs(
    spark,
    column_validation_registry: str,
    fqn: str,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    _ensure_spark_imports()
    rows = (
        spark.table(column_validation_registry)
        .filter(
            (F.col("fully_qualified_name") == fqn)
            & (F.col("is_active") == True)
        )
        .collect()
    )
    result: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for row in rows:
        cname = row["column_name"]
        check_name = canonical_check_name(row["validation_name"])
        custom_parameters = row["custom_parameters"]
        parsed_params = {}
        if custom_parameters:
            try:
                candidate = json.loads(str(custom_parameters))
                if isinstance(candidate, dict):
                    parsed_params = candidate
            except Exception:
                parsed_params = {}
        result.setdefault(cname, {})[check_name] = {
            "warning_threshold": row["warning_threshold"],
            "critical_threshold": row["critical_threshold"],
            "threshold_unit": row["threshold_unit"],
            "custom_parameters": parsed_params,
        }
    return result


def load_table_validations(spark, table_validation_registry: str, fqn: str) -> set:
    _ensure_spark_imports()
    rows = (
        spark.table(table_validation_registry)
        .filter(
            (F.col("fully_qualified_name") == fqn)
            & (F.col("is_active") == True)
        )
        .collect()
    )
    return {canonical_check_name(r["validation_name"]) for r in rows}


def biz_date_expr(col_name: str):
    _ensure_spark_imports()
    return F.coalesce(
        F.to_date(F.expr(f"try_to_timestamp(`{col_name}`)")),
        F.expr(f"try_to_date(`{col_name}`)"),
    )


def load_scoped_table(spark, fqn: str, business_date_col: str = ""):
    _ensure_spark_imports()
    df = spark.table(fqn)
    if SCD_END_COL in df.columns and business_date_col != ARRIVAL_COL:
        df = df.filter(F.col(SCD_END_COL).isNull())
    return df


def resolve_nested_column(df, column_name: str):
    _ensure_spark_imports()
    if not column_name:
        return df, None
    if column_name in df.columns:
        return df, column_name
    if not _is_nested_path(column_name):
        return df, None

    segs = _normalize_nested_path(column_name).split(".")
    root = segs[0]
    if root not in df.columns:
        return df, None

    cur = F.col(f"`{root}`")
    dtype = df.schema[root].dataType
    explode_idx = 0

    for seg in segs[1:]:
        if isinstance(dtype, ArrayType) and seg == ARRAY_ELEMENT:
            explode_idx += 1
            alias = f"__ds_exploded_{explode_idx}"
            df = df.withColumn(alias, F.explode_outer(cur))
            cur = F.col(alias)
            dtype = dtype.elementType
        elif isinstance(dtype, StructType) and seg in dtype.fieldNames():
            cur = cur.getField(seg)
            dtype = dtype[seg].dataType
        else:
            return df, None

    alias = "__ds_" + re.sub(r"[^0-9A-Za-z_]", "_", _normalize_nested_path(column_name))
    df = df.withColumn(alias, cur)
    return df, alias


def _filter_to_window(df, business_date_col: str, start_date: date, end_date: date):
    _ensure_spark_imports()
    if business_date_col and business_date_col in df.columns:
        df = df.withColumn("__biz_date", biz_date_expr(business_date_col))
        df = df.filter(
            (F.col("__biz_date").isNotNull())
            & (F.col("__biz_date") >= F.lit(start_date))
            & (F.col("__biz_date") <= F.lit(end_date))
        )
    return df


def compute_volume_baseline(
    spark,
    fqn: str,
    business_date_col: str,
    start_date: date,
    end_date: date,
    window_days: int,
) -> Optional[Dict[str, Any]]:
    _ensure_spark_imports()
    del window_days

    try:
        df = load_scoped_table(spark, fqn, business_date_col)

        if business_date_col and business_date_col in df.columns:
            df = _filter_to_window(df, business_date_col, start_date, end_date)
            daily_counts = (
                df.groupBy(F.col("__biz_date"))
                .agg(F.count("*").alias("row_count"))
            )
            row = daily_counts.agg(
                F.mean("row_count").alias("mean_value"),
                F.stddev("row_count").alias("stddev_value"),
                F.min("row_count").alias("min_value"),
                F.max("row_count").alias("max_value"),
                F.percentile_approx("row_count", 0.25).alias("p25_value"),
                F.percentile_approx("row_count", 0.50).alias("p50_value"),
                F.percentile_approx("row_count", 0.75).alias("p75_value"),
                F.percentile_approx("row_count", 0.95).alias("p95_value"),
                F.count("*").alias("sample_count"),
            ).collect()[0]
            return {
                "mean_value": _safe_float(row["mean_value"]),
                "stddev_value": _safe_float(row["stddev_value"]),
                "min_value": _safe_float(row["min_value"]),
                "max_value": _safe_float(row["max_value"]),
                "p25_value": _safe_float(row["p25_value"]),
                "p50_value": _safe_float(row["p50_value"]),
                "p75_value": _safe_float(row["p75_value"]),
                "p95_value": _safe_float(row["p95_value"]),
                "sample_count": int(row["sample_count"] or 0),
            }

        total = df.count()
        return {
            "mean_value": float(total),
            "stddev_value": 0.0,
            "min_value": float(total),
            "max_value": float(total),
            "p25_value": float(total),
            "p50_value": float(total),
            "p75_value": float(total),
            "p95_value": float(total),
            "sample_count": 1,
        }
    except Exception:
        logger.exception("compute_volume_baseline failed for %s", fqn)
        return None


def compute_null_rate_baseline(
    spark,
    fqn: str,
    column_name: str,
    business_date_col: str,
    start_date: date,
    end_date: date,
    window_days: int,
    invert: bool = False,
) -> Optional[Dict[str, Any]]:
    _ensure_spark_imports()
    del window_days

    try:
        df = load_scoped_table(spark, fqn, business_date_col)
        df, value_col = resolve_nested_column(df, column_name)
        if not value_col:
            return None

        if business_date_col and business_date_col in df.columns:
            df = _filter_to_window(df, business_date_col, start_date, end_date)
            rate_expr = (
                (F.sum(F.col(value_col).isNotNull().cast("int")) / F.count("*")).alias("rate")
                if invert
                else (F.sum(F.col(value_col).isNull().cast("int")) / F.count("*")).alias("rate")
            )
            daily = df.groupBy(F.col("__biz_date")).agg(
                rate_expr,
                F.count("*").alias("total_records"),
            )
            row = daily.agg(
                F.mean("rate").alias("mean_value"),
                F.stddev("rate").alias("stddev_value"),
                F.min("rate").alias("min_value"),
                F.max("rate").alias("max_value"),
                F.percentile_approx("rate", 0.25).alias("p25_value"),
                F.percentile_approx("rate", 0.50).alias("p50_value"),
                F.percentile_approx("rate", 0.75).alias("p75_value"),
                F.percentile_approx("rate", 0.95).alias("p95_value"),
                F.count("*").alias("sample_count"),
            ).collect()[0]
            return {
                "mean_value": _safe_float(row["mean_value"]),
                "stddev_value": _safe_float(row["stddev_value"]),
                "min_value": _safe_float(row["min_value"]),
                "max_value": _safe_float(row["max_value"]),
                "p25_value": _safe_float(row["p25_value"]),
                "p50_value": _safe_float(row["p50_value"]),
                "p75_value": _safe_float(row["p75_value"]),
                "p95_value": _safe_float(row["p95_value"]),
                "sample_count": int(row["sample_count"] or 0),
            }

        total = df.count()
        if total == 0:
            return None
        null_count = df.filter(F.col(value_col).isNull()).count()
        rate = ((total - null_count) / total) if invert else (null_count / total)
        return {
            "mean_value": rate,
            "stddev_value": 0.0,
            "min_value": rate,
            "max_value": rate,
            "p25_value": rate,
            "p50_value": rate,
            "p75_value": rate,
            "p95_value": rate,
            "sample_count": 1,
        }
    except Exception:
        logger.exception("compute_null_rate_baseline failed for %s.%s", fqn, column_name)
        return None


def compute_malformed_rate_baseline(
    spark,
    fqn: str,
    business_date_col: str,
    start_date: date,
    end_date: date,
    window_days: int,
) -> Optional[Dict[str, Any]]:
    _ensure_spark_imports()
    del window_days

    try:
        df = load_scoped_table(spark, fqn, business_date_col)
        if "_rescued_data" not in df.columns:
            return None

        malformed = malformed_expr("_rescued_data", RESCUED_METADATA_KEYS)

        if business_date_col and business_date_col in df.columns:
            df = _filter_to_window(df, business_date_col, start_date, end_date)
            daily = df.groupBy(F.col("__biz_date")).agg(
                (F.sum(malformed.cast("int")) / F.count("*")).alias("rate"),
                F.count("*").alias("total_records"),
            )
            row = daily.agg(
                F.mean("rate").alias("mean_value"),
                F.stddev("rate").alias("stddev_value"),
                F.min("rate").alias("min_value"),
                F.max("rate").alias("max_value"),
                F.percentile_approx("rate", 0.25).alias("p25_value"),
                F.percentile_approx("rate", 0.50).alias("p50_value"),
                F.percentile_approx("rate", 0.75).alias("p75_value"),
                F.percentile_approx("rate", 0.95).alias("p95_value"),
                F.count("*").alias("sample_count"),
            ).collect()[0]
            return {
                "mean_value": _safe_float(row["mean_value"]),
                "stddev_value": _safe_float(row["stddev_value"]),
                "min_value": _safe_float(row["min_value"]),
                "max_value": _safe_float(row["max_value"]),
                "p25_value": _safe_float(row["p25_value"]),
                "p50_value": _safe_float(row["p50_value"]),
                "p75_value": _safe_float(row["p75_value"]),
                "p95_value": _safe_float(row["p95_value"]),
                "sample_count": int(row["sample_count"] or 0),
            }

        total = df.count()
        if total == 0:
            return None
        malformed_count = df.filter(malformed).count()
        rate = malformed_count / total
        return {
            "mean_value": rate,
            "stddev_value": 0.0,
            "min_value": rate,
            "max_value": rate,
            "p25_value": rate,
            "p50_value": rate,
            "p75_value": rate,
            "p95_value": rate,
            "sample_count": 1,
        }
    except Exception:
        logger.exception("compute_malformed_rate_baseline failed for %s", fqn)
        return None


def compute_categorical_baseline(
    spark,
    fqn: str,
    column_name: str,
    business_date_col: str,
    start_date: date,
    end_date: date,
    window_days: int,
) -> Optional[Dict[str, Any]]:
    _ensure_spark_imports()
    del window_days

    try:
        df = load_scoped_table(spark, fqn, business_date_col)
        df, value_col = resolve_nested_column(df, column_name)
        if not value_col:
            return None

        if business_date_col and business_date_col in df.columns:
            df = _filter_to_window(df, business_date_col, start_date, end_date)
            daily = (
                df.groupBy(F.col("__biz_date"))
                .agg(F.countDistinct(value_col).alias("distinct_count"))
            )
            row = daily.agg(
                F.mean("distinct_count").alias("mean_value"),
                F.stddev("distinct_count").alias("stddev_value"),
                F.min("distinct_count").alias("min_value"),
                F.max("distinct_count").alias("max_value"),
                F.percentile_approx("distinct_count", 0.25).alias("p25_value"),
                F.percentile_approx("distinct_count", 0.50).alias("p50_value"),
                F.percentile_approx("distinct_count", 0.75).alias("p75_value"),
                F.percentile_approx("distinct_count", 0.95).alias("p95_value"),
                F.count("*").alias("sample_count"),
            ).collect()[0]
            return {
                "mean_value": _safe_float(row["mean_value"]),
                "stddev_value": _safe_float(row["stddev_value"]),
                "min_value": _safe_float(row["min_value"]),
                "max_value": _safe_float(row["max_value"]),
                "p25_value": _safe_float(row["p25_value"]),
                "p50_value": _safe_float(row["p50_value"]),
                "p75_value": _safe_float(row["p75_value"]),
                "p95_value": _safe_float(row["p95_value"]),
                "sample_count": int(row["sample_count"] or 0),
            }

        distinct_count = df.select(value_col).distinct().count()
        distinct_f = float(distinct_count)
        return {
            "mean_value": distinct_f,
            "stddev_value": 0.0,
            "min_value": distinct_f,
            "max_value": distinct_f,
            "p25_value": distinct_f,
            "p50_value": distinct_f,
            "p75_value": distinct_f,
            "p95_value": distinct_f,
            "sample_count": 1,
        }
    except Exception:
        logger.exception("compute_categorical_baseline failed for %s.%s", fqn, column_name)
        return None


def compute_numeric_baseline(
    spark,
    fqn: str,
    column_name: str,
    business_date_col: str,
    start_date: date,
    end_date: date,
    window_days: int,
) -> Optional[Dict[str, Any]]:
    _ensure_spark_imports()
    del window_days

    try:
        df = load_scoped_table(spark, fqn, business_date_col)
        df, value_col = resolve_nested_column(df, column_name)
        if not value_col:
            return None

        if business_date_col and business_date_col in df.columns:
            df = _filter_to_window(df, business_date_col, start_date, end_date)

        if "__biz_date" in df.columns:
            df_col = (
                df.filter(F.col(value_col).isNotNull())
                .select(
                    F.col(value_col).cast("double").alias("value_col"),
                    F.col("__biz_date"),
                )
            )
        else:
            df_col = (
                df.filter(F.col(value_col).isNotNull())
                .select(F.col(value_col).cast("double").alias("value_col"))
            )

        total = df_col.count()
        if total == 0:
            return None

        row = df_col.agg(
            F.mean("value_col").alias("mean_value"),
            F.stddev("value_col").alias("stddev_value"),
            F.min("value_col").alias("min_value"),
            F.max("value_col").alias("max_value"),
            F.percentile_approx("value_col", 0.25).alias("p25_value"),
            F.percentile_approx("value_col", 0.50).alias("p50_value"),
            F.percentile_approx("value_col", 0.75).alias("p75_value"),
            F.percentile_approx("value_col", 0.95).alias("p95_value"),
        ).collect()[0]

        if "__biz_date" in df_col.columns:
            sample_count = df_col.filter(F.col("__biz_date").isNotNull()).select("__biz_date").distinct().count()
        else:
            sample_count = total

        return {
            "mean_value": _safe_float(row["mean_value"]),
            "stddev_value": _safe_float(row["stddev_value"]),
            "min_value": _safe_float(row["min_value"]),
            "max_value": _safe_float(row["max_value"]),
            "p25_value": _safe_float(row["p25_value"]),
            "p50_value": _safe_float(row["p50_value"]),
            "p75_value": _safe_float(row["p75_value"]),
            "p95_value": _safe_float(row["p95_value"]),
            "sample_count": int(sample_count),
        }
    except Exception:
        logger.exception("compute_numeric_baseline failed for %s.%s", fqn, column_name)
        return None


def _normalize_bins(raw_bins: Any) -> List[float]:
    if not isinstance(raw_bins, list):
        return []
    converted: List[float] = []
    for value in raw_bins:
        numeric = _safe_float(value)
        if numeric is None:
            return []
        converted.append(float(numeric))
    if len(converted) < 3:
        return []
    converted = sorted(set(converted))
    if len(converted) < 3:
        return []
    return converted


def compute_distribution_drift_baseline(
    spark,
    fqn: str,
    column_name: str,
    business_date_col: str,
    start_date: date,
    end_date: date,
    window_days: int,
    bins: Any,
) -> Optional[Dict[str, Any]]:
    _ensure_spark_imports()
    del window_days

    edges = _normalize_bins(bins)
    if not edges:
        return None

    try:
        df = load_scoped_table(spark, fqn, business_date_col)
        df, value_col = resolve_nested_column(df, column_name)
        if not value_col:
            return None

        if business_date_col and business_date_col in df.columns:
            df = _filter_to_window(df, business_date_col, start_date, end_date)

        value_df = df.select(F.col(value_col).cast("double").alias("value_col"))
        value_df = value_df.filter(F.col("value_col").isNotNull())

        total_count = value_df.count()
        if total_count == 0:
            return None

        bucket_counts: List[int] = []
        for idx in range(len(edges) - 1):
            low = edges[idx]
            high = edges[idx + 1]
            if idx == len(edges) - 2:
                condition = (F.col("value_col") >= F.lit(low)) & (F.col("value_col") <= F.lit(high))
            else:
                condition = (F.col("value_col") >= F.lit(low)) & (F.col("value_col") < F.lit(high))
            count_val = value_df.filter(condition).count()
            bucket_counts.append(int(count_val))

        proportions = [count_val / total_count for count_val in bucket_counts]

        if business_date_col and business_date_col in df.columns and "__biz_date" in df.columns:
            sample_days = int(
                df.filter(F.col("__biz_date").isNotNull()).select("__biz_date").distinct().count()
            )
        else:
            sample_days = 1

        return {
            "mean_value": 0.0,
            "stddev_value": 0.0,
            "min_value": 0.0,
            "max_value": 0.0,
            "p25_value": 0.0,
            "p50_value": 0.0,
            "p75_value": 0.0,
            "p95_value": 0.0,
            "sample_count": sample_days,
            "baseline_detail": {
                "bins": edges,
                "proportions": proportions,
                "total_count": int(total_count),
            },
        }
    except Exception:
        logger.exception("compute_distribution_drift_baseline failed for %s.%s", fqn, column_name)
        return None


def build_baseline_record(
    fqn: str,
    column_name: Optional[str],
    check_type: str,
    metric_name: str,
    stats: Dict[str, Any],
    window_days: int,
    baseline_date: date,
    baseline_window_start: Optional[date],
    baseline_window_end: Optional[date],
    baseline_mode: str,
    computed_by: str = COMPUTED_BY,
    baseline_detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    sample_count = int(stats.get("sample_count") or 0)
    is_sufficient = sample_count >= MIN_SAMPLE_DAYS

    mean_val = stats.get("mean_value")
    detail_payload = baseline_detail if baseline_detail is not None else stats.get("baseline_detail")
    detail_json = None
    if detail_payload is not None:
        try:
            detail_json = json.dumps(detail_payload, separators=(",", ":"), ensure_ascii=False)
        except Exception:
            detail_json = None
    return {
        "baseline_id": str(uuid.uuid4()),
        "fully_qualified_name": fqn,
        "column_name": column_name,
        "check_type": check_type,
        "metric_name": metric_name,
        "baseline_date": baseline_date,
        "baseline_window_days": int(window_days),
        "baseline_window_start": baseline_window_start,
        "baseline_window_end": baseline_window_end,
        "baseline_mode": str(baseline_mode or "AUTOMATIC").upper(),
        "expected_value": mean_val,
        "mean_value": mean_val,
        "stddev_value": stats.get("stddev_value"),
        "min_value": stats.get("min_value"),
        "max_value": stats.get("max_value"),
        "p25_value": stats.get("p25_value"),
        "p50_value": stats.get("p50_value"),
        "p75_value": stats.get("p75_value"),
        "p95_value": stats.get("p95_value"),
        "sample_count": sample_count,
        "is_sufficient_data": bool(is_sufficient),
        "baseline_status": "VALID" if is_sufficient else "INSUFFICIENT_DATA",
        "baseline_detail": detail_json,
        "computed_timestamp": datetime.now(),
        "computed_by": computed_by,
    }


def write_baseline_records(spark, baseline_metrics: str, records: Sequence[Dict[str, Any]]) -> int:
    _ensure_spark_imports()
    records = list(records or [])
    if not records:
        return 0

    schema = _baseline_schema()
    column_order = [field.name for field in schema.fields]
    rows = [tuple(rec.get(col) for col in column_order) for rec in records]
    df = spark.createDataFrame(rows, schema=schema)
    df.createOrReplaceTempView("baseline_staging")

    spark.sql(f"""
        MERGE INTO {baseline_metrics} AS target
        USING baseline_staging AS source
        ON  target.fully_qualified_name = source.fully_qualified_name
        AND target.column_name          = source.column_name
        AND target.check_type           = source.check_type
        AND target.metric_name          = source.metric_name
        AND target.baseline_date        = source.baseline_date
        WHEN MATCHED THEN
            UPDATE SET *
        WHEN NOT MATCHED THEN
            INSERT *
    """)
    return len(records)


def _registration_date_from_row(row: Dict[str, Any], registration_date_column: Optional[str]) -> Optional[date]:
    if registration_date_column and row.get(registration_date_column) is not None:
        try:
            return _as_date(row.get(registration_date_column))
        except Exception:
            pass
    return None


def _table_names(catalog: str, schema: str) -> Dict[str, str]:
    prefix = f"{catalog}.{schema}"
    return {
        "table_registry": f"{prefix}.uc1_table_registry_b",
        "column_registry": f"{prefix}.uc1_column_registry_b",
        "column_validation_registry": f"{prefix}.uc1_column_validation_registry_b",
        "table_validation_registry": f"{prefix}.uc1_table_validation_registry_b",
        "baseline_metrics": f"{prefix}.uc1_baseline_metrics_b",
    }


def ensure_baseline_metrics_columns(spark, baseline_metrics: str) -> None:
    _ensure_spark_imports()
    try:
        desc_rows = spark.sql(f"DESCRIBE TABLE {baseline_metrics}").collect()
        columns = {
            str(row["col_name"]).strip().lower()
            for row in desc_rows
            if str(row["col_name"]).strip() and not str(row["col_name"]).strip().startswith("#")
        }
        if "baseline_detail" not in columns:
            spark.sql(f"ALTER TABLE {baseline_metrics} ADD COLUMNS (baseline_detail STRING)")
            logger.info("Added baseline_detail column to %s", baseline_metrics)
        if "baseline_window_start" not in columns:
            spark.sql(f"ALTER TABLE {baseline_metrics} ADD COLUMNS (baseline_window_start DATE)")
            logger.info("Added baseline_window_start column to %s", baseline_metrics)
        if "baseline_window_end" not in columns:
            spark.sql(f"ALTER TABLE {baseline_metrics} ADD COLUMNS (baseline_window_end DATE)")
            logger.info("Added baseline_window_end column to %s", baseline_metrics)
        if "baseline_mode" not in columns:
            spark.sql(f"ALTER TABLE {baseline_metrics} ADD COLUMNS (baseline_mode STRING)")
            logger.info("Added baseline_mode column to %s", baseline_metrics)
    except Exception:
        logger.exception("Could not ensure baseline metrics schema for %s", baseline_metrics)


def _normalized_window_type(table_row: Dict[str, Any]) -> str:
    raw = str(table_row.get("baseline_window_type") or "").strip().upper()
    if raw == WINDOW_FULL_HISTORY:
        logger.warning(
            "Registry baseline_window_type FULL_HISTORY is deprecated for %s; treating as ROLLING.",
            str(table_row.get("fully_qualified_name") or "").strip(),
        )
    return WINDOW_ROLLING


def _earliest_business_date(spark, fqn: str, business_date_col: str) -> Optional[date]:
    _ensure_spark_imports()
    if not business_date_col:
        return None

    df = load_scoped_table(spark, fqn, business_date_col)
    if business_date_col not in df.columns:
        return None

    row = (
        df.select(biz_date_expr(business_date_col).alias("__biz_date"))
        .filter(F.col("__biz_date").isNotNull())
        .agg(F.min("__biz_date").alias("min_biz_date"))
        .collect()[0]
    )
    return row["min_biz_date"]


def _has_data_on_or_before_end(
    spark,
    fqn: str,
    business_date_col: str,
    end_dt: date,
) -> bool:
    _ensure_spark_imports()
    if not business_date_col:
        return False

    df = load_scoped_table(spark, fqn, business_date_col)
    if business_date_col not in df.columns:
        return False

    count = (
        df.select(biz_date_expr(business_date_col).alias("__biz_date"))
        .filter(
            F.col("__biz_date").isNotNull()
            & (F.col("__biz_date") <= F.lit(end_dt))
        )
        .limit(1)
        .count()
    )
    return count > 0


def _window_for_table(
    spark,
    table_row: Dict[str, Any],
    anchor_dt: date,
) -> Tuple[date, date, str]:
    table_fqn = str(table_row.get("fully_qualified_name") or "").strip()
    rolling_start, rolling_end = window_for(anchor_dt, table_fqn or None)
    _normalized_window_type(table_row)
    return rolling_start, rolling_end, WINDOW_ROLLING


def _existing_anchors_for_table(spark, baseline_metrics: str, fqn: str) -> set:
    _ensure_spark_imports()
    rows = (
        spark.table(baseline_metrics)
        .filter(F.col("fully_qualified_name") == fqn)
        .select("baseline_date")
        .distinct()
        .collect()
    )
    return {r["baseline_date"] for r in rows if r["baseline_date"] is not None}


def _latest_available_baseline_date(
    spark,
    baseline_metrics: str,
    fqn: str,
    anchor_dt: date,
    business_date_dt: date,
) -> Optional[date]:
    _ensure_spark_imports()
    rows = (
        spark.table(baseline_metrics)
        .filter(
            (F.col("fully_qualified_name") == fqn)
            & (
                (F.col("baseline_status") == "VALID")
                | (
                    (F.col("baseline_status") == "INSUFFICIENT_DATA")
                    & (F.coalesce(F.col("sample_count"), F.lit(0)) > F.lit(0))
                )
            )
            & (F.col("baseline_date") >= F.lit(anchor_dt))
            & (F.col("baseline_date") <= F.lit(business_date_dt))
        )
        .select("baseline_date")
        .distinct()
        .orderBy(F.col("baseline_date").desc())
        .limit(1)
        .collect()
    )
    if not rows:
        return None
    return rows[0]["baseline_date"]


def _previous_anchor(anchor_dt: date) -> date:
    if anchor_dt.day == 15:
        return date(anchor_dt.year, anchor_dt.month, 1)
    prev_month_anchor = _subtract_one_month_same_day(anchor_dt)
    return date(prev_month_anchor.year, prev_month_anchor.month, 15)


def _target_anchors_for_table(
    spark,
    baseline_metrics: str,
    table_row: Dict[str, Any],
    registration_date_column: Optional[str],
    run_anchor: date,
    catch_up: bool,
) -> List[date]:
    table_fqn = table_row.get("fully_qualified_name")
    if not catch_up:
        return [run_anchor]

    existing_anchors = _existing_anchors_for_table(spark, baseline_metrics, table_fqn)
    registration_date = _registration_date_from_row(table_row, registration_date_column)

    candidate_anchors = {run_anchor}
    if registration_date is not None:
        start_anchor = anchor_for(registration_date)
        for anchor_dt in anchors_between(start_anchor, run_anchor):
            candidate_anchors.add(anchor_dt)
    else:
        candidate_anchors.add(_previous_anchor(run_anchor))

    targets: List[date] = []
    for anchor_dt in sorted(candidate_anchors):
        if anchor_dt == run_anchor or anchor_dt not in existing_anchors:
            targets.append(anchor_dt)
    return targets


def _latest_registry_rows(spark, table_registry: str, fqn: Optional[str] = None) -> List[Dict[str, Any]]:
    _ensure_spark_imports()
    from pyspark.sql import Window

    df = spark.table(table_registry).filter(F.col("is_active") == True)
    if fqn:
        fqn_norm = fqn.strip().lower()
        df = df.filter(F.lower(F.trim(F.col("fully_qualified_name"))) == fqn_norm)

    order_col_name = None
    for candidate in [
        "registered_timestamp",
        "created_timestamp",
        "registration_timestamp",
        "onboarded_timestamp",
        "created_at",
    ]:
        if candidate in df.columns:
            order_col_name = candidate
            break

    if order_col_name is None:
        return [row.asDict() for row in df.collect()]

    w = Window.partitionBy(F.lower(F.trim(F.col("fully_qualified_name")))).orderBy(
        F.col(order_col_name).desc_nulls_last()
    )
    rows = (
        df.withColumn("__rn", F.row_number().over(w))
        .filter(F.col("__rn") == 1)
        .drop("__rn")
        .collect()
    )
    return [row.asDict() for row in rows]


def filter_automatic_anchors(
    anchors: Sequence[Any],
    baseline_mode: Optional[str],
    custom_baseline_date: Optional[Any],
) -> List[date]:
    normalized = sorted(_as_date(anchor_dt) for anchor_dt in anchors)
    if (baseline_mode or "AUTOMATIC").upper() != "CUSTOM":
        return normalized
    if custom_baseline_date is None:
        return normalized
    custom_date = _as_date(custom_baseline_date)
    return [anchor_dt for anchor_dt in normalized if anchor_dt > custom_date]


def _validate_custom_window(window_start: Any, window_end: Any, run_date: date) -> Tuple[date, date]:
    start_dt = _as_date(window_start)
    end_dt = _as_date(window_end)
    if start_dt > end_dt:
        raise ValueError("Start date must be on or before the end date.")
    if end_dt >= run_date:
        raise ValueError("End date must be before today.")
    days = (end_dt - start_dt).days + 1
    if days < 14:
        raise ValueError(f"Pick at least 14 days (currently {days}).")
    return start_dt, end_dt


def _compute_records_for_anchor(
    spark,
    table_fqn: str,
    business_date_col: str,
    start_dt: date,
    end_dt: date,
    baseline_date: date,
    baseline_mode: str,
    table_validations: set,
    column_validation_configs: Dict[str, Dict[str, Dict[str, Any]]],
    active_columns: Sequence[str],
    computed_by: str,
) -> List[Dict[str, Any]]:
    window_days = (end_dt - start_dt).days + 1
    records: List[Dict[str, Any]] = []

    if "VOLUME_ANOMALY" in table_validations:
        stats = compute_volume_baseline(
            spark, table_fqn, business_date_col, start_dt, end_dt, window_days
        )
        if stats:
            records.append(
                build_baseline_record(
                    table_fqn,
                    "__table__",
                    "VOLUME_ANOMALY",
                    "daily_row_count",
                    stats,
                    window_days,
                    baseline_date,
                    start_dt,
                    end_dt,
                    baseline_mode,
                    computed_by=computed_by,
                )
            )

    if "SCHEMA_CONFORMANCE" in table_validations:
        col_count = len(spark.table(table_fqn).columns)
        stats = {
            "mean_value": float(col_count),
            "stddev_value": 0.0,
            "min_value": float(col_count),
            "max_value": float(col_count),
            "p25_value": float(col_count),
            "p50_value": float(col_count),
            "p75_value": float(col_count),
            "p95_value": float(col_count),
            "sample_count": window_days,
        }
        records.append(
            build_baseline_record(
                table_fqn,
                "__table__",
                "SCHEMA_CONFORMANCE",
                "column_count",
                stats,
                window_days,
                baseline_date,
                start_dt,
                end_dt,
                baseline_mode,
                computed_by=computed_by,
            )
        )

    if "MALFORMED_RECORDS" in table_validations:
        stats = compute_malformed_rate_baseline(
            spark,
            table_fqn,
            business_date_col,
            start_dt,
            end_dt,
            window_days,
        )
        if stats:
            records.append(
                build_baseline_record(
                    table_fqn,
                    "__table__",
                    "MALFORMED_RECORDS",
                    "rescued_data_rate",
                    stats,
                    window_days,
                    baseline_date,
                    start_dt,
                    end_dt,
                    baseline_mode,
                    computed_by=computed_by,
                )
            )

    for col_name in active_columns:
        check_cfg = dict((column_validation_configs or {}).get(col_name) or {})
        checks_for_col = set(check_cfg.keys())
        if not checks_for_col:
            continue

        if "NULL_SPIKE" in checks_for_col:
            stats = compute_null_rate_baseline(
                spark,
                table_fqn,
                col_name,
                business_date_col,
                start_dt,
                end_dt,
                window_days,
            )
            if stats:
                records.append(
                    build_baseline_record(
                        table_fqn,
                        col_name,
                        "NULL_SPIKE",
                        "null_rate",
                        stats,
                        window_days,
                        baseline_date,
                        start_dt,
                        end_dt,
                        baseline_mode,
                        computed_by=computed_by,
                    )
                )

        if "NUMERIC_RANGE" in checks_for_col:
            stats = compute_numeric_baseline(
                spark,
                table_fqn,
                col_name,
                business_date_col,
                start_dt,
                end_dt,
                window_days,
            )
            if stats:
                records.append(
                    build_baseline_record(
                        table_fqn,
                        col_name,
                        "NUMERIC_RANGE",
                        "value_distribution",
                        stats,
                        window_days,
                        baseline_date,
                        start_dt,
                        end_dt,
                        baseline_mode,
                        computed_by=computed_by,
                    )
                )

        if "CATEGORICAL_DOMAIN" in checks_for_col or "CARDINALITY_DRIFT" in checks_for_col:
            stats = compute_categorical_baseline(
                spark,
                table_fqn,
                col_name,
                business_date_col,
                start_dt,
                end_dt,
                window_days,
            )
            if stats:
                if "CATEGORICAL_DOMAIN" in checks_for_col:
                    records.append(
                        build_baseline_record(
                            table_fqn,
                            col_name,
                            "CATEGORICAL_DOMAIN",
                            "distinct_value_count",
                            stats,
                            window_days,
                            baseline_date,
                            start_dt,
                            end_dt,
                            baseline_mode,
                            computed_by=computed_by,
                        )
                    )
                if "CARDINALITY_DRIFT" in checks_for_col:
                    records.append(
                        build_baseline_record(
                            table_fqn,
                            col_name,
                            "CARDINALITY_DRIFT",
                            "distinct_value_count",
                            stats,
                            window_days,
                            baseline_date,
                            start_dt,
                            end_dt,
                            baseline_mode,
                            computed_by=computed_by,
                        )
                    )

        if "DISTRIBUTION_DRIFT" in checks_for_col:
            dist_params = dict((check_cfg.get("DISTRIBUTION_DRIFT") or {}).get("custom_parameters") or {})
            stats = compute_distribution_drift_baseline(
                spark=spark,
                fqn=table_fqn,
                column_name=col_name,
                business_date_col=business_date_col,
                start_date=start_dt,
                end_date=end_dt,
                window_days=window_days,
                bins=dist_params.get("bins"),
            )
            if stats:
                records.append(
                    build_baseline_record(
                        table_fqn,
                        col_name,
                        "DISTRIBUTION_DRIFT",
                        "distribution_psi",
                        stats,
                        window_days,
                        baseline_date,
                        start_dt,
                        end_dt,
                        baseline_mode,
                        computed_by=computed_by,
                        baseline_detail=stats.get("baseline_detail"),
                    )
                )

    return records


def run_baselines(
    spark,
    catalog: str,
    schema: str,
    anchor: Optional[Any] = None,
    fqn: Optional[str] = None,
    mode: str = "AUTOMATIC",
    window_start: Optional[Any] = None,
    window_end: Optional[Any] = None,
    catch_up: bool = True,
    dry_run: bool = False,
    ignore_table_mode_skip: bool = False,
) -> List[Dict[str, Any]]:
    _ensure_spark_imports()

    run_date = date.today()
    mode_u = (mode or "AUTOMATIC").upper()
    if mode_u not in {"AUTOMATIC", "CUSTOM"}:
        raise ValueError("mode must be AUTOMATIC or CUSTOM")

    if mode_u == "CUSTOM":
        if not fqn:
            raise ValueError("CUSTOM mode requires fqn.")
        if window_start is None or window_end is None:
            raise ValueError("CUSTOM mode requires window_start and window_end.")
        custom_start_dt, custom_end_dt = _validate_custom_window(window_start, window_end, run_date)
        catch_up = False
    else:
        custom_start_dt, custom_end_dt = None, None

    run_anchor = anchor_for(anchor or run_date)
    names = _table_names(catalog, schema)
    ensure_baseline_metrics_columns(spark, names["baseline_metrics"])

    registry_df = spark.table(names["table_registry"])
    registry_cols = {c.lower(): c for c in registry_df.columns}
    registration_date_column = None
    for candidate in [
        "registered_timestamp",
        "created_timestamp",
        "registration_timestamp",
        "onboarded_timestamp",
        "created_at",
    ]:
        if candidate in registry_cols:
            registration_date_column = registry_cols[candidate]
            break

    tables = _latest_registry_rows(spark, names["table_registry"], fqn=fqn)
    if mode_u == "CUSTOM" and not tables:
        raise ValueError(f"No active table found for fqn={fqn}.")
    summaries: List[Dict[str, Any]] = []

    for table_row in tables:
        table_fqn = table_row.get("fully_qualified_name")
        biz_date_col = table_row.get("business_date_column") or ""
        registration_date = _registration_date_from_row(table_row, registration_date_column) or run_date
        table_mode = str(table_row.get("baseline_mode") or "AUTOMATIC").upper()
        try:
            if biz_date_col == SCD_END_COL:
                raise ValueError(
                    f"{table_fqn}: business_date_column '{SCD_END_COL}' is the SCD end timestamp "
                    f"(NULL for current rows) and yields 0 rows. Use '{ARRIVAL_COL}' or a real business date column."
                )
            table_validations = load_table_validations(
                spark,
                names["table_validation_registry"],
                table_fqn,
            )
            column_validation_configs = load_column_validation_configs(
                spark,
                names["column_validation_registry"],
                table_fqn,
            )
            active_columns = load_active_columns(
                spark,
                names["column_registry"],
                table_fqn,
            )
            if mode_u == "CUSTOM":
                anchors_to_run = [registration_date]
            else:
                anchors_to_run = _target_anchors_for_table(
                    spark=spark,
                    baseline_metrics=names["baseline_metrics"],
                    table_row=table_row,
                    registration_date_column=registration_date_column,
                    run_anchor=run_anchor,
                    catch_up=catch_up,
                )
                if not ignore_table_mode_skip:
                    anchors_to_run = filter_automatic_anchors(
                        anchors_to_run,
                        table_mode,
                        registration_date if table_mode == "CUSTOM" else None,
                    )
        except Exception as exc:
            logger.exception("Baseline preflight failed for %s", table_fqn)
            summaries.append({
                "fqn": table_fqn,
                "anchor": str(run_anchor),
                "window_type": _normalized_window_type(table_row),
                "window_start": None,
                "window_end": None,
                "days_with_data": 0,
                "rows_written": 0,
                "status": "ERROR",
                "error": str(exc),
                "registration_date_column": registration_date_column,
                "metrics": [],
            })
            continue

        if not anchors_to_run:
            summaries.append({
                "fqn": table_fqn,
                "anchor": str(run_anchor),
                "window_type": _normalized_window_type(table_row),
                "registration_date_column": registration_date_column,
                "window_start": None,
                "window_end": None,
                "days_with_data": 0,
                "rows_written": 0,
                "status": "SKIPPED",
                "error": "No eligible automatic anchors after custom baseline date.",
                "metrics": [],
            })
            continue

        for anchor_dt in anchors_to_run:
            entry: Dict[str, Any] = {
                "fqn": table_fqn,
                "anchor": str(anchor_dt),
                "registration_date_column": registration_date_column,
                "window_type": _normalized_window_type(table_row),
                "window_start": None,
                "window_end": None,
                "days_with_data": 0,
                "rows_written": 0,
                "status": "SUCCESS",
                "error": "",
                "metrics": [],
            }

            try:
                if mode_u == "CUSTOM":
                    start_dt, end_dt = custom_start_dt, custom_end_dt
                    baseline_date = registration_date
                    computed_by = COMPUTED_BY_CUSTOM
                    baseline_mode_for_rows = "CUSTOM"
                    entry["window_type"] = "CUSTOM"
                    entry["anchor"] = str(baseline_date)
                else:
                    start_dt, end_dt, resolved_window_type = _window_for_table(
                        spark=spark,
                        table_row=table_row,
                        anchor_dt=anchor_dt,
                    )
                    baseline_date = anchor_dt
                    entry["window_type"] = resolved_window_type
                    computed_by = COMPUTED_BY
                    baseline_mode_for_rows = "AUTOMATIC"

                entry["window_start"] = str(start_dt)
                entry["window_end"] = str(end_dt)
                records = _compute_records_for_anchor(
                    spark=spark,
                    table_fqn=table_fqn,
                    business_date_col=biz_date_col,
                    start_dt=start_dt,
                    end_dt=end_dt,
                    baseline_date=baseline_date,
                    baseline_mode=baseline_mode_for_rows,
                    table_validations=table_validations,
                    column_validation_configs=column_validation_configs,
                    active_columns=active_columns,
                    computed_by=computed_by,
                )

                entry["metrics"] = [
                    {
                        "column_name": rec.get("column_name"),
                        "check_type": rec.get("check_type"),
                        "metric_name": rec.get("metric_name"),
                        "sample_count": rec.get("sample_count"),
                        "baseline_status": rec.get("baseline_status"),
                    }
                    for rec in records
                ]
                entry["days_with_data"] = max(
                    (int(metric.get("sample_count") or 0) for metric in entry["metrics"]),
                    default=0,
                )

                if dry_run:
                    entry["rows_written"] = len(records)
                    summaries.append(entry)
                    continue

                rows_written = write_baseline_records(spark, names["baseline_metrics"], records)
                entry["rows_written"] = rows_written
                summaries.append(entry)
            except Exception as exc:
                logger.exception("Baseline run failed for %s anchor %s", table_fqn, anchor_dt)
                entry["status"] = "ERROR"
                entry["error"] = str(exc)
                summaries.append(entry)

    return summaries


# Check types that _compute_records_for_anchor writes a baseline row for.
_BASELINE_TABLE_CHECKS = ("VOLUME_ANOMALY", "SCHEMA_CONFORMANCE", "MALFORMED_RECORDS")
_BASELINE_COLUMN_CHECKS = (
    "NULL_SPIKE",
    "NUMERIC_RANGE",
    "CATEGORICAL_DOMAIN",
    "CARDINALITY_DRIFT",
    "DISTRIBUTION_DRIFT",
)


def _checks_missing_baseline(
    spark,
    names: Dict[str, str],
    fqn: str,
    baseline_date: date,
) -> List[Tuple[str, str]]:
    """Active baseline-type checks with no baseline row for ``baseline_date``.

    A check only counts as missing when its config was saved after the last
    baseline computation for that date. This picks up checks added in Modify,
    but does not recompute forever when a column simply has no data in the
    window (the compute step returns no stats for it).
    """
    _ensure_spark_imports()
    existing_rows = (
        spark.table(names["baseline_metrics"])
        .filter(
            (F.col("fully_qualified_name") == fqn)
            & (F.col("baseline_date") == F.lit(baseline_date))
        )
        .select("check_type", "column_name", "computed_timestamp")
        .collect()
    )
    existing = {(r["check_type"], r["column_name"]) for r in existing_rows}
    last_computed = max(
        (r["computed_timestamp"] for r in existing_rows if r["computed_timestamp"] is not None),
        default=None,
    )

    expected: Dict[Tuple[str, str], Any] = {}

    def _remember(key, created):
        prior = expected.get(key)
        if prior is None or (created is not None and created > prior):
            expected[key] = created

    table_rows = (
        spark.table(names["table_validation_registry"])
        .filter((F.col("fully_qualified_name") == fqn) & (F.col("is_active") == True))
        .select("validation_name", "created_timestamp")
        .collect()
    )
    for r in table_rows:
        check_name = canonical_check_name(r["validation_name"])
        if check_name in _BASELINE_TABLE_CHECKS:
            _remember((check_name, "__table__"), r["created_timestamp"])

    active_columns = set(load_active_columns(spark, names["column_registry"], fqn))
    column_rows = (
        spark.table(names["column_validation_registry"])
        .filter((F.col("fully_qualified_name") == fqn) & (F.col("is_active") == True))
        .select("column_name", "validation_name", "created_timestamp")
        .collect()
    )
    for r in column_rows:
        check_name = canonical_check_name(r["validation_name"])
        if r["column_name"] in active_columns and check_name in _BASELINE_COLUMN_CHECKS:
            _remember((check_name, r["column_name"]), r["created_timestamp"])

    missing: List[Tuple[str, str]] = []
    for key, created in expected.items():
        if key in existing:
            continue
        if last_computed is not None and created is not None and created <= last_computed:
            continue
        missing.append(key)
    return sorted(missing)


def ensure_baseline_for_date(
    spark,
    catalog: str,
    schema: str,
    fqn: str,
    business_date: Any,
    dry_run: bool = False,
) -> Dict[str, str]:
    _ensure_spark_imports()
    business_date_dt = _as_date(business_date)
    names = _table_names(catalog, schema)
    target_tables = _latest_registry_rows(spark, names["table_registry"], fqn=fqn or None)
    if not target_tables:
        raise ValueError("No active tables found for ensure mode.")

    computed_count = 0
    skipped_count = 0
    failed_count = 0
    first_available_date: Optional[date] = None

    anchor_dt = anchor_for(business_date_dt)
    default_fqn = str(target_tables[0].get("fully_qualified_name") or "").strip()
    window_start_dt, window_end_dt, _ = _window_for_table(
        spark=spark,
        table_row=target_tables[0],
        anchor_dt=anchor_dt,
    ) if target_tables else (*window_for(anchor_dt, default_fqn), WINDOW_ROLLING)
    errors: List[str] = []

    for table_row in target_tables:
        table_fqn = str(table_row.get("fully_qualified_name") or "").strip()
        if not table_fqn:
            continue
        table_window_start, table_window_end, _ = _window_for_table(
            spark=spark,
            table_row=table_row,
            anchor_dt=anchor_dt,
        )
        available_baseline_date = _latest_available_baseline_date(
            spark=spark,
            baseline_metrics=names["baseline_metrics"],
            fqn=table_fqn,
            anchor_dt=anchor_dt,
            business_date_dt=business_date_dt,
        )
        recompute_anchor = anchor_dt
        if available_baseline_date is not None:
            missing_checks = _checks_missing_baseline(
                spark=spark,
                names=names,
                fqn=table_fqn,
                baseline_date=available_baseline_date,
            )
            if not missing_checks:
                skipped_count += 1
                first_available_date = first_available_date or available_baseline_date
                continue
            logger.info(
                "Baseline %s for %s is missing %d active check(s) %s; recomputing that anchor.",
                available_baseline_date,
                table_fqn,
                len(missing_checks),
                missing_checks[:10],
            )
            # Same anchor and window as the existing rows; the MERGE in
            # write_baseline_records upserts, so existing checks are refreshed
            # in place and the missing ones are added.
            recompute_anchor = available_baseline_date

        summary = run_baselines(
            spark=spark,
            catalog=catalog,
            schema=schema,
            anchor=recompute_anchor,
            fqn=table_fqn,
            mode="AUTOMATIC",
            catch_up=False,
            dry_run=dry_run,
            ignore_table_mode_skip=True,
        )
        if not summary:
            failed_count += 1
            errors.append(f"{table_fqn}: no summary produced")
            continue

        first = summary[0]
        if first.get("status") == "ERROR":
            failed_count += 1
            errors.append(f"{table_fqn}: {first.get('error') or 'Baseline computation failed.'}")
            continue

        computed_count += 1
        window_start_dt, window_end_dt = table_window_start, table_window_end

    total_tables = computed_count + skipped_count + failed_count
    if total_tables > 0 and failed_count == total_tables:
        raise RuntimeError("All tables failed in ensure mode: " + "; ".join(errors[:10]))

    action = "computed" if computed_count > 0 else "skipped"
    return {
        "action": action,
        "baseline_date": str(first_available_date or anchor_dt),
        "window_start": str(window_start_dt),
        "window_end": str(window_end_dt),
        "tables_computed": str(computed_count),
        "tables_skipped": str(skipped_count),
        "tables_failed": str(failed_count),
    }


def yesterday_ist() -> date:
    return datetime.now(IST_ZONE).date() - timedelta(days=1)
