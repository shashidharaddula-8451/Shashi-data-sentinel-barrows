import ast
import json
from pathlib import Path


def test_validation_notebook_code_cells_parse():
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/02_validation_agent.ipynb"
    nb = json.loads(nb_path.read_text())
    for cell in nb.get("cells", []):
        if cell.get("cell_type") != "code":
            continue
        code = "".join(cell.get("source", []))
        if not code.strip():
            continue
        ast.parse(code)


def _notebook_source(path: Path) -> str:
    nb = json.loads(path.read_text())
    return "\n".join(
        "".join(cell.get("source", []))
        for cell in nb.get("cells", [])
        if cell.get("cell_type") == "code"
    )


def test_validation_and_ai_notebooks_guard_prd_catalog_before_writes():
    root = Path(__file__).resolve().parents[2]
    for rel in ("agent1/pipeline/02_validation_agent.ipynb", "agent1/pipeline/03_ai_summarization.ipynb"):
        src = _notebook_source(root / rel)
        guard_idx = src.find('if CATALOG.endswith("_prd"):')
        raise_idx = src.find("Refusing to write to production catalog")
        first_sql = src.find("spark.sql(")
        first_save = src.find("saveAsTable(")
        write_idx = min(idx for idx in (first_sql, first_save) if idx >= 0)
        assert guard_idx >= 0, f"Missing _prd guard in {rel}"
        assert raise_idx >= 0 and raise_idx > guard_idx, f"Missing _prd error message in {rel}"
        assert write_idx > guard_idx, f"_prd guard must appear before first write path in {rel}"

