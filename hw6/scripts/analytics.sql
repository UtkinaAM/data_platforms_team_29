BEGIN;
SET LOCAL search_path = team29, pg_catalog;

SELECT extract(hour FROM :"pickup_column")::integer AS pickup_hour,
       count(*) AS trips,
       round(sum(:"amount_column") / :amount_divisor, 2) AS revenue,
       round(avg(:"distance_column"), 2) AS average_distance
FROM team29.team29_taxi
GROUP BY 1
ORDER BY 1;

SELECT z.:"zone_name" AS pickup_zone,
       count(*) AS trips,
       round(sum(t.:"amount_column") / :amount_divisor, 2) AS revenue
FROM team29.team29_taxi AS t
LEFT JOIN public.taxi_zones AS z ON t.:"location_column" = z.:"zone_id"::integer
GROUP BY 1
ORDER BY trips DESC, pickup_zone
LIMIT 10;

DROP TABLE IF EXISTS team29.team29_daily;
CREATE TABLE team29.team29_daily AS
SELECT :"pickup_column"::date AS trip_date,
       count(*) AS trips,
       sum(:"amount_column") / :amount_divisor AS revenue,
       avg(:"distance_column") AS average_distance
FROM team29.team29_taxi
GROUP BY 1
DISTRIBUTED BY (trip_date);
ANALYZE team29.team29_daily;

SELECT trip_date, trips, round(revenue, 2) AS revenue,
       round(average_distance, 2) AS average_distance
FROM team29.team29_daily
ORDER BY trip_date;
COMMIT;
