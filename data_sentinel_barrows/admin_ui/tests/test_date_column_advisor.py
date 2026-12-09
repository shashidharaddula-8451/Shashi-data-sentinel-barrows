from contextlib import nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
import sys
import threading
import time

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from components import date_column_advisor as advisor


def stats(days=60, rows=100, **extra):
    return {
        "days_with_rows": days, "rows_per_day": rows, "null_pct": 0.0,
        "future_pct": 0.0, "distinct_days_all": days, "weekday_pct": 20.0,
        "weekday": 2, "monthday_pct": 5.0, "monthday": 1, **extra,
    }


def recommend(columns, profiles, **kwargs):
    meta = advisor.Metadata(columns, size=1000)
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.example", meta, candidates, date(2026, 12, 1))
    return advisor.make_advice(candidates, profiles, meta, plan, **kwargs)


def test_measurement_coverage_wins_and_only_top_two_are_compared(monkeypatch):
    meta = advisor.Metadata({
        "__START_AT": "TIMESTAMP", "date": "DATE", "updated": "TIMESTAMP",
        "__END_AT": "TIMESTAMP",
    }, size=310 * 1024**2)
    queries = []

    def query(conn, sql, timeout, params=None):
        queries.append(sql)
        assert sql.count("FROM dev.config.example") == 1
        assert "`__END_AT` IS NULL" in sql
        return pd.DataFrame([
            {"candidate": "__START_AT", **stats(60, 1136)},
            {"candidate": "date", **stats(59, 1371)},
            {"candidate": "updated", **stats(60, 1136)},
        ])

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    monkeypatch.setattr(advisor, "_llm_reasoning", lambda *args, **kwargs: {
        "recommended_column": "__START_AT", "confidence": "HIGH", "reason": "Landing date"
    })
    result = advisor._profile(None, "dev.config.example", meta, advisor.candidates_for(meta),
                              "Asia/Kolkata", hard_deadline=time.perf_counter() + 3.0)
    assert result["recommended_column"] == "__START_AT"
    assert len(queries) == 1
    assert not any("EXPLAIN" in q or "LIMIT" in q for q in queries)
    assert "1,136 rows per day" in advisor.explanation(result)
    options = advisor.dropdown_options(result)
    assert [o["value"] for o in options] == ["__START_AT", "date", "updated", "__END_AT", advisor.NO_DATE]
    assert options[3]["disabled"] is True


def test_partition_metadata_and_partition_pruned_sql():
    meta = advisor.Metadata({"updated_at": "TIMESTAMP", "event_date": "DATE"},
                            partitions=["event_date"], size=20 * 1024**3)
    candidates = advisor.candidates_for(meta)
    assert advisor.metadata_pick(candidates, False) == "event_date"
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    sql = advisor.aggregate_sql(plan, candidates, date(2026, 12, 1))
    assert "`event_date` >= DATE '2026-10-02'" in sql
    assert "TABLESAMPLE" not in sql and "LIMIT" not in sql
    assert "day < DATE '2026-12-01'" in sql
    result = advisor.make_advice(candidates, {"event_date": stats()}, meta, plan)
    assert "selected recent partitions" in advisor.explanation(result)
    assert "TIMESTAMP AS OF" not in sql and "VERSION AS OF" not in sql


def test_snapshot_is_recommended_without_business_name_bias():
    result = recommend({"snapshot_date": "DATE", "created_at": "TIMESTAMP"},
                       {"snapshot_date": stats(60, 5000), "created_at": stats(20, 200)})
    assert result["recommended_column"] == "snapshot_date"


def test_scd2_tables_are_ranked_by_the_numbers_and_ties_go_to_start_at():
    meta = advisor.Metadata({
        "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP",
        "date": "DATE", "updated": "TIMESTAMP",
    })
    candidates = advisor.candidates_for(meta)
    assert advisor.metadata_pick(candidates, True) == "__START_AT"
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    result = advisor.make_advice(candidates, {
        "__START_AT": stats(40, 100),
        "date": stats(60, 4000),
        "updated": stats(60, 5000),
    }, meta, plan)
    # No SCD2 override: the column with the most data wins, even over __START_AT.
    assert result["recommended_column"] == "updated"
    # A tie between same-typed columns goes to __START_AT; a real DATE column would win first.
    same_type = advisor.Metadata({"__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "updated": "TIMESTAMP"})
    same_candidates = advisor.candidates_for(same_type)
    same_plan = advisor.read_plan("dev.config.events", same_type, same_candidates, date(2026, 12, 1))
    tied = advisor.make_advice(same_candidates, {
        "__START_AT": stats(60, 1000), "updated": stats(60, 1000),
    }, same_type, same_plan)
    assert tied["recommended_column"] == "__START_AT"
    typed = advisor.make_advice(candidates, {
        "__START_AT": stats(60, 1000), "date": stats(60, 1000), "updated": stats(60, 1000),
    }, meta, plan)
    assert typed["recommended_column"] == "date"


def test_business_date_warning_when_user_selects_date_on_scd2():
    meta = advisor.Metadata({
        "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP",
        "date": "DATE", "updated": "TIMESTAMP",
    })
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    result = advisor.make_advice(candidates, {
        "__START_AT": stats(60, 1500),
        "date": stats(40, 1500),
        "updated": stats(60, 1500),
    }, meta, plan)
    assert result["recommended_column"] == "__START_AT"
    note = advisor.explanation(result, selected="date")
    assert "Business date" in note and "only current rows count" in note


@pytest.mark.parametrize("kind,updates,warning", [
    ("MONTHLY", {"monthday_pct": 100.0, "weekday_pct": 50.0}, "monthly on the 1st"),
    ("WEEKLY", {"weekday_pct": 100.0}, "weekly on Mondays"),
])
def test_periodic_columns_have_warning_even_below_five_days(kind, updates, warning):
    result = recommend({"snapshot_date": "DATE"}, {"snapshot_date": stats(2, 5000, **updates)})
    assert result["recommended_column"] == "snapshot_date"
    assert result["columns"]["snapshot_date"]["grain"] == kind
    assert warning in result["warning"]
    assert "a daily schedule will find no new data on most days." in advisor.explanation(result)


@pytest.mark.parametrize("name,profile,reason", [
    ("birth_date", stats(3, 10, distinct_days_all=12000), "not an activity date"),
    ("expiry_date", stats(30, 10, future_pct=40), "replaced-row end marker"),
    ("event_date", stats(null_pct=50.01), "empty or not parseable"),
])
def test_excluded_columns_are_disabled(name, profile, reason):
    result = recommend({name: "DATE"}, {name: profile})
    option = advisor.dropdown_options(result)[0]
    assert option.get("disabled") is not True
    assert reason in option["label"]


def test_exclusion_boundaries_and_active_birth_dates():
    result = recommend({"birth_date": "DATE"}, {"birth_date": stats(20, null_pct=50, future_pct=5)})
    assert result["recommended_column"] == "birth_date"


@pytest.mark.parametrize("name", ["__END_AT", "valid_to", "end_date", "expires_at", "active_to"])
def test_end_markers_never_recommended(name):
    meta = advisor.Metadata({name: "DATE", "active_from": "DATE"})
    candidates = advisor.candidates_for(meta)
    assert candidates[0]["excluded"]
    assert advisor.metadata_pick(candidates, True) == "active_from"


@pytest.mark.parametrize("values,expected", [
    ([20261201, 20261130, None], "yyyymmdd"),
    ([20261201.0, 20261130.0, None], "yyyymmdd"),
    (["20261201", "20261130"], "yyyymmdd"),
    ([1796063400000, 1796149800000], "epoch_millis"),
    (["1796063400", "1796149800"], "epoch_seconds"),
    (["2026-12-01", "2026-11-30"], "iso_date"),
    (["2026-12-01T00:00:00Z", "2026-11-30 04:00:00"], "iso_timestamp"),
    ([None, None], None),
    (["2026-12-01"] * 9 + ["bad"], "iso_date"),
    (["2026-12-01"] * 8 + ["bad"] * 2, None),
])
def test_detect_formats(values, expected):
    assert advisor.detect_format(values) == expected


def test_no_usable_dates_and_irregular_grain():
    result = recommend({"event_date": "DATE"}, {"event_date": stats(4)})
    assert result["recommended_column"] == advisor.NO_DATE
    assert result["columns"]["event_date"]["grain"] == "IRREGULAR"
    assert "table-level checks only" in advisor.explanation(result)
    assert recommend({}, {})["recommended_column"] == advisor.NO_DATE


def test_ties_use_storage_then_type_then_nulls_then_start_at():
    meta = advisor.Metadata({"date": "DATE", "__START_AT": "TIMESTAMP", "updated": "TIMESTAMP"},
                            clustering=["updated"])
    candidates = advisor.candidates_for(meta)
    profiles = {c["name"]: stats() for c in candidates}
    assert advisor.rank_candidates(candidates, profiles) == ["updated", "date", "__START_AT"]
    candidates[2]["clustering"] = False
    assert advisor.rank_candidates(candidates, profiles) == ["date", "__START_AT", "updated"]
    profiles["__START_AT"]["null_pct"] = 1
    assert advisor.rank_candidates(candidates, profiles) == ["date", "updated", "__START_AT"]


def test_candidate_cap_does_not_reorder_dropdown():
    meta = advisor.Metadata({**{f"event_date_{i}": "STRING" for i in range(10)},
                             "actual_date": "DATE", "partition_day": "INT"},
                            partitions=["partition_day"])
    candidates = advisor.candidates_for(meta)
    assert [c["name"] for c in candidates] == list(meta.columns)
    profiled = {c["name"] for c in candidates if c["profiled"]}
    assert len(profiled) == 12 and {"actual_date", "partition_day"} <= profiled


def test_large_tables_sampling_and_unknown_row_count():
    assert advisor.sample_percent(advisor.Metadata({}, rows=100_000_000, size=50 * 1024**3)) == 5
    assert advisor.sample_percent(advisor.Metadata({}, size=20_000_000_000)) == 5
    assert advisor.sample_percent(advisor.Metadata({}, size=1024**3)) == 100
    assert advisor.sample_percent(advisor.Metadata({}, rows=20_000_000)) == 100


def test_single_aggregate_query_parses_string_int_without_format_sample(monkeypatch):
    for is_view in (False, True):
        meta = advisor.Metadata({"day_int": "INT", "event_ts": "BIGINT"}, is_view=is_view, size=1000)
        seen = []

        def query(conn, sql, timeout, params=None):
            seen.append(sql)
            assert "'yyyyMMdd'" in sql
            assert "TABLESAMPLE (1000 ROWS)" not in sql
            assert " LIMIT 1000" not in sql
            return pd.DataFrame([{"candidate": "day_int", **stats()},
                                 {"candidate": "event_ts", **stats()}])

        monkeypatch.setattr(advisor, "query_with_timeout", query)
        monkeypatch.setattr(advisor, "_llm_reasoning", lambda *args, **kwargs: {"recommended_column": "day_int", "reason": "Rows on 60 days."})
        advisor._profile(None, "dev.config.events", meta, advisor.candidates_for(meta),
                         "Asia/Kolkata", hard_deadline=time.perf_counter() + 3.0)
        assert len(seen) == 1
        if is_view:
            assert all("TABLESAMPLE" not in q for q in seen)


def test_retry_timeout_retries_once_with_half_sample(monkeypatch):
    meta = advisor.Metadata({"event_date": "DATE", "updated": "TIMESTAMP"}, size=100_000_000_000,
                            rows=100_000_000, format="delta")
    seen = []

    def query(conn, sql, timeout, params=None):
        seen.append((sql, timeout))
        raise TimeoutError("Three second statement")

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    with pytest.raises(TimeoutError):
        advisor._profile(None, "dev.config.events", meta, advisor.candidates_for(meta),
                         "Asia/Kolkata", hard_deadline=time.perf_counter() + 3.0)
    assert len(seen) == 2
    assert all(timeout == 2.0 for _, timeout in seen)
    assert "TABLESAMPLE (5.000000 PERCENT)" in seen[0][0]
    assert "TABLESAMPLE (2.500000 PERCENT)" in seen[1][0]


@pytest.fixture
def worker_environment(monkeypatch):
    advisor._CACHE.clear()
    monkeypatch.setattr(advisor, "get_connection", lambda **kwargs: nullcontext(None))
    monkeypatch.setattr(advisor, "_cache_read", lambda *args: None)
    monkeypatch.setattr(advisor, "_cache_write", lambda *args: None)
    monkeypatch.setattr(advisor, "load_metadata", lambda *args: advisor.Metadata(
        {"__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "event_date": "DATE"}, size=1000
    ))


def wait_done(request_id):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        result = advisor.poll_advice(request_id)
        if not result["pending"]:
            return result
        time.sleep(0.01)
    pytest.fail("Background advice did not finish")


def test_three_second_query_returns_metadata_under_half_second_and_updates_store(worker_environment, monkeypatch):
    def query(conn, sql, timeout, params=None):
        time.sleep(3)
        return pd.DataFrame([{"candidate": "event_date", **stats()}])

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    started = time.monotonic()
    initial = advisor.request_advice("dev.config.slow", force=True)
    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert initial["pending"] and initial["checking"]
    result = wait_done(initial["request_id"])
    assert not result["checking"]


def test_modify_mode_never_profiles_until_check_again(worker_environment, monkeypatch):
    calls = []

    def profile(*args, **kwargs):
        calls.append(True)
        return recommend({"event_date": "DATE"}, {"event_date": stats()})

    monkeypatch.setattr(advisor, "_profile", profile)
    metadata = {"mode": "modify", "date_column": "saved_date", "top_level_schema": {"saved_date": "DATE"}}
    initial = advisor.request_advice("dev.config.saved", metadata)
    assert wait_done(initial["request_id"])["recommended_column"] == "saved_date"
    assert calls == []
    initial = advisor.request_advice("dev.config.saved", metadata, force=True)
    result = wait_done(initial["request_id"])
    assert calls == [True] and result["recheck"] is True


def test_memory_cache_returns_without_any_query(worker_environment, monkeypatch):
    result = recommend({"event_date": "DATE"}, {"event_date": stats()})
    result["version"] = advisor._ADVICE_VERSION
    advisor._CACHE[("dev.config.cached", advisor.DEFAULT_TIMEZONE)] = (time.time(), result)
    monkeypatch.setattr(advisor, "get_connection", lambda **kwargs: pytest.fail("Cache opened a connection"))
    started = time.monotonic()
    advice = advisor.request_advice("dev.config.cached")
    assert time.monotonic() - started < 0.3
    assert advice["source"] == "cache" and advice["recommended_column"] == "event_date"


def test_persistent_cache_expiry_timezone_and_append_only(monkeypatch):
    advice = recommend({"event_date": "DATE"}, {"event_date": stats()})
    advice.update(timezone="Asia/Kolkata", version=advisor._ADVICE_VERSION)
    row = {"profiled_at": datetime.now(timezone.utc), "profile_json": json.dumps(advice)}
    monkeypatch.setattr(advisor, "query_with_timeout", lambda *args: pd.DataFrame([row]))
    assert advisor._cache_read(None, "dev.config.events", "Asia/Kolkata")["recommended_column"] == "event_date"
    assert advisor._cache_read(None, "dev.config.events", "UTC") is None
    row["profiled_at"] -= timedelta(days=8)
    assert advisor._cache_read(None, "dev.config.events", "Asia/Kolkata") is None
    writes = []
    monkeypatch.setattr(advisor, "execute_write", lambda sql, params, conn: writes.append((sql, params)))
    advisor._cache_write(None, "prd.source.events", advice, 123)
    assert writes[0][0].strip().startswith(f"INSERT INTO {advisor.CACHE_TABLE}")
    assert writes[0][1]["fqn"] == "prd.source.events"
    assert all(word not in writes[0][0] for word in ("DELETE", "DROP", "TRUNCATE", "VACUUM", "REPLACE"))


def test_cache_write_serializes_decimal_values(monkeypatch):
    advice = recommend({"event_date": "DATE"}, {"event_date": stats()})
    advice["columns"]["event_date"]["null_pct"] = Decimal("1.25")
    payloads = []
    monkeypatch.setattr(advisor, "execute_write", lambda _sql, params, conn: payloads.append(params["profile"]))
    advisor._cache_write(None, "dev.config.decimal", advice, 10)
    parsed = json.loads(payloads[0])
    assert parsed["columns"]["event_date"]["null_pct"] == 1.25


def test_sql_connector_timeout_cancels_the_executing_cursor():
    cancelled = threading.Event()

    class Cursor:
        description = [("value",)]

        def execute(self, sql):
            assert cancelled.wait(1)
            raise RuntimeError("cancelled")

        def cancel(self):
            cancelled.set()

    class Connection:
        def cursor(self):
            return nullcontext(Cursor())

    with pytest.raises(TimeoutError):
        advisor.query_with_timeout(Connection(), "SELECT 1", 0.02)
    assert cancelled.is_set()


def test_profile_failure_keeps_metadata_and_is_not_cached(worker_environment, monkeypatch, caplog):
    def fail(*args, **kwargs):
        raise RuntimeError("warehouse unavailable")

    monkeypatch.setattr(advisor, "_profile", fail)
    monkeypatch.setattr(advisor, "_load_columns_from_describe_table", lambda *args, **kwargs: {
        "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "event_date": "DATE"
    })
    initial = advisor.request_advice("dev.config.failure", force=True)
    result = wait_done(initial["request_id"])
    assert result["recommended_column"] == "__START_AT"
    assert not result["checking"] and "Could not check the data" in result.get("reason", "")
    assert ("dev.config.failure", advisor.DEFAULT_TIMEZONE) not in advisor._CACHE
    assert "Date recommendation failed" in caplog.text


def test_key_failure_does_not_replace_date_result(worker_environment, monkeypatch, caplog):
    monkeypatch.setattr(advisor, "_profile", lambda *args, **kwargs: recommend(
        {"snapshot_date": "DATE"}, {"snapshot_date": stats()}
    ))

    def fail(*args):
        raise RuntimeError("key service unavailable")

    initial = advisor.request_advice("dev.config.key_failure", force=True, enrich=fail)
    result = wait_done(initial["request_id"])
    assert result["recommended_column"] == "snapshot_date"
    assert "Key recommendation unavailable" in result["key_advice"]["message"]
    assert "Background key advice failed" in caplog.text


def test_metadata_skips_detail_for_views_and_resolves_only_transparent_views(monkeypatch):
    queries = []

    def query(conn, sql, timeout, params=None):
        del conn, timeout
        queries.append((sql, params))
        if ".information_schema.tables" in sql:
            assert "table_name = :table_name" in sql and "view_definition" not in sql
            table_name = (params or {}).get("table_name")
            table_type = "VIEW" if table_name in {"filtered", "transparent"} else "MANAGED"
            return pd.DataFrame([{"table_type": table_type}])
        if ".information_schema.views" in sql:
            assert "table_name = :table_name" in sql
            table_name = (params or {}).get("table_name")
            return pd.DataFrame([{
                "view_definition": "SELECT * FROM dev.config.base" if table_name == "transparent"
                else "SELECT * FROM dev.config.base WHERE active = true",
            }])
        if sql.startswith("DESCRIBE DETAIL"):
            return pd.DataFrame([{"format": "delta", "partitionColumns": ["event_date"],
                                  "clusteringColumns": None, "sizeInBytes": 1000}])
        return pd.DataFrame([["event_date", "DATE"], ["# Partition Information", ""]])

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    meta = advisor.load_metadata(None, "dev.config.filtered")
    assert not meta.is_view
    assert any("DESCRIBE DETAIL" in q for q, _ in queries)


def test_schedule_timezone_is_used_by_connection_and_window(worker_environment, monkeypatch):
    seen = []
    real_datetime = datetime

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 12, 1, 23, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(advisor, "datetime", Clock)
    monkeypatch.setattr(advisor, "get_connection",
                        lambda **kwargs: seen.append(kwargs) or nullcontext(None))

    def query(conn, sql, timeout, params=None):
        assert "day < DATE '2026-12-02'" in sql
        assert "day >= DATE '2026-10-03'" in sql
        return pd.DataFrame([{"candidate": "event_date", **stats()}])

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    initial = advisor.request_advice("dev.config.timezone", {"schedule_timezone": "Asia/Kolkata"}, force=True)
    assert wait_done(initial["request_id"])["recommended_column"] == "event_date"
    assert seen == [{"session_configuration": {"TIMEZONE": "Asia/Kolkata"}}]


def _campaign_describe_rows():
    return pd.DataFrame([
        ["id", "STRING"],
        ["created", "STRING"],
        ["updated", "STRING"],
        ["partnerId", "STRING"],
        ["name", "STRING"],
        ["budget", "DOUBLE"],
        ["start", "STRING"],
        ["end", "STRING"],
        ["accounts", "STRING"],
        ["contributors", "STRING"],
        ["contacts", "STRING"],
        ["status", "STRING"],
        ["products", "STRING"],
        ["meta", "STRING"],
        ["test", "BOOLEAN"],
        ["_rescued_data", "STRING"],
        ["__START_AT", "TIMESTAMP"],
        ["__END_AT", "TIMESTAMP"],
        ["# Partition Information", ""],
    ])


def test_streaming_metadata_never_uses_describe_table_extended(monkeypatch):
    seen = []

    def query(conn, sql, timeout, params=None):
        del conn, timeout
        seen.append((sql, params))
        if "DESCRIBE TABLE EXTENDED" in sql:
            raise TimeoutError("Streaming refresh information timed out")
        if sql.startswith("DESCRIBE TABLE "):
            return _campaign_describe_rows()
        if ".information_schema.tables" in sql:
            assert params == {"table_schema": "exposure_data_asset", "table_name": "bronze_barrows_campaign"}
            return pd.DataFrame([{"table_type": "STREAMING_TABLE"}])
        if ".information_schema.views" in sql:
            return pd.DataFrame([{"view_definition": None}])
        if sql.startswith("DESCRIBE DETAIL "):
            return pd.DataFrame([{
                "partitionColumns": None, "clusteringColumns": None,
                "sizeInBytes": 310 * 1024**2, "numRows": 1_000_000, "format": "delta",
            }])
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    meta = advisor.load_metadata(None, "comms_media_prd.exposure_data_asset.bronze_barrows_campaign")
    candidates = advisor.candidates_for(meta)
    by_name = {c["name"]: c for c in candidates}
    for name in ("created", "updated", "start", "end", "__START_AT"):
        assert name in by_name
    assert by_name["__END_AT"]["excluded"] == "replaced-row end marker"
    assert advisor.metadata_pick(candidates, bool(meta.end_column)) == "__START_AT"
    assert not any("DESCRIBE TABLE EXTENDED" in sql for sql, _ in seen)


def test_future_date_columns_stay_enabled_except_end_at():
    result = recommend(
        {"start": "STRING", "end": "STRING", "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP"},
        {"start": stats(40, future_pct=30), "end": stats(40, future_pct=40), "__START_AT": stats(60), "__END_AT": stats(0)}
    )
    opts = {o["value"]: o for o in advisor.dropdown_options(result)}
    assert opts["start"].get("disabled") is not True
    assert opts["end"].get("disabled") is not True
    assert opts["__START_AT"].get("disabled") is not True
    assert opts["__END_AT"].get("disabled") is True


def test_worker_fallback_publishes_candidates_when_load_metadata_fails(monkeypatch):
    advisor._CACHE.clear()
    monkeypatch.setattr(advisor, "get_connection", lambda **kwargs: nullcontext(None))
    monkeypatch.setattr(advisor, "_cache_read", lambda *args: None)
    monkeypatch.setattr(advisor, "_cache_write", lambda *args: None)
    monkeypatch.setattr(advisor, "load_metadata", lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError("timeout")))
    monkeypatch.setattr(advisor, "_load_columns_from_describe_table", lambda *args, **kwargs: {
        "id": "STRING", "created": "STRING", "updated": "STRING", "start": "STRING", "__START_AT": "TIMESTAMP",
        "__END_AT": "TIMESTAMP",
    })
    initial = advisor.request_advice("dev.config.fallback", force=True)
    advice = wait_done(initial["request_id"])
    assert advice["candidates"]
    assert advice["recommended_column"] not in (None, advisor.NO_DATE)


def test_worker_uses_timezone_session_key_not_spark_timezone_key(monkeypatch):
    seen = []

    def fake_connection(**kwargs):
        seen.append(kwargs)
        return nullcontext(None)

    monkeypatch.setattr(advisor, "get_connection", fake_connection)
    monkeypatch.setattr(advisor, "_cache_read", lambda *args: None)
    monkeypatch.setattr(advisor, "_cache_write", lambda *args: None)
    monkeypatch.setattr(advisor, "load_metadata", lambda *args: advisor.Metadata(
        {"__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "event_date": "DATE"}, size=1000
    ))
    monkeypatch.setattr(advisor, "_profile", lambda *args, **kwargs: recommend({"event_date": "DATE"}, {"event_date": stats()}))
    initial = advisor.request_advice("dev.config.timezone_key", force=True)
    wait_done(initial["request_id"])
    assert seen
    assert all("spark.sql.session.timeZone" not in (item.get("session_configuration") or {}) for item in seen)
    assert any((item.get("session_configuration") or {}).get("TIMEZONE") == "Asia/Kolkata" for item in seen)


def test_aggregate_timeout_raises_after_retry(monkeypatch):
    meta = advisor.Metadata(
        {"created": "STRING", "updated": "STRING", "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP"},
        size=310 * 1024**2,
    )

    def query(conn, sql, timeout, params=None):
        del conn, timeout, params
        raise TimeoutError("aggregate timeout")

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    with pytest.raises(TimeoutError):
        advisor._profile(None, "dev.config.sample_timeout", meta, advisor.candidates_for(meta), "Asia/Kolkata", hard_deadline=time.perf_counter() + 3.0)


@pytest.mark.parametrize("llm_result,expected_source", [
    (RuntimeError("timeout"), "rules"),
    ({"recommended_column": "unknown_col", "confidence": "HIGH", "reason": "bad"}, "rules"),
    ({"recommended_column": "__START_AT", "confidence": "HIGH", "reason": "rows on 60 days"}, "AI"),
])
def test_llm_fallbacks_and_sources(monkeypatch, llm_result, expected_source):
    meta = advisor.Metadata(
        {"__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "date": "DATE"},
        size=310 * 1024**2,
    )

    def query(conn, sql, timeout, params=None):
        del conn, timeout, params
        if "WITH parsed AS" in sql:
            return pd.DataFrame([{"candidate": "__START_AT", **stats(60, 1000)}, {"candidate": "date", **stats(60, 2000)}])
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    if isinstance(llm_result, Exception):
        monkeypatch.setattr(advisor, "_llm_reasoning", lambda *args, **kwargs: (_ for _ in ()).throw(llm_result))
    else:
        monkeypatch.setattr(advisor, "_llm_reasoning", lambda *args, **kwargs: llm_result)

    advice = advisor._profile(
        None, "dev.config.llm", meta, advisor.candidates_for(meta), "Asia/Kolkata",
        hard_deadline=time.perf_counter() + 3.0
    )
    assert advice["recommended_column"] == ("__START_AT" if expected_source == "AI" else "date")
    assert advice["source"] == expected_source


def test_worker_retries_with_fresh_connection_when_first_connection_fails(monkeypatch):
    calls = {"count": 0}

    def fake_connection(**kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("session configuration rejected")
        return nullcontext(None)

    monkeypatch.setattr(advisor, "get_connection", fake_connection)
    monkeypatch.setattr(advisor, "_load_columns_from_describe_table", lambda *args, **kwargs: {
        "id": "STRING", "created": "STRING", "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP",
    })
    initial = advisor.request_advice("dev.config.connection_fail", force=True)
    advice = wait_done(initial["request_id"])
    assert calls["count"] >= 2
    assert advice["candidates"]
    assert advice["recommended_column"] not in (None, advisor.NO_DATE)
    assert advice.get("error")


@pytest.mark.skipif(not os.environ.get("DATABRICKS_HTTP_PATH"), reason="No Databricks warehouse HTTP path configured")
def test_request_advice_integration_campaign_table():
    initial = advisor.request_advice("comms_media_prd.exposure_data_asset.bronze_barrows_campaign", force=True)
    end = time.monotonic() + 90
    advice = initial
    while advice.get("pending") and time.monotonic() < end:
        time.sleep(1)
        advice = advisor.poll_advice(initial["request_id"])
    assert not advice.get("pending")
    assert not advice.get("error")
    assert advice.get("candidates")
    by_name = {c["name"]: c for c in advice["candidates"]}
    for name in ("created", "updated", "start", "end", "__START_AT"):
        assert name in by_name
    assert by_name["__END_AT"].get("excluded") == "replaced-row end marker"
    disabled = {o["value"] for o in advisor.dropdown_options(advice) if o.get("disabled")}
    assert "__END_AT" in disabled
    assert advice.get("recommended_column") not in (None, advisor.NO_DATE)
    assert advice.get("source") != "metadata"
    assert len(advisor.dropdown_options(advice)) > 1


def test_onboarding_layout_step_loading_targets_step_content(monkeypatch):
    import dash
    import importlib
    monkeypatch.setattr(dash, "register_page", lambda *args, **kwargs: None)
    onboarding = importlib.import_module("pages.onboarding")

    def walk(node):
        if node is None:
            return
        yield node
        children = getattr(node, "children", None)
        if isinstance(children, (list, tuple)):
            for child in children:
                yield from walk(child)
        elif children is not None:
            yield from walk(children)

    loading = next((n for n in walk(onboarding.layout()) if getattr(n, "id", None) == "ob-step-loading"), None)
    assert loading is not None
    assert getattr(loading, "target_components", None) == {"ob-step-content": "children"}


def _detail_advice(columns, profiles):
    meta = advisor.Metadata(columns, size=1000)
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    return advisor.make_advice(candidates, profiles, meta, plan)


def test_selected_column_shows_own_facts_and_why_top_pick_ranks_first():
    advice = _detail_advice(
        {"id": "BIGINT", "created": "TIMESTAMP", "updated": "TIMESTAMP"},
        {"id": stats(10, 50), "created": stats(32, 3), "updated": stats(60, 120)},
    )
    assert advice["recommended_column"] == "updated"
    detail = advisor.selected_column_detail(advice, "created")
    assert detail["status"] == "Acceptable"
    assert "created: rows on 32 of the last 60 days, about 3 rows per day" in detail["facts"]
    assert "Top pick updated: rows on 60 of the last 60 days" in detail["top_line"]
    assert "more of the last 60 days (60 vs 32)" in detail["comparison"]
    assert detail["problems"] == []


def test_selected_column_with_many_future_dates_is_not_recommended():
    advice = _detail_advice(
        {"id": "BIGINT", "created": "TIMESTAMP", "ship_date": "DATE"},
        {"id": stats(10, 50), "created": stats(60, 100), "ship_date": stats(40, 100, future_pct=19.6)},
    )
    detail = advisor.selected_column_detail(advice, "ship_date")
    assert detail["status"] == "Not recommended"
    assert any("19.6% of its dates are in the future" in p for p in detail["problems"])


def test_selected_column_future_dates_at_limit_stay_acceptable():
    advice = _detail_advice(
        {"id": "BIGINT", "created": "TIMESTAMP", "ship_date": "DATE"},
        {"id": stats(10, 50), "created": stats(60, 100), "ship_date": stats(40, 100, future_pct=10.0)},
    )
    assert advisor.selected_column_detail(advice, "ship_date")["status"] == "Acceptable"


def test_selected_column_with_under_five_days_is_not_recommended_but_weekly_is_exempt():
    advice = _detail_advice(
        {"id": "BIGINT", "created": "TIMESTAMP", "sparse": "TIMESTAMP", "weekly": "TIMESTAMP"},
        {
            "id": stats(10, 50), "created": stats(60, 100), "sparse": stats(3, 100),
            "weekly": stats(3, 100, weekday_pct=100.0),
        },
    )
    sparse = advisor.selected_column_detail(advice, "sparse")
    assert sparse["status"] == "Not recommended"
    assert any("only 3 of the last 60 days" in p for p in sparse["problems"])
    assert advisor.selected_column_detail(advice, "weekly")["status"] == "Acceptable"


def test_selected_column_without_measurements_says_so():
    advice = _detail_advice(
        {"id": "BIGINT", "created": "TIMESTAMP"},
        {"id": stats(10, 50), "created": stats(60, 100)},
    )
    advice["columns"]["id"] = {}
    detail = advisor.selected_column_detail(advice, "id")
    assert "no row counts were measured" in detail["facts"]


def test_selected_column_tied_with_top_pick_says_numbers_cannot_separate_them():
    meta = advisor.Metadata({
        "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "updated": "TIMESTAMP", "created": "TIMESTAMP",
    })
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    profiles = {"__START_AT": stats(24, 2), "updated": stats(24, 2, same_as="__START_AT"), "created": stats(24, 2)}
    advice = advisor.make_advice(candidates, profiles, meta, plan)
    assert advice["recommended_column"] == "__START_AT"
    same = advisor.selected_column_detail(advice, "updated")
    assert "same numbers as __START_AT" in same["comparison"] and "tie-breakers" in same["comparison"]
    level = advisor.selected_column_detail(advice, "created")
    assert "level on the numbers (24 vs 24 days" in level["comparison"]
    assert same["status"] == "Acceptable"


def _partition_advice(partition_stats, other_stats, **kwargs):
    meta = advisor.Metadata(
        {"id": "BIGINT", "load_date": "DATE", "event_date": "DATE"},
        partitions=["load_date"], size=1000,
    )
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    return advisor.make_advice(
        candidates, {"load_date": partition_stats, "event_date": other_stats}, meta, plan, **kwargs
    )


def test_partition_date_column_is_preferred_when_it_covers_enough_days():
    # 50 >= 80% of 60, so the partition column wins although event_date has more days and rows.
    advice = _partition_advice(stats(50, 100), stats(60, 500))
    assert advice["recommended_column"] == "load_date"
    assert "partition column" in advice["reason"]
    detail = advisor.selected_column_detail(advice, "event_date")
    assert "table's partition column" in detail["comparison"]
    assert detail["status"] == "Acceptable"


def test_partition_date_column_loses_when_coverage_is_too_low_or_it_has_hard_problems():
    assert _partition_advice(stats(40, 100), stats(60, 500))["recommended_column"] == "event_date"
    assert _partition_advice(stats(60, 100, future_pct=25.0), stats(60, 50))["recommended_column"] == "event_date"
    assert _partition_advice(stats(3, 100), stats(60, 50))["recommended_column"] == "event_date"


def test_clustering_column_is_preferred_like_a_partition_column():
    meta = advisor.Metadata({"id": "BIGINT", "load_date": "DATE", "event_date": "DATE"}, clustering=["load_date"], size=1000)
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    advice = advisor.make_advice(candidates, {"load_date": stats(55, 100), "event_date": stats(60, 500)}, meta, plan)
    assert advice["recommended_column"] == "load_date"
    assert "clustering column" in advice["reason"]


def test_column_with_many_future_dates_is_never_recommended():
    advice = _detail_advice(
        {"id": "BIGINT", "created": "TIMESTAMP", "ship_date": "DATE"},
        {"id": stats(10, 50), "created": stats(30, 100), "ship_date": stats(60, 500, future_pct=19.6)},
    )
    assert advice["recommended_column"] == "created"


def test_scd2_reason_does_not_claim_landing_time():
    meta = advisor.Metadata({"__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP"}, size=1000)
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 1))
    advice = advisor.make_advice(candidates, {"__START_AT": stats(60, 100)}, meta, plan)
    assert advice["recommended_column"] == "__START_AT"
    assert "became current" in advice["reason"] and "landed" not in advice["reason"].lower()



def test_real_measurement_numbers_pick_start_at_by_days_then_rows():
    # Numbers measured on bronze_barrows_measurement (2026-12-03): __START_AT equals updated row for row.
    meta = advisor.Metadata(
        {"__START_AT": "STRING", "__END_AT": "STRING", "updated": "STRING", "date": "STRING"}, size=312 * 1024**2
    )
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("c.s.measurement", meta, candidates, date(2026, 12, 3))
    advice = advisor.make_advice(candidates, {
        "__START_AT": stats(60, 1121), "updated": stats(60, 1121), "date": stats(59, 1334),
    }, meta, plan)
    assert advice["recommended_column"] == "__START_AT"
    assert "more of the last 60 days (60 vs 59)" in advisor.selected_column_detail(advice, "date")["comparison"]


def test_template_reason_names_partition_clustering_and_scd2_pick():
    meta = advisor.Metadata({"load_date": "DATE", "__START_AT": "STRING", "__END_AT": "STRING"}, partitions=["load_date"])
    candidates = advisor.candidates_for(meta)
    assert "partition column" in advisor._pick_kind_note("load_date", candidates, meta)
    assert "SCD2 sequence value" in advisor._pick_kind_note("__START_AT", candidates, meta)
    assert advisor._pick_kind_note("other", candidates, meta) == ""


def _scd2_advice(profiles):
    meta = advisor.Metadata({
        "__START_AT": "STRING", "__END_AT": "STRING", "updated": "STRING", "created": "STRING",
    })
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("dev.config.events", meta, candidates, date(2026, 12, 3))
    return advisor.make_advice(candidates, profiles, meta, plan)


def test_tied_columns_are_all_recommended():
    advice = _scd2_advice({"__START_AT": stats(24, 2), "updated": stats(24, 2), "created": stats(19, 1)})
    assert advice["recommended_column"] == "__START_AT"
    assert advice["recommended_also"] == ["updated"]
    assert advice["columns"]["updated"]["verdict"] == "RECOMMENDED"
    assert advice["columns"]["created"]["verdict"] == "ACCEPTABLE"
    labels = {o["value"]: o["label"] for o in advisor.dropdown_options(advice)}
    assert labels["__START_AT"].endswith("recommended") and labels["updated"].endswith("recommended")
    assert "recommended" not in labels["created"]


def test_columns_that_are_not_level_or_have_hard_problems_are_not_tied():
    advice = _scd2_advice({"__START_AT": stats(24, 2), "updated": stats(24, 3), "created": stats(24, 2, future_pct=30.0)})
    assert advice["recommended_also"] == []


def test_mark_recommended_clears_a_stale_verdict_when_the_pick_changes():
    advice = _scd2_advice({"__START_AT": stats(24, 2), "updated": stats(10, 2), "created": stats(10, 1)})
    assert advice["columns"]["__START_AT"]["verdict"] == "RECOMMENDED"
    advice["recommended_column"] = "updated"
    advisor.mark_recommended(advice)
    assert advice["columns"]["updated"]["verdict"] == "RECOMMENDED"
    assert advice["columns"]["__START_AT"]["verdict"] == "ACCEPTABLE"


def test_reason_is_built_from_numbers_never_from_ai_text(monkeypatch):
    meta = advisor.Metadata({"__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "updated": "TIMESTAMP"}, size=310 * 1024**2)

    def query(conn, sql, timeout, params=None):
        return pd.DataFrame([{"candidate": "__START_AT", **stats(24, 2)}, {"candidate": "updated", **stats(24, 2)}])

    monkeypatch.setattr(advisor, "query_with_timeout", query)
    monkeypatch.setattr(advisor, "_llm_reasoning", lambda *a, **k: {
        "recommended_column": "__START_AT", "reason": "24 days, the clear landing timestamp",
    })
    advice = advisor._profile(None, "dev.config.llm", meta, advisor.candidates_for(meta), "Asia/Kolkata",
                              hard_deadline=time.perf_counter() + 3.0)
    assert "landing" not in advice["reason"].lower()
    assert "updated" not in advice["reason"] and "tie" not in advice["reason"]
    assert "became current" in advice["reason"]
    assert advice["recommended_also"] == ["updated"]
    assert "updated has about 2 rows per day" in advisor.reason_for(advice, "updated")
