from __future__ import annotations

from typing import Any, Dict, Iterable


def _fmt_num(value: Any, decimals: int = 0) -> str:
    if value is None:
        return ""
    try:
        num = float(value)
    except Exception:
        return str(value)
    if decimals == 0:
        if num.is_integer():
            return str(int(num))
        return f"{num:g}"
    return f"{num:.{decimals}f}"


def _fmt_pct(value: Any) -> str:
    if value is None:
        return ""
    try:
        num = float(value)
    except Exception:
        return str(value)
    if abs(num) <= 1:
        num *= 100.0
    return f"{num:.1f}%"


def _as_list(value: Any) -> list:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    return [value]


def _clip(text: str, max_len: int = 300) -> str:
    text = str(text or "").strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 3].rstrip() + "..."


def _csv(values: Iterable[Any], max_items: int = 5) -> str:
    items = [str(v).strip() for v in values if str(v).strip()]
    if not items:
        return ""
    shown = items[:max_items]
    out = ", ".join(shown)
    extra = len(items) - len(shown)
    if extra > 0:
        out += f", +{extra} more"
    return out


def summarize_check_detail(check_type: Any, check_status: Any, detail: Dict[str, Any]) -> str:
    try:
        ctype = str(check_type or "").strip().upper()
        status = str(check_status or "").strip().upper()
        if not isinstance(detail, dict) or not detail:
            return ""

        reason = str(detail.get("reason") or "").strip()
        message = str(detail.get("message") or "").strip()
        if status in {"ERROR", "INFO"}:
            if reason or message:
                return _clip(f"{reason}: {message}".strip(": "))
            return ""

        if ctype == "VOLUME_ANOMALY":
            cur = _fmt_num(detail.get("current_row_count"))
            mean = _fmt_num(detail.get("baseline_mean"), 1)
            bmin = _fmt_num(detail.get("baseline_min"))
            bmax = _fmt_num(detail.get("baseline_max"))
            direction = str(detail.get("direction") or "").strip().lower()
            if cur and mean:
                text = f"{cur} rows vs avg {mean}"
                if bmin and bmax:
                    text += f" (min {bmin}, max {bmax})"
                if direction:
                    text += f" - direction {direction}"
                if str(detail.get("reason") or "").strip().upper() == "WITHIN_HISTORICAL_RANGE":
                    text += " · within historical min/max range"
                return _clip(text)
            return ""

        if ctype == "CARDINALITY_DRIFT":
            cur = _fmt_num(detail.get("current_distinct"))
            mean = _fmt_num(detail.get("baseline_mean"), 1)
            bmin = _fmt_num(detail.get("baseline_min"))
            bmax = _fmt_num(detail.get("baseline_max"))
            direction = str(detail.get("direction") or "").strip().lower()
            if cur and mean:
                text = f"{cur} distinct vs avg {mean}"
                if bmin and bmax:
                    text += f" (min {bmin}, max {bmax})"
                if direction:
                    text += f" - direction {direction}"
                if reason:
                    text += f" · {reason}"
                return _clip(text)
            return ""

        if ctype == "NULL_SPIKE":
            nulls = _fmt_num(detail.get("null_count"))
            total = _fmt_num(detail.get("total_records"))
            rate = _fmt_pct(detail.get("null_rate"))
            baseline_rate = _fmt_pct(detail.get("baseline_rate_pct"))
            if nulls and total:
                text = f"{nulls} nulls of {total}"
                if rate:
                    text += f" ({rate})"
                if baseline_rate:
                    text += f" · baseline {baseline_rate}"
                return _clip(text)
            return ""

        if ctype == "CATEGORICAL_DOMAIN":
            invalid_count = _fmt_num(detail.get("invalid_count"))
            total = _fmt_num(detail.get("total_records"))
            values = detail.get("invalid_values_found")
            value_list = list(values.keys()) if isinstance(values, dict) else _as_list(values)
            if invalid_count and total:
                text = f"{invalid_count} invalid of {total}"
                rendered = _csv(value_list, max_items=5)
                if rendered:
                    text += f" · invalid values: {rendered}"
                return _clip(text)
            return ""

        if ctype == "NUMERIC_RANGE":
            count = _fmt_num(detail.get("violation_count"))
            minimum = _fmt_num(detail.get("configured_min"))
            maximum = _fmt_num(detail.get("configured_max"))
            total = _fmt_num(detail.get("total_records"))
            if count and total and (minimum or maximum):
                return _clip(f"{count} outside {minimum}..{maximum} of {total}")
            return ""

        if ctype == "DATE_VALIDITY":
            invalid = _fmt_num(detail.get("invalid_count"))
            total = _fmt_num(detail.get("total_records"))
            fmt = str(detail.get("format") or "").strip()
            if invalid and total:
                text = f"{invalid} invalid of {total}"
                if fmt:
                    text += f" · format {fmt}"
                return _clip(text)
            return ""

        if ctype == "DUPLICATE_CHECK":
            rows = _fmt_num(detail.get("rows"))
            dups = _fmt_num(detail.get("duplicate_rows"))
            keys = _csv(detail.get("key_columns") or [], max_items=10)
            examples = _csv(detail.get("duplicate_examples") or [], max_items=3)
            if rows and dups:
                text = f"{rows} rows, {dups} duplicates"
                if keys:
                    text += f" · key: {keys}"
                if examples:
                    text += f" · e.g. {examples}"
                return _clip(text)
            return ""

        if ctype == "MALFORMED_RECORDS":
            malformed = _fmt_num(detail.get("malformed_count"))
            total = _fmt_num(detail.get("total_records"))
            indicator = str(detail.get("indicator_column") or "").strip()
            if malformed and total:
                text = f"{malformed} malformed of {total}"
                if indicator:
                    text += f" · column {indicator}"
                return _clip(text)
            return ""

        if ctype == "PARTITION_FRESHNESS":
            latest = str(detail.get("latest_available_date") or "").strip()
            lag = _fmt_num(detail.get("lag_days"))
            reason = str(detail.get("reason") or "").strip().upper()
            if reason == "DATA_STILL_ARRIVING":
                age = _fmt_num(detail.get("minutes_since_latest_arrival"), 1)
                settle = _fmt_num(detail.get("settle_minutes"), 0)
                if age:
                    return _clip(f"latest arrival {age} minute(s) ago · waiting for settle window ({settle} minute(s))")
                return _clip("latest arrival is recent · data may still be loading")
            if latest and lag:
                return _clip(f"latest {latest} · lag {lag} day(s)")
            return ""

        if ctype == "SCHEMA_CONFORMANCE":
            current = _fmt_num(detail.get("current_count"))
            expected = _fmt_num(detail.get("expected_count"))
            if current and expected:
                text = f"{current}/{expected} columns"
                added = _csv(detail.get("added_columns") or [], max_items=5)
                dropped = _csv(detail.get("dropped_columns") or [], max_items=5)
                changed = _csv(detail.get("type_changed_columns") or [], max_items=5)
                if added:
                    text += f" · added: {added}"
                if dropped:
                    text += f" · dropped: {dropped}"
                if changed:
                    text += f" · type changed: {changed}"
                return _clip(text)
            return ""

        if ctype == "CROSS_COLUMN_CONSISTENCY":
            broken = _fmt_num(detail.get("violation_rows"))
            rows = _fmt_num(detail.get("rows"))
            rule = str(detail.get("rule") or "").strip()
            empty = _fmt_num(detail.get("null_rule_rows"))
            examples = _csv(detail.get("examples") or [], max_items=3)
            if broken and rows and rule:
                text = f"{broken} of {rows} rows broke: {rule}"
                if empty:
                    text += f" · empty {empty}"
                if examples:
                    text += f" · e.g. {examples}"
                return _clip(text)
            return ""

        if ctype == "REFERENTIAL_INTEGRITY":
            ref = str(detail.get("ref_table") or "").strip()
            if ref:
                return _clip(f"ref_table {ref}")
            return ""

        if ctype == "FORMAT_PATTERN":
            pattern = str(detail.get("pattern_name") or "").strip()
            if pattern:
                return _clip(f"pattern {pattern}")
            return ""

        if ctype == "DISTRIBUTION_DRIFT":
            psi = _fmt_num(detail.get("psi"))
            if psi:
                return _clip(f"psi {psi}")
            return ""
    except Exception:
        return ""
    return ""
