from pathlib import Path
import sys
import types
from typing import Any, Iterable, Set

import dash

ROOT = Path(__file__).resolve().parents[2]
ADMIN_UI_ROOT = ROOT / "admin_ui"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ADMIN_UI_ROOT) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI_ROOT))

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


def _iter_components(node: Any) -> Iterable[Any]:
    if node is None:
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _iter_components(item)
        return
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    yield from _iter_components(children)


def _collect_string_ids(layout_node: Any) -> Set[str]:
    ids: Set[str] = set()
    for component in _iter_components(layout_node):
        comp_id = getattr(component, "id", None)
        if isinstance(comp_id, str) and comp_id.strip():
            ids.add(comp_id.strip())
    return ids


def test_non_pattern_callback_inputs_exist_in_static_layout():
    page_ids: Set[str] = set()
    for entry in dash.page_registry.values():
        module_name = str((entry or {}).get("module") or "")
        if not module_name.startswith("admin_ui.pages."):
            continue
        layout_obj = (entry or {}).get("layout")
        layout_node = layout_obj() if callable(layout_obj) else layout_obj
        page_ids.update(_collect_string_ids(layout_node))

    shell_ids = _collect_string_ids(app.app.layout)
    allowed_shell_ids = set(shell_ids)

    missing = []
    for callback_key, callback_meta in app.app.callback_map.items():
        del callback_key
        callback_fn = callback_meta.get("callback")
        module_name = getattr(callback_fn, "__module__", "")
        callback_name = getattr(callback_fn, "__name__", repr(callback_fn))
        if not str(module_name).startswith("admin_ui.pages."):
            continue
        for dep in list(callback_meta.get("inputs") or []) + list(callback_meta.get("state") or []):
            dep_id = dep.get("id")
            if isinstance(dep_id, dict):
                continue
            if not isinstance(dep_id, str) or not dep_id.strip():
                continue
            if dep_id in page_ids:
                continue
            if dep_id in allowed_shell_ids:
                continue
            missing.append(f"{module_name}.{callback_name} missing id: {dep_id}")

    assert missing == [], "Callbacks reference missing static input/state ids:\n" + "\n".join(sorted(set(missing)))
