from pathlib import Path


def test_check_catalog_copies_are_identical():
    project_root = Path(__file__).resolve().parents[2]
    admin_catalog = project_root / "admin_ui" / "common" / "check_catalog.py"
    root_catalog = project_root / "common" / "check_catalog.py"
    assert admin_catalog.read_text(encoding="utf-8") == root_catalog.read_text(encoding="utf-8")


def test_cross_column_rules_copies_are_identical():
    project_root = Path(__file__).resolve().parents[2]
    admin_module = project_root / "admin_ui" / "common" / "cross_column_rules.py"
    root_module = project_root / "common" / "cross_column_rules.py"
    assert admin_module.read_text(encoding="utf-8") == root_module.read_text(encoding="utf-8")


def test_schedule_module_copies_are_identical():
    project_root = Path(__file__).resolve().parents[2]
    admin_module = project_root / "admin_ui" / "common" / "schedule.py"
    root_module = project_root / "common" / "schedule.py"
    assert admin_module.read_text(encoding="utf-8") == root_module.read_text(encoding="utf-8")


def test_common_copies_identical():
    project_root = Path(__file__).resolve().parents[2]
    root_common = project_root / "common"
    admin_common = project_root / "admin_ui" / "common"

    shared = []
    for path in root_common.rglob("*.py"):
        rel = path.relative_to(root_common)
        admin_path = admin_common / rel
        if admin_path.exists():
            shared.append((path, admin_path))

    assert shared, "No shared common Python files found."
    for root_path, admin_path in shared:
        assert admin_path.read_text(encoding="utf-8") == root_path.read_text(encoding="utf-8"), str(
            root_path.relative_to(root_common)
        )
