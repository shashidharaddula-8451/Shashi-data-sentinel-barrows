from pathlib import Path


def test_agent1_does_not_import_admin_ui():
    root = Path(__file__).resolve().parents[2] / "agent1"
    offenders = []

    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in {".py", ".ipynb"}:
            continue
        text = path.read_text(encoding="utf-8")
        if "from admin_ui" in text or "import admin_ui" in text:
            offenders.append(str(path))

    assert offenders == []
