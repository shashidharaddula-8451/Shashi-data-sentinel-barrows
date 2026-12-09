from __future__ import annotations

from pathlib import Path
import sys
from typing import Dict, Iterable, Tuple

from pyspark.sql import SparkSession

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.job_planning import SKIPPED_RUN_INSERT_SQL


def _statements() -> Iterable[Tuple[str, str]]:
    return [
        ("SKIPPED_RUN_INSERT_SQL", SKIPPED_RUN_INSERT_SQL),
    ]


def _sample_args() -> Dict[str, object]:
    return {
        "fqn": "comms_media_prd.exposure_data_asset.bronze_barrows_campaign",
        "business_date": "2026-12-01",
        "triggered_by": "SCHEDULED",
        "run_type": "SCHEDULED",
        "trigger_source": "SCHEDULE",
        "status_reason": "Skipped: 2026-12-01 already validated",
        "job_id": None,
        "job_run_id": None,
        "parent_job_id": None,
        "parent_job_run_id": None,
    }


def run_smoke() -> None:
    spark = SparkSession.builder.getOrCreate()
    args = _sample_args()
    for name, sql in _statements():
        expanded = sql.format(catalog="learning_dev", schema="s819534")
        rows = spark.sql("EXPLAIN " + expanded, args=args).collect()
        plan = "\n".join(str(r[0]) for r in rows)
        if "Error occurred during query planning" in plan:
            raise AssertionError(f"{name}: query planning failed")
        print(f"{name}: EXPLAIN ok")


if __name__ == "__main__":
    run_smoke()
