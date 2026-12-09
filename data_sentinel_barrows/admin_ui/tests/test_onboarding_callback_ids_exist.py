from pathlib import Path
import sys
import types
from typing import Any, Iterable, Set

import dash
import dash_bootstrap_components as dbc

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

dash.Dash(
    __name__,
    use_pages=True,
    pages_folder="",
    suppress_callback_exceptions=True,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
)

from admin_ui import app
from admin_ui.pages import onboarding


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


def _extract_dep_id(dep: Any):
    if isinstance(dep, dict):
        return dep.get("id")
    if hasattr(dep, "component_id"):
        return getattr(dep, "component_id")
    return None


def test_onboarding_callback_ids_exist_in_onboarding_layout():
    layout_ids = _collect_string_ids(onboarding.layout())
    missing = []

    for callback_meta in app.app.callback_map.values():
        callback_fn = callback_meta.get("callback")
        module_name = getattr(callback_fn, "__module__", "")
        if module_name != "admin_ui.pages.onboarding":
            continue

        deps = []
        deps.extend(callback_meta.get("inputs") or [])
        deps.extend(callback_meta.get("state") or [])

        outputs = callback_meta.get("output")
        if isinstance(outputs, (list, tuple)):
            deps.extend(outputs)
        elif outputs is not None:
            deps.append(outputs)
        deps.extend(callback_meta.get("outputs_list") or [])

        for dep in deps:
            dep_id = _extract_dep_id(dep)
            if isinstance(dep_id, dict):
                continue
            if not isinstance(dep_id, str) or not dep_id.strip():
                continue
            if dep_id not in layout_ids:
                missing.append(dep_id)

    assert not missing, f"Onboarding callbacks reference missing ids: {sorted(set(missing))}"
