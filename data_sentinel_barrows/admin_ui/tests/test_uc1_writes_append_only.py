from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def test_uc1_write_paths_do_not_use_overwrite_or_replacewhere():
    search_roots = [ROOT / "agent1", ROOT / "admin_ui"]
    offenders = []

    mode_overwrite = re.compile(r'mode\(\s*["\']overwrite["\']\s*\)', re.IGNORECASE)
    replace_where = re.compile(r"replaceWhere", re.IGNORECASE)

    for root in search_roots:
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ipynb", ".sql"}:
                continue
            if path.name == "test_uc1_writes_append_only.py":
                continue
            text = _read_text(path)
            if "uc1_" not in text:
                continue
            if mode_overwrite.search(text) or replace_where.search(text):
                offenders.append(str(path.relative_to(ROOT)))

    assert offenders == [], f"Found forbidden overwrite/replaceWhere usage in: {offenders}"
