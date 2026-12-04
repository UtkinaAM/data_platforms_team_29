#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
source "$script_dir/load-data.sh"
prepare
inspect_data
"${psql[@]}" -f "$work_dir/settings.sql" -f /dev/stdin <<'SQL'
BEGIN READ ONLY;
SET LOCAL search_path = team29, pg_catalog;

\d+ team29.team29_taxi
\d+ team29.team29_daily

SELECT count(*) AS internal_rows, count(DISTINCT team29_trip_id) AS unique_ids
FROM team29.team29_taxi \gset
SELECT :expected_rows::bigint AS csv_rows, :internal_rows::bigint AS internal_rows;
SELECT :internal_rows::bigint = :expected_rows::bigint
       AND :unique_ids::bigint = :expected_rows::bigint AS rows_match \gset
\if :rows_match
\else
  SELECT 1 / 0;
\endif

SELECT gp_segment_id AS segment_id, count(*) AS rows
FROM team29.team29_taxi
GROUP BY gp_segment_id
ORDER BY gp_segment_id;

SELECT array_agg(segment_id ORDER BY segment_id) = ARRAY[0, 1]
       AND min(rows) > 0 AND max(rows) <= 2 * min(rows) AS distribution_ok,
       round(max(rows)::numeric / NULLIF(min(rows), 0), 4) AS skew
FROM (
    SELECT gp_segment_id AS segment_id, count(*) AS rows
    FROM team29.team29_taxi
    GROUP BY gp_segment_id
) AS segments \gset
SELECT :skew::numeric AS segment_skew, :'distribution_ok'::boolean AS distribution_ok;
\if :distribution_ok
\else
  SELECT 1 / 0;
\endif

SELECT trip_date, trips, round(revenue, 2) AS revenue,
       round(average_distance, 2) AS average_distance
FROM team29.team29_daily
ORDER BY trip_date;

WITH expected AS (
    SELECT :"pickup_column"::date AS trip_date, count(*) AS trips,
           sum(:"amount_column") / :amount_divisor AS revenue, avg(:"distance_column") AS average_distance
    FROM team29.team29_taxi
    GROUP BY 1
), difference AS (
    (SELECT * FROM expected EXCEPT SELECT * FROM team29.team29_daily)
    UNION ALL
    (SELECT * FROM team29.team29_daily EXCEPT SELECT * FROM expected)
)
SELECT NOT EXISTS (SELECT 1 FROM difference) AS daily_matches \gset
SELECT :'daily_matches'::boolean AS daily_matches;
\if :daily_matches
\else
  SELECT 1 / 0;
\endif

SELECT sotdtablename AS table_name,
       sotdsize + sotdtoastsize + sotdadditionalsize AS bytes,
       pg_size_pretty(sotdsize + sotdtoastsize + sotdadditionalsize) AS size
FROM gp_toolkit.gp_size_of_table_disk
WHERE sotdschemaname = 'team29' AND sotdtablename IN ('team29_taxi', 'team29_daily')
ORDER BY table_name;

SELECT count(*) = 2 AND sum(sotdsize + sotdtoastsize + sotdadditionalsize) BETWEEN 1 AND 1000000000 AS size_ok,
       sum(sotdsize + sotdtoastsize + sotdadditionalsize) AS database_bytes
FROM gp_toolkit.gp_size_of_table_disk
WHERE sotdschemaname = 'team29' AND sotdtablename IN ('team29_taxi', 'team29_daily') \gset
SELECT :source_bytes::bigint AS csv_bytes, pg_size_pretty(:source_bytes::bigint) AS csv_size,
       :database_bytes::bigint AS database_bytes, pg_size_pretty(:database_bytes::bigint) AS database_size,
       :database_bytes::bigint <= 500000000 AS within_500_mb;
\if :size_ok
\else
  SELECT 1 / 0;
\endif

SELECT to_regclass('team29.team29_ext') IS NULL AS external_table_removed \gset
SELECT :'external_table_removed'::boolean AS external_table_removed;
\if :external_table_removed
\else
  SELECT 1 / 0;
\endif
COMMIT;
SQL
[[ ! -e $team_csv && ! -L $team_csv && -r $source_csv ]]
python3 - "$team_csv" "$source_csv" <<'PY'
import json
import sys
from pathlib import Path

print(json.dumps({"team_csv_removed": not Path(sys.argv[1]).exists(),
                  "source_csv_exists": Path(sys.argv[2]).is_file()}))
PY
