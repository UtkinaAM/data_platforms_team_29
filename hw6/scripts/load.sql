BEGIN;
SET LOCAL search_path = team29, pg_catalog;

DROP EXTERNAL TABLE IF EXISTS team29.team29_ext;
CREATE EXTERNAL TABLE team29.team29_ext (:external_columns)
LOCATION (:'gpfdist_url')
FORMAT 'CSV' (HEADER DELIMITER :'delimiter' QUOTE '"' ESCAPE '"')
ENCODING 'UTF8';

SELECT count(*) AS external_rows FROM team29.team29_ext \gset
SELECT :expected_rows::bigint AS csv_rows, :external_rows::bigint AS external_rows;
SELECT :external_rows::bigint = :expected_rows::bigint AS rows_match \gset
\if :rows_match
\else
  SELECT 1 / 0;
\endif

DROP TABLE IF EXISTS team29.team29_daily;
DROP TABLE IF EXISTS team29.team29_taxi;
CREATE TABLE team29.team29_taxi AS
SELECT row_number() OVER () AS team29_trip_id, :taxi_columns
FROM team29.team29_ext
DISTRIBUTED BY (team29_trip_id);
ANALYZE team29.team29_taxi;

SELECT count(*) AS internal_rows FROM team29.team29_taxi \gset
SELECT :expected_rows::bigint AS csv_rows, :external_rows::bigint AS external_rows,
       :internal_rows::bigint AS internal_rows;
SELECT :internal_rows::bigint = :expected_rows::bigint AS rows_match \gset
\if :rows_match
\else
  SELECT 1 / 0;
\endif

SELECT sum(sotdsize + sotdtoastsize + sotdadditionalsize) AS taxi_bytes
FROM gp_toolkit.gp_size_of_table_disk
WHERE sotdschemaname = 'team29' AND sotdtablename = 'team29_taxi' \gset
SELECT :taxi_bytes::bigint AS taxi_bytes, pg_size_pretty(:taxi_bytes::bigint) AS taxi_size;
SELECT :taxi_bytes::bigint > 0 AND :taxi_bytes::bigint <= 1000000000 AS size_ok \gset
\if :size_ok
\else
  SELECT 1 / 0;
\endif

DROP EXTERNAL TABLE team29.team29_ext;
COMMIT;
