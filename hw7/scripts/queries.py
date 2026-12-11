TABLES = [("team29", "team29_taxi"), ("team29", "team29_daily"), ("public", "taxi_zones")]

DATASETS = {
    "taxi": """SELECT extract(hour FROM pickup_at)::integer AS pickup_hour,
       amount_cents::numeric / 100 AS revenue,
       trip_distance::numeric AS trip_distance
FROM team29.team29_taxi""",
    "zones": """SELECT z.zone AS pickup_zone
FROM team29.team29_taxi AS t
LEFT JOIN public.taxi_zones AS z ON t.pickup_zone_id = z.location_id::integer""",
    "daily": """SELECT trip_date::text AS trip_date, trips, revenue, average_distance
FROM team29.team29_daily""",
}

CHARTS = [
    {
        "key": "trips", "title": "Количество поездок", "dataset": "taxi",
        "metric": ("COUNT(*)", "trips"), "format": ",d",
        "sql": "SELECT count(*) AS trips FROM team29.team29_taxi",
    },
    {
        "key": "revenue", "title": "Выручка, доллары", "dataset": "taxi",
        "metric": ("SUM(revenue)", "revenue"), "format": "$,.2f",
        "sql": "SELECT sum(amount_cents)::numeric / 100 AS revenue FROM team29.team29_taxi",
    },
    {
        "key": "distance", "title": "Средняя дистанция, мили", "dataset": "taxi",
        "metric": ("AVG(trip_distance)", "average_distance"), "format": ",.2f",
        "sql": "SELECT avg(trip_distance)::numeric AS average_distance FROM team29.team29_taxi",
    },
    {
        "key": "hours", "title": "Поездки по часам", "dataset": "taxi",
        "metric": ("COUNT(*)", "trips"), "dimension": "pickup_hour", "limit": 24,
        "sql": """SELECT extract(hour FROM pickup_at)::integer AS pickup_hour, count(*) AS trips
FROM team29.team29_taxi GROUP BY 1 ORDER BY 1""",
    },
    {
        "key": "zones", "title": "Топ-10 зон посадки", "dataset": "zones",
        "metric": ("COUNT(*)", "trips"), "dimension": "pickup_zone", "limit": 10,
        "sql": """SELECT z.zone AS pickup_zone, count(*) AS trips
FROM team29.team29_taxi AS t
LEFT JOIN public.taxi_zones AS z ON t.pickup_zone_id = z.location_id::integer
GROUP BY 1 ORDER BY trips DESC, pickup_zone LIMIT 10""",
    },
    {
        "key": "daily", "title": "Дневная витрина", "dataset": "daily",
        "columns": ["trip_date", "trips", "revenue", "average_distance"],
        "dimension": "trip_date", "limit": 1000,
        "sql": """SELECT pickup_at::date::text AS trip_date, count(*) AS trips,
       sum(amount_cents)::numeric / 100 AS revenue,
       avg(trip_distance)::numeric AS average_distance
FROM team29.team29_taxi GROUP BY 1 ORDER BY 1""",
    },
]
