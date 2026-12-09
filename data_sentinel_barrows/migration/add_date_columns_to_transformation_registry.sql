-- Agent 3: store the business-date column of the source and target table
-- for each registered transformation. The ROW_COUNT_RATIO check filters
-- both tables to the business date being reviewed; before this it guessed
-- the column from the table name (transaction_date / business_date), which
-- fails for tables such as Barrows (date / measurement_date).
--
-- Additive only: existing rows get NULL, and the review agent then falls
-- back to the layer registry and finally to detecting a date column.
-- Safe to re-run: ADD COLUMNS fails if the column exists, so run once per
-- environment (replace catalog.schema as needed).

ALTER TABLE ${catalog}.${schema}.uc3_transformation_registry_b
ADD COLUMNS (
    source_date_column STRING COMMENT 'Business-date column in the source table used by ROW_COUNT_RATIO',
    target_date_column STRING COMMENT 'Business-date column in the target table used by ROW_COUNT_RATIO'
);
