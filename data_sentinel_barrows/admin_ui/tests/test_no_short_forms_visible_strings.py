import ast
import re
from pathlib import Path


BANNED = re.compile(r"\b(le|ge|lt|gt|eq|ne|warn|crit|pct|thr|cfg|obs)\b", re.IGNORECASE)


def _iter_visible_strings(source: str):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        func_name = ""
        if isinstance(func, ast.Attribute):
            if isinstance(func.value, ast.Name):
                func_name = f"{func.value.id}.{func.attr}"
        elif isinstance(func, ast.Name):
            func_name = func.id

        visible_call = func_name.startswith("html.") or func_name.startswith("dbc.")
        if not visible_call:
            continue

        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                yield arg.value, node.lineno
        for kw in node.keywords:
            if kw.arg in {"placeholder", "label", "title", "children"}:
                if isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                    yield kw.value.value, node.lineno


def test_no_banned_short_forms_in_visible_strings():
    project_root = Path(__file__).resolve().parents[2]
    pages_dir = project_root / "admin_ui" / "pages"
    failures = []

    for page_file in sorted(pages_dir.glob("*.py")):
        source = page_file.read_text(encoding="utf-8")
        for text, line in _iter_visible_strings(source):
            match = BANNED.search(text)
            if match:
                failures.append(
                    f"{page_file.name}:{line}: '{match.group(1)}' in \"{text}\""
                )

    assert not failures, "Found banned short forms in visible UI strings:\\n" + "\\n".join(failures)
