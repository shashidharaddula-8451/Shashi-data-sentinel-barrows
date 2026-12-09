from __future__ import annotations

import json
import re
from datetime import date, datetime, time, timedelta
from typing import Dict, Iterable, List, Optional, Set
from zoneinfo import ZoneInfo

DAY_NAMES = [
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY",
]
WEEKDAYS = set(DAY_NAMES[:5])
SUPPORTED_FREQUENCIES = {"DAILY", "WEEKDAYS", "WEEKLY", "MONTHLY"}

TIMEZONE_LABELS = {
    "Asia/Kolkata": "India time",
    "UTC": "UTC",
    "America/New_York": "New York time",
    "America/Chicago": "Chicago time",
    "Europe/London": "London time",
}
IST_ZONE = ZoneInfo("Asia/Kolkata")

FIXED_SCHEDULE = {
    "schedule_enabled": True,
    "schedule_frequency": "DAILY",
    "schedule_days": [],
    # Daily bronze loads finish at ~05:10-05:16 UTC (00:16 EST / 01:16 EDT).
    # 02:00 New York time runs after the load in both winter and summer.
    "schedule_time": "02:00",
    "schedule_timezone": "America/New_York",
    "schedule_notify_on": "FAILURES_ONLY",
}

DEFAULTS = {
    **FIXED_SCHEDULE,
    "validation_lag_days": 1,
}


def _to_int(value, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _normalize_hour(value) -> int:
    return max(0, min(23, _to_int(value, 12)))


def _normalize_bool(value, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() not in {"0", "false", "no", "off", ""}


def _parse_days(value) -> List:
    if value is None:
        return []
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return parsed
        except Exception:
            pass
        return [part.strip() for part in raw.split(",") if part.strip()]
    return []


def _normalize_frequency(value) -> str:
    freq = str(value or "DAILY").strip().upper()
    return freq if freq in SUPPORTED_FREQUENCIES else "DAILY"


def _normalize_weekly_days(days: Iterable) -> List[str]:
    norm = []
    seen = set()
    for day in days:
        label = str(day or "").strip().upper()
        if label in DAY_NAMES and label not in seen:
            seen.add(label)
            norm.append(label)
    return norm


def _normalize_month_days(days: Iterable) -> List:
    norm = []
    seen = set()
    for day in days:
        text = str(day or "").strip().upper()
        if text == "LAST_DAY":
            if "LAST_DAY" not in seen:
                seen.add("LAST_DAY")
                norm.append("LAST_DAY")
            continue
        value = _to_int(day, 0)
        if 1 <= value <= 31 and value not in seen:
            seen.add(value)
            norm.append(value)
    numeric = sorted([d for d in norm if isinstance(d, int)])
    if "LAST_DAY" in norm:
        numeric.append("LAST_DAY")
    norm = numeric
    return norm


def _normalize_time(value, fallback_hour: int = 12) -> str:
    text = str(value or "").strip()
    if not text:
        return f"{fallback_hour:02d}:00"

    ampm_match = re.fullmatch(r"(\d{1,2})(?::(\d{1,2}))?\s*([AaPp][Mm])", text)
    if ampm_match:
        hour_12 = _to_int(ampm_match.group(1), -1)
        minute = _to_int(ampm_match.group(2), 0) if ampm_match.group(2) is not None else 0
        marker = ampm_match.group(3).upper()
        if 1 <= hour_12 <= 12 and 0 <= minute <= 59:
            if marker == "AM":
                hour = 0 if hour_12 == 12 else hour_12
            else:
                hour = 12 if hour_12 == 12 else hour_12 + 12
            return f"{hour:02d}:{minute:02d}"
        return "12:00"

    hour_match = re.fullmatch(r"(\d{1,2})", text)
    if hour_match:
        hour = _to_int(hour_match.group(1), -1)
        if 0 <= hour <= 23:
            return f"{hour:02d}:00"
        return "12:00"

    hm_match = re.fullmatch(r"(\d{1,2}):(\d{1,2})", text)
    if hm_match:
        hour = _to_int(hm_match.group(1), -1)
        minute = _to_int(hm_match.group(2), -1)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    return "12:00"


def normalize(config: Optional[Dict]) -> Dict:
    src = dict(config or {})
    out = dict(DEFAULTS)
    out["validation_lag_days"] = max(0, _to_int(src.get("validation_lag_days"), out["validation_lag_days"]))
    out.update(FIXED_SCHEDULE)
    return out


def _time_parts_from_config(config: Dict):
    normalized = _normalize_time(config.get("schedule_time", "12:00"))
    hour_text, minute_text = normalized.split(":", 1)
    hour = _normalize_hour(hour_text)
    minute = max(0, min(59, _to_int(minute_text, 0)))
    return hour, minute


def _target_timezone(config: Dict) -> ZoneInfo:
    return ZoneInfo(config.get("schedule_timezone", "Asia/Kolkata"))


def _to_local(now_dt: datetime, tz: ZoneInfo) -> datetime:
    if now_dt.tzinfo is None:
        return now_dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    return now_dt.astimezone(tz)


def _is_last_day(dt: date) -> bool:
    return (dt + timedelta(days=1)).month != dt.month


def _matches_frequency(local_date: date, config: Dict) -> bool:
    freq = config["schedule_frequency"]
    weekday = DAY_NAMES[local_date.weekday()]
    if freq == "DAILY":
        return True
    if freq == "WEEKDAYS":
        return weekday in WEEKDAYS
    if freq == "WEEKLY":
        return weekday in set(config.get("schedule_days", []))
    if freq == "MONTHLY":
        month_days = set(config.get("schedule_days", []))
        if local_date.day in month_days:
            return True
        if ("LAST_DAY" in month_days or 31 in month_days) and _is_last_day(local_date):
            return True
        return False
    return True


def _to_date_set(values: Optional[Iterable]) -> Set[date]:
    out: Set[date] = set()
    for val in values or []:
        if isinstance(val, date):
            out.add(val)
            continue
        text = str(val or "").strip()
        if not text:
            continue
        try:
            out.add(date.fromisoformat(text[:10]))
        except Exception:
            continue
    return out


def is_due(
    now_ist: datetime,
    config: Dict,
    validated_dates: Optional[Iterable] = None,
    business_date: Optional[date] = None,
) -> bool:
    cfg = normalize(config)
    if not cfg["schedule_enabled"]:
        return False

    tz = _target_timezone(cfg)
    local_now = _to_local(now_ist, tz)
    hour, minute = _time_parts_from_config(cfg)

    if not _matches_frequency(local_now.date(), cfg):
        return False
    if (local_now.hour, local_now.minute) < (hour, minute):
        return False

    target_date = business_date or (local_now.date() - timedelta(days=cfg["validation_lag_days"]))
    if target_date in _to_date_set(validated_dates):
        return False
    return True


def next_runs(now_ist: datetime, config: Dict, count: int = 3) -> List[datetime]:
    cfg = normalize(config)
    if not cfg["schedule_enabled"] or count <= 0:
        return []

    tz = _target_timezone(cfg)
    local_now = _to_local(now_ist, tz)
    hour, minute = _time_parts_from_config(cfg)
    run_at = time(hour=hour, minute=minute)

    runs: List[datetime] = []
    cursor = local_now.date()
    horizon_days = max(31, count * 14)

    for _ in range(horizon_days):
        if _matches_frequency(cursor, cfg):
            run_dt = datetime.combine(cursor, run_at, tzinfo=tz)
            if run_dt > local_now:
                runs.append(run_dt)
                if len(runs) >= count:
                    break
        cursor += timedelta(days=1)

    return runs


def dates_to_validate(today_ist: date, config: Dict, validation_date_override: Optional[str] = None) -> List[date]:
    cfg = normalize(config)
    lag = max(0, int(cfg["validation_lag_days"]))

    if validation_date_override:
        target = date.fromisoformat(str(validation_date_override)[:10])
    else:
        target = today_ist - timedelta(days=lag)

    return [target]


def _format_hour(hour: int, minute: int) -> str:
    suffix = "AM" if hour < 12 else "PM"
    hour12 = hour % 12 or 12
    return f"{hour12}:{minute:02d} {suffix}"


def describe(config: Dict) -> str:
    cfg = normalize(config)
    if not cfg["schedule_enabled"]:
        return "Paused"

    freq = cfg["schedule_frequency"]
    if freq == "WEEKDAYS":
        freq_text = "weekdays"
    elif freq == "WEEKLY":
        days = cfg.get("schedule_days") or []
        pretty = ", ".join(day.title() for day in days) if days else "selected days"
        freq_text = f"every week on {pretty}"
    elif freq == "MONTHLY":
        days = cfg.get("schedule_days") or []
        if days:
            labels = []
            for day in days:
                if str(day).upper() == "LAST_DAY" or int(day) == 31:
                    labels.append("31 (last day)")
                else:
                    labels.append(str(int(day)))
            freq_text = f"monthly on day {', '.join(labels)}"
        else:
            freq_text = "monthly"
    else:
        freq_text = "every day"

    hour, minute = _time_parts_from_config(cfg)
    tz_name = cfg["schedule_timezone"]
    tz_text = TIMEZONE_LABELS.get(tz_name, f"{tz_name} time")
    return f"Runs {freq_text} at {_format_hour(hour, minute)} {tz_text}"
