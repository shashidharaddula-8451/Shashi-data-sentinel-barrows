from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.check_catalog import is_system_column


def test_is_system_column_cases():
    assert is_system_column("__START_AT") is True
    assert is_system_column("__END_AT") is True
    assert is_system_column("_rescued_data") is True
    assert is_system_column("__x") is True
    assert is_system_column("__rule__:start_is_on_or_before_end") is False
    assert is_system_column("__table__") is False
    assert is_system_column("id") is False
