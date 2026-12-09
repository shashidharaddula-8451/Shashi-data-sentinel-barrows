from pathlib import Path


def test_no_notebook_context_tags_calls():
    root = Path(__file__).resolve().parents[2]
    search_roots = [root / "agent1", root / "common", root / "admin_ui"]
    offenders = []

    pattern_a = "." + "tags("
    pattern_b = "getContext()." + "tags"
    for search_root in search_roots:
        for path in search_root.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ipynb"}:
                continue
            text = path.read_text(encoding="utf-8")
            if pattern_a in text or pattern_b in text:
                offenders.append(str(path))

    assert offenders == []
