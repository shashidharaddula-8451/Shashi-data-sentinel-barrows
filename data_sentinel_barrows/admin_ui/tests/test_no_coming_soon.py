from pathlib import Path


def test_no_coming_soon_in_admin_ui():
    admin_ui_root = Path(__file__).resolve().parents[1]
    for py_file in admin_ui_root.rglob("*.py"):
        if py_file.name == Path(__file__).name:
            continue
        text = py_file.read_text(encoding="utf-8")
        assert "Coming soon" not in text
        assert "COMING_SOON" not in text

