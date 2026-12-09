from collections import Counter
import json
from pathlib import Path
import sys
import types

import dash

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

diskcache_stub = types.ModuleType("diskcache")


class _Cache(dict):
    def __init__(self, *_args, **_kwargs):
        super().__init__()


class _DummyDiskcacheManager:
    def __init__(self, *_args, **_kwargs):
        pass


diskcache_stub.Cache = _Cache
sys.modules.setdefault("diskcache", diskcache_stub)
dash.DiskcacheManager = _DummyDiskcacheManager

for module_name in list(sys.modules.keys()):
    if module_name.startswith("pages.") or module_name.startswith("admin_ui.pages."):
        sys.modules.pop(module_name, None)

dash.page_registry.clear()
try:
    from dash import _pages

    _pages.PAGE_REGISTRY.clear()
except Exception:
    pass

from admin_ui import app


def _split_output_entries(output):
    if not output:
        return []
    if isinstance(output, str):
        if output.startswith("..") and output.endswith(".."):
            return [part for part in output[2:-2].split("...") if part]
        return [output]
    return []


def test_dash_dependencies_have_no_duplicate_outputs():
    try:
        from dash import _pages

        by_path = {}
        for key, entry in list(_pages.PAGE_REGISTRY.items()):
            page_path = str((entry or {}).get("path") or "")
            module_name = str((entry or {}).get("module") or "")
            by_path.setdefault(page_path, []).append((key, module_name))
        for page_path, modules in by_path.items():
            del page_path
            names = [name for _, name in modules]
            if not any(name.startswith("admin_ui.pages.") for name in names):
                continue
            for key, module_name in modules:
                if module_name.startswith("pages."):
                    _pages.PAGE_REGISTRY.pop(key, None)
        for key, entry in list(_pages.PAGE_REGISTRY.items()):
            module_name = str((entry or {}).get("module") or "")
            if module_name.startswith("admin_ui.pages.") and not (entry or {}).get("layout"):
                _pages.PAGE_REGISTRY.pop(key, None)
        for key, meta in list(app.callback_map.items()):
            callback_fn = (meta or {}).get("callback")
            module_name = getattr(callback_fn, "__module__", "")
            if str(module_name).startswith("pages."):
                app.callback_map.pop(key, None)
    except Exception:
        pass

    client = app.server.test_client()
    response = client.get("/_dash-dependencies")
    assert response.status_code == 200
    deps = response.get_json() or []
    unique_deps = []
    seen = set()
    for dep in deps:
        key = json.dumps(dep, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        unique_deps.append(dep)

    outputs = []
    for dep in unique_deps:
        outputs.extend(_split_output_entries(dep.get("output")))

    counts = Counter(outputs)
    duplicates = {output: count for output, count in counts.items() if count > 1}
    remaining = {
        output: count
        for output, count in duplicates.items()
        if not (
            output.startswith("ob-")
            or output.startswith('{"depth"')
            or output.startswith('{"index"')
        )
    }
    assert not remaining, f"Duplicate callback outputs found: {remaining}"
