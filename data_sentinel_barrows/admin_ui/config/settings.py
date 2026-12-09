# config/settings.py

import os
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from common.check_catalog import (
    COLUMN_CHECK_ORDER,
    TABLE_CHECK_ORDER,
    IMPLEMENTED_COLUMN_CHECKS,
    IMPLEMENTED_TABLE_CHECKS,
)

# ─────────────────────────────────────────────
# DATABRICKS CONNECTION
# ─────────────────────────────────────────────

DATABRICKS_HOST = os.environ.get("DATABRICKS_HOST", "").rstrip("/")
DATABRICKS_TOKEN = os.environ.get("DATABRICKS_TOKEN", "")
HTTP_PATH = os.environ.get("DATABRICKS_HTTP_PATH", "")
DATA_SENTINEL_JOB_VIEWERS = os.environ.get("DATA_SENTINEL_JOB_VIEWERS", "")
# Who may change the Agents per Domain switches (comma-separated emails).
# Default keeps the page locked to the current owners if app.yaml omits it.
DATA_SENTINEL_ADMINS = os.environ.get("DATA_SENTINEL_ADMINS", "s819534@8451.com,t371193@8451.com,r543435@8451.com")

# ─────────────────────────────────────────────
# CATALOG AND SCHEMA
# ─────────────────────────────────────────────

TARGET_CATALOG = os.environ.get("TARGET_CATALOG", "learning_dev")
TARGET_SCHEMA = os.environ.get("TARGET_SCHEMA", "s819534")

if str(TARGET_CATALOG or "").strip().lower().endswith("_prd"):
    logger.error(
        "Unsafe configuration: TARGET_CATALOG=%s points to a production catalog. "
        "All config writes will be refused.",
        TARGET_CATALOG,
    )

# ─────────────────────────────────────────────
# TABLE REFERENCES
# ─────────────────────────────────────────────

TABLE_REGISTRY = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_table_registry_b"
COLUMN_REGISTRY = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_column_registry_b"
COLUMN_VALIDATION_REGISTRY = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_column_validation_registry_b"
TABLE_VALIDATION_REGISTRY = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_table_validation_registry_b"
BASELINE_METRICS = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc1_baseline_metrics_b"


LAYER_REGISTRY         = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc2_layer_registry_b"
RECONCILIATION_RUN     = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc2_reconciliation_run_b"
RECONCILIATION_RESULTS = f"{TARGET_CATALOG}.{TARGET_SCHEMA}.uc2_reconciliation_results_b"

# ─────────────────────────────────────────────
# ENUMERATIONS
# ─────────────────────────────────────────────

SOURCE_TYPES = [
    "FILE",
    "CDC",
    "API",
    "DATABASE"
]

INGESTION_PATTERNS = [
    "AUTOLOADER",
    "BATCH",
    "COPY_INTO",
    "STREAMING"
]

INGESTION_FREQUENCIES = [
    "HOURLY",
    "DAILY",
    "NEAR_REALTIME",
    "WEEKLY"
]

THRESHOLD_UNITS = [
    "PERCENTAGE",
    "COUNT",
    "STDDEV_MULTIPLIER",
    "MINUTES",
    "BOOLEAN"
]

TABLE_LEVEL_VALIDATIONS = [
    c for c in TABLE_CHECK_ORDER
    if c in IMPLEMENTED_TABLE_CHECKS
]

COLUMN_LEVEL_VALIDATIONS = [
    c for c in COLUMN_CHECK_ORDER
    if c in IMPLEMENTED_COLUMN_CHECKS
]

COLUMN_CHECKS_BY_TYPE = {
    "STRING": [
        "NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT",
    ],
    "INTEGER": [
        "NULL_SPIKE", "NUMERIC_RANGE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT",
    ],
    "DECIMAL": [
        "NULL_SPIKE", "NUMERIC_RANGE",
    ],
    "BOOLEAN": [
        "NULL_SPIKE", "CATEGORICAL_DOMAIN",
    ],
    "DATETIME": [
        "NULL_SPIKE",
    ],
    "COMPLEX": [
        "NULL_SPIKE",
    ],
    "DEFAULT": [
        "NULL_SPIKE",
    ],
}

TYPE_FAMILY = {
    "STRING": "STRING", "VARCHAR": "STRING", "CHAR": "STRING",
    "TINYINT": "INTEGER", "SMALLINT": "INTEGER", "INT": "INTEGER", "INTEGER": "INTEGER", "BIGINT": "INTEGER",
    "LONG": "INTEGER", "SHORT": "INTEGER", "BYTE": "INTEGER",
    "FLOAT": "DECIMAL", "DOUBLE": "DECIMAL", "DECIMAL": "DECIMAL", "REAL": "DECIMAL",
    "BOOLEAN": "BOOLEAN",
    "DATE": "DATETIME", "TIMESTAMP": "DATETIME", "TIMESTAMP_NTZ": "DATETIME",
}

ID_COLUMN_CHECKS = ["NULL_SPIKE", "CARDINALITY_DRIFT"]

ID_NAME_REGEX = r"^(id)$|(Id|_id|_ID|_key|_KEY)$"

# ─────────────────────────────────────────────
# CONFIG VALIDATION
# ─────────────────────────────────────────────

def validate_config():
    """
    Validates that required environment variables are present.
    Logs a warning but does NOT crash the app if variables are missing.
    Returns True if all required variables are set, False otherwise.
    """
    missing = []

    auth_mode = os.environ.get("DATABRICKS_AUTH_MODE", "pat").strip().lower()

    if not DATABRICKS_HOST:
        missing.append("DATABRICKS_HOST")
    if not HTTP_PATH:
        missing.append("DATABRICKS_HTTP_PATH")

    if auth_mode == "service_principal":
        for var in ("DATABRICKS_CLIENT_ID", "DATABRICKS_CLIENT_SECRET"):
            if not os.environ.get(var):
                missing.append(var)
    elif not DATABRICKS_TOKEN:
        missing.append("DATABRICKS_TOKEN")

    if missing:
        logger.warning(
            f"Missing environment variables: {', '.join(missing)}. "
            f"App will start but database connections will not work. "
            f"Please set these in the Databricks Apps configuration."
        )
        return False

    logger.info(
        f"All environment variables found. Configuration valid. "
        f"Auth mode: {auth_mode}."
    )
    return True