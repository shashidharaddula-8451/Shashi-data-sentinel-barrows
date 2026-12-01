"""
Guard: every check the UI offers must be handled by the Agent 1 notebooks.
If you add a check to the wizard / Validations page, add its logic to
01_baseline_computation and 02_validation_agent first (or hide it from the UI).
"""
import importlib.util
import json
import pathlib
import sys

ADMIN_UI = pathlib.Path(__file__).resolve().parents[1]
PIPELINE = ADMIN_UI.parent / "agent1" / "pipeline"
if str(ADMIN_UI) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI))

from components import column_check_rules as rules  # noqa: E402

_spec = importlib.util.spec_from_file_location("ds_settings", ADMIN_UI / "config" / "settings.py")
settings = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(settings)

# Names the wizard stores vs the canonical names the notebooks use.
ALIASES = {"SCHEMA_DRIFT": "SCHEMA_CONFORMANCE", "DUPLICATE_CHECK": "DUPLICATE_INGESTION"}
WIZARD_TABLE_CHECKS = ["VOLUME_ANOMALY", "SCHEMA_DRIFT", "DUPLICATE_CHECK",
                       "PARTITION_FRESHNESS", "MALFORMED_RECORDS"]


def _code(notebook: str) -> str:
    nb = json.loads((PIPELINE / f"{notebook}.ipynb").read_text())
    return "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")


VALIDATION = _code("02_validation_agent")
BASELINE = _code("01_baseline_computation")


def _validated(check: str) -> bool:
    return f'val_name == "{ALIASES.get(check, check)}"' in VALIDATION


def _offered_column_checks():
    offered = {c for checks in rules._BASE_CHECKS.values() for c in checks} | {"FORMAT_PATTERN"}
    return (offered | set(settings.COLUMN_LEVEL_VALIDATIONS)) - set(settings.HIDDEN_VALIDATIONS)


def test_every_offered_table_check_is_validated():
    offered = (set(WIZARD_TABLE_CHECKS) | set(settings.TABLE_LEVEL_VALIDATIONS)) - set(settings.HIDDEN_VALIDATIONS)
    missing = sorted(c for c in offered if not _validated(c))
    assert not missing, f"offered in the UI but not handled by 02_validation_agent: {missing}"


def test_every_offered_column_check_is_validated():
    missing = sorted(c for c in _offered_column_checks() if not _validated(c))
    assert not missing, f"offered in the UI but not handled by 02_validation_agent: {missing}"


def test_new_checks_have_baseline_logic():
    # checks whose baseline step was added with the rule-based wizard
    needs_baseline_block = [
        "DUPLICATE_INGESTION", "PARTITION_FRESHNESS", "SCHEMA_CONFORMANCE",
        "FORMAT_PATTERN", "DISTRIBUTION_DRIFT", "DATE_VALIDITY", "REFERENTIAL_INTEGRITY",
        "CATEGORICAL_DOMAIN",
    ]
    missing = [c for c in needs_baseline_block
               if f'"{c}" in table_validations' not in BASELINE
               and f'"{c}" in checks_for_col' not in BASELINE]
    assert not missing, f"no baseline step in 01_baseline_computation for: {missing}"


def test_nothing_offered_is_marked_coming_soon():
    assert "COMING_SOON_VALIDATIONS = set()" in (ADMIN_UI / "pages" / "validations.py").read_text()
    assert "COMING_SOON_CHECKS = set()" in (ADMIN_UI / "pages" / "onboarding.py").read_text()


def test_hidden_validations_really_have_no_logic():
    # if logic is added for a hidden check, remove it from HIDDEN_VALIDATIONS
    for check in settings.HIDDEN_VALIDATIONS:
        assert not _validated(check), f"{check} now has logic - unhide it in config/settings.py"


def test_baseline_job_fails_when_no_baseline_was_produced():
    # a green job with 0 records would leave validation on a stale baseline unnoticed
    assert "Baseline computation incomplete" in BASELINE
    assert "tables_failed > 0" in BASELINE and "records_written == 0" in BASELINE


def test_validation_uses_the_newest_completed_baseline_only():
    start = VALIDATION.index("def resolve_baseline_version")
    body = VALIDATION[start:VALIDATION.index("def load_baseline", start)]
    # the old rule made a new baseline wait for its window / effective date; the new one does not
    assert 'F.col("window_end") <' not in body and 'F.col("effective_date") <=' not in body
    assert 'orderBy(F.col("computed_timestamp").desc()' in body
    assert "VALID" in body and "INSUFFICIENT_DATA" in body             # only usable baselines count
