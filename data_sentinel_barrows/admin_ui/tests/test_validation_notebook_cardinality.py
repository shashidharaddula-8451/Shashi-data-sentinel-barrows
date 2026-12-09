import ast
import json
from pathlib import Path

import pytest


def _validation_notebook_source() -> str:
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/02_validation_agent.ipynb"
    nb = json.loads(nb_path.read_text())
    return "\n".join(
        "".join(cell.get("source", []))
        for cell in nb.get("cells", [])
        if cell.get("cell_type") == "code"
    )


def _load_decide_cardinality():
    src = _validation_notebook_source()
    mod = ast.parse(src)
    fn_src = None
    for node in mod.body:
        if isinstance(node, ast.FunctionDef) and node.name == "decide_cardinality":
            fn_src = ast.get_source_segment(src, node)
            break
    assert fn_src, "decide_cardinality not found in 02_validation_agent.ipynb"
    ns = {
        "STATUS_PASS": "PASS",
        "STATUS_INFO": "INFO",
        "STATUS_WARNING": "WARNING",
        "STATUS_CRITICAL": "CRITICAL",
        "STATUS_ERROR": "ERROR",
    }
    exec(fn_src, ns)  # noqa: S102
    return ns["decide_cardinality"]


@pytest.fixture(scope="module")
def spark():
    pyspark = pytest.importorskip("pyspark")
    SparkSession = pyspark.sql.SparkSession
    try:
        session = SparkSession.builder.master("local[1]").appName("cardinality-null-test").getOrCreate()
    except Exception as exc:  # pragma: no cover - environment-specific JVM setup
        pytest.skip(f"Spark runtime unavailable: {exc}")
    try:
        yield session
    finally:
        session.stop()


@pytest.mark.parametrize(
    "current,mean,bmin,bmax,warn,crit,expected_status,expected_reason",
    [
        (4, 1.48, 0, 6, 20, 50, "PASS", "WITHIN_HISTORICAL_RANGE"),
        (27, 22.29, 11, 40, 20, 50, "PASS", "WITHIN_HISTORICAL_RANGE"),
        (12, 6.55, 4, 12, 20, 50, "PASS", "WITHIN_HISTORICAL_RANGE"),
        (1, 0.32, 0, 2, 20, 50, "PASS", "WITHIN_HISTORICAL_RANGE"),
        (13, 6.55, 4, 12, 20, 50, "PASS", "BELOW_MIN_ABS_CHANGE"),
        (60, 22.29, 11, 40, 20, 50, "CRITICAL", "DEVIATION"),
        (0, 0, 0, 0, 20, 50, "PASS", "WITHIN_HISTORICAL_RANGE"),
    ],
)
def test_decide_cardinality_matrix(current, mean, bmin, bmax, warn, crit, expected_status, expected_reason):
    decide = _load_decide_cardinality()
    out = decide(current, mean, bmin, bmax, warn, crit)
    assert out["status"] == expected_status
    assert out["reason"] == expected_reason


def test_decide_cardinality_no_baseline_returns_info():
    decide = _load_decide_cardinality()
    out = decide(current=5, mean=None, bmin=None, bmax=None, warn=20, crit=50)
    assert out["status"] == "INFO"
    assert out["reason"] == "NO_BASELINE"
    assert out["message"] == "Baseline pending"


def test_decide_cardinality_zero_baseline_never_errors():
    decide = _load_decide_cardinality()
    out = decide(current=3, mean=0, bmin=0, bmax=0, warn=20, crit=50)
    assert out["status"] in {"PASS", "WARNING", "CRITICAL"}
    assert out["status"] != "ERROR"
    assert out["scoring_case"] == "B_zero_baseline"


def test_validation_notebook_null_spike_marks_zero_baseline_case():
    src = _validation_notebook_source()
    assert "B_zero_baseline" in src
    assert "B_no_baseline" not in src


def test_spark_count_distinct_ignores_null(spark):
    F = pytest.importorskip("pyspark.sql.functions")
    df = spark.createDataFrame([("a",), ("a",), (None,)], ["value_col"])
    row = df.agg(F.countDistinct(F.col("value_col")).alias("current_distinct")).first()
    observed = int(row["current_distinct"]) if row is not None and row["current_distinct"] is not None else 0
    assert observed == 1

