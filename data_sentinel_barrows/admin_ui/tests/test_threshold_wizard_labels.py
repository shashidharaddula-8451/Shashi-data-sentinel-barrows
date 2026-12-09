from pathlib import Path
import importlib
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _import_page():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )
    return importlib.import_module("admin_ui.pages.threshold_wizard")


def test_threshold_wizard_check_labels_and_units():
    page = _import_page()
    assert page._check_type_label("SCHEMA_DRIFT") == "Schema drift"
    assert page._check_type_label("DUPLICATE_CHECK") == "Duplicate check"
    assert page._check_type_label("PARTITION_FRESHNESS") == "Partition freshness"
    assert page._threshold_unit("PARTITION_FRESHNESS") == "days"
    assert page._threshold_unit("DUPLICATE_CHECK") == "%"
    assert page._threshold_unit("DISTRIBUTION_DRIFT") == "PSI"
