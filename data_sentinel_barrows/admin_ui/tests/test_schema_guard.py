from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.schema_guard import MIGRATION_HINTS, REQUIRED_COLUMNS, require_columns


class _FakeTable:
    def __init__(self, columns):
        self.columns = columns


class _FakeSpark:
    def __init__(self, columns):
        self._columns = columns

    def table(self, _name):
        return _FakeTable(self._columns)


def _read_code_text(path: Path) -> str:
    if path.suffix == ".ipynb":
        nb = json.loads(path.read_text(encoding="utf-8"))
        return "\n".join(
            "".join(cell.get("source", []))
            for cell in nb.get("cells", [])
            if cell.get("cell_type") == "code"
        )
    return path.read_text(encoding="utf-8")


def test_require_columns_reports_migration_hint():
    spark = _FakeSpark(columns=["validation_run_id", "fully_qualified_name"])
    try:
        require_columns(
            spark,
            "learning_dev.s819534.uc1_validation_run_b",
            ["validation_run_id", "status_reason"],
        )
        assert False, "Expected RuntimeError for missing columns"
    except RuntimeError as exc:
        text = str(exc)
        assert "Database update needed" in text
        assert "uc1_validation_run_b" in text
        assert "status_reason" in text
        assert "migration/add_run_status_reason.sql" in text


def test_all_migration_hints_exist_and_avoid_if_not_exists():
    all_files = sorted(
        {
            migration_file
            for table_map in MIGRATION_HINTS.values()
            for migration_file in table_map.values()
        }
    )
    for migration_file in all_files:
        path = ROOT / migration_file
        assert path.exists(), f"Missing migration file: {migration_file}"
        text = path.read_text(encoding="utf-8")
        assert "IF NOT EXISTS" not in text.upper(), f"Invalid IF NOT EXISTS in {migration_file}"


def test_validation_run_columns_used_in_queries_are_required():
    referenced = {"is_superseded", "status_reason", "job_run_id", "baseline_date"}
    required_run = set(REQUIRED_COLUMNS["uc1_validation_run_b"])
    required_results = set(REQUIRED_COLUMNS["uc1_validation_results_b"])

    corpus = []
    for base in (ROOT / "admin_ui", ROOT / "agent1"):
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ipynb"}:
                continue
            corpus.append(_read_code_text(path))
    all_text = "\n".join(corpus)

    for col in referenced:
        assert col in all_text, f"Expected column reference not found in code: {col}"

    assert "is_superseded" in required_run
    assert "status_reason" in required_run
    assert "job_run_id" in required_run
    assert "baseline_date" in required_results
