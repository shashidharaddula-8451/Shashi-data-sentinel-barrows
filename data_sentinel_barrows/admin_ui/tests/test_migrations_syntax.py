from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_migration_sql_avoids_add_column_if_not_exists():
    migration_dir = ROOT / "migration"
    offenders = []
    pattern = re.compile(r"ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS", re.IGNORECASE)
    for sql_file in sorted(migration_dir.glob("*.sql")):
        text = sql_file.read_text()
        if pattern.search(text):
            offenders.append(str(sql_file.name))
    assert offenders == [], f"Invalid migration syntax found: {offenders}"
