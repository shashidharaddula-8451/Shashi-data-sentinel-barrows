-- Agents per domain: lets an admin switch each agent on or off for a domain
-- (a named group of tables such as barrows). Used by the admin page
-- /agents-per-domain and by the four agent notebooks.
--
-- Safe by design:
--   * Until these tables exist, every agent processes every table (fail open).
--   * A domain with no recorded setting has every agent ON.
--   * Settings are append-only: each switch change is a new row with who/when;
--     the latest row per (domain_name, agent_key) wins. Nothing is updated or deleted.
--
-- CREATE TABLE IF NOT EXISTS: safe to re-run. Replace ${catalog}.${schema}
-- with the app's TARGET_CATALOG.TARGET_SCHEMA for other environments.

CREATE TABLE IF NOT EXISTS ${catalog}.${schema}.uc0_domain_registry_b (
    domain_name        STRING    NOT NULL COMMENT 'lower_snake_case domain key, e.g. barrows',
    description        STRING             COMMENT 'What the domain covers',
    table_patterns     STRING    NOT NULL COMMENT 'JSON array of catalog.schema.table patterns; * and ? are wildcards',
    is_active          BOOLEAN   NOT NULL COMMENT 'false = domain retired; its tables then match no domain and all agents run',
    created_by         STRING             COMMENT 'Signed-in user who created the domain',
    created_timestamp  TIMESTAMP          COMMENT 'When the domain was created',
    updated_by         STRING             COMMENT 'Signed-in user who last edited the domain',
    updated_timestamp  TIMESTAMP          COMMENT 'When the domain was last edited'
)
COMMENT 'Domains (groups of tables) used to switch agents on or off per domain.';

CREATE TABLE IF NOT EXISTS ${catalog}.${schema}.uc0_domain_agent_settings_b (
    setting_id         STRING    NOT NULL COMMENT 'UUID of this change',
    domain_name        STRING    NOT NULL COMMENT 'uc0_domain_registry_b.domain_name',
    agent_key          STRING    NOT NULL COMMENT 'VALIDATION | RECONCILIATION | TRANSFORMATION_REVIEW | KPI_ASSURANCE',
    is_enabled         BOOLEAN   NOT NULL COMMENT 'true = agent runs for this domain',
    changed_by         STRING             COMMENT 'Signed-in user who made the change',
    changed_timestamp  TIMESTAMP NOT NULL COMMENT 'When the change was made; latest per domain and agent wins',
    change_reason      STRING             COMMENT 'Optional reason entered by the admin'
)
COMMENT 'Append-only log of agent on/off switches per domain.';
