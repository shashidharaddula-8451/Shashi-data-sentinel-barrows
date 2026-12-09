import pytest

from agent1.lib.baseline_engine import malformed_expr


@pytest.fixture(scope="module")
def spark():
    pyspark = pytest.importorskip("pyspark")
    SparkSession = pyspark.sql.SparkSession
    try:
        session = SparkSession.builder.master("local[1]").appName("malformed-expr-test").getOrCreate()
    except Exception as exc:  # pragma: no cover - environment-specific JVM setup
        pytest.skip(f"Spark runtime unavailable: {exc}")
    try:
        yield session
    finally:
        session.stop()


def test_malformed_expr_null_guard_and_invalid_json(spark):
    rows = [
        (None,),
        ('{"_landed_at":"x","_run_id":"y"}',),
        ('{"_landed_at":"x","budget":"abc"}',),
        ("not json",),
    ]
    df = spark.createDataFrame(rows, ["_rescued_data"])
    out = df.select(
        malformed_expr("_rescued_data", ["_landed_at", "_run_id"]).alias("is_malformed")
    ).collect()
    assert [bool(r["is_malformed"]) for r in out] == [False, False, True, True]
