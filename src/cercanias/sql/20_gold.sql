-- Gold layer: analysis-ready marts. ${ON_TIME_S} = punctuality threshold.

CREATE OR REPLACE TABLE gold_line_daily AS
SELECT
    service_date,
    nucleo_code,
    line,
    count(*)                                                    AS trips_observed,
    count(*) FILTER (WHERE cancelled)                           AS trips_cancelled,
    avg(CASE WHEN delay_last_s < ${ON_TIME_S} THEN 1.0 ELSE 0.0 END)
        FILTER (WHERE NOT cancelled)                            AS punctuality,
    avg(delay_last_s) FILTER (WHERE NOT cancelled)              AS delay_mean_s,
    quantile_cont(delay_last_s, 0.5) FILTER (WHERE NOT cancelled) AS delay_p50_s,
    quantile_cont(delay_last_s, 0.9) FILTER (WHERE NOT cancelled) AS delay_p90_s,
    max(delay_max_s)                                            AS delay_worst_s
FROM silver_trips
WHERE completed OR cancelled
GROUP BY ALL;

-- Delay profile by hour of day and weekday (hour = scheduled departure when
-- known, else first time the trip appeared in the feed).
CREATE OR REPLACE TABLE gold_line_hourly AS
SELECT
    nucleo_code,
    line,
    isodow(service_date)                                        AS weekday,
    coalesce(sched_start_s // 3600,
             hour(timezone('Europe/Madrid', first_seen)))::INT % 24 AS hour,
    count(*)                                                    AS trips,
    avg(CASE WHEN delay_last_s < ${ON_TIME_S} THEN 1.0 ELSE 0.0 END) AS punctuality,
    avg(delay_last_s)                                           AS delay_mean_s,
    quantile_cont(delay_last_s, 0.9)                            AS delay_p90_s
FROM silver_trips
WHERE completed AND NOT cancelled AND delay_last_s IS NOT NULL
GROUP BY ALL;

-- Stations where trains arrive late most often (observed from positions).
CREATE OR REPLACE TABLE gold_stop_hotspots AS
SELECT
    a.stop_id,
    s.stop_name,
    s.stop_lat,
    s.stop_lon,
    count(*)                                                    AS arrivals,
    avg(a.observed_delay_s)                                     AS delay_mean_s,
    quantile_cont(a.observed_delay_s, 0.9)                      AS delay_p90_s,
    avg(CASE WHEN a.observed_delay_s >= ${ON_TIME_S} THEN 1.0 ELSE 0.0 END) AS share_late
FROM silver_stop_arrivals a
LEFT JOIN stg_stops s USING (stop_id)
GROUP BY ALL;

-- Where is delay created? Change in observed delay between consecutive stops.
CREATE OR REPLACE TABLE gold_segment_delay AS
WITH ordered AS (
    SELECT
        trip_id, start_date, stop_id, stop_sequence, observed_delay_s,
        lag(stop_id)          OVER w AS prev_stop_id,
        lag(observed_delay_s) OVER w AS prev_delay_s
    FROM silver_stop_arrivals
    WINDOW w AS (PARTITION BY trip_id, start_date ORDER BY stop_sequence)
)
SELECT
    o.prev_stop_id                                              AS from_stop_id,
    sf.stop_name                                                AS from_stop,
    o.stop_id                                                   AS to_stop_id,
    st.stop_name                                                AS to_stop,
    count(*)                                                    AS traversals,
    avg(o.observed_delay_s - o.prev_delay_s)                    AS delay_added_mean_s,
    quantile_cont(o.observed_delay_s - o.prev_delay_s, 0.9)     AS delay_added_p90_s
FROM ordered o
LEFT JOIN stg_stops sf ON sf.stop_id = o.prev_stop_id
LEFT JOIN stg_stops st ON st.stop_id = o.stop_id
WHERE o.prev_stop_id IS NOT NULL
GROUP BY ALL;

-- Operator-reported vs position-inferred delay, to validate the feed itself.
CREATE OR REPLACE TABLE gold_reported_vs_observed AS
SELECT
    a.trip_id,
    a.start_date,
    a.stop_id,
    a.observed_delay_s,
    o.delay_s                                                   AS reported_delay_s
FROM silver_stop_arrivals a
ASOF JOIN silver_trip_observations o
  ON a.trip_id = o.trip_id AND a.start_date = o.start_date AND a.actual_ts >= o.obs_ts;

-- Service alerts, deduplicated across snapshots.
CREATE OR REPLACE TABLE gold_alerts AS
SELECT
    alert_id,
    min(fetched_at)                                             AS first_seen,
    max(fetched_at)                                             AS last_seen,
    any_value(effect)                                           AS effect,
    any_value(list_distinct(list_transform(route_ids, lambda r: left(r, 2)))) AS nucleo_codes,
    any_value(route_ids)                                        AS route_ids,
    any_value(coalesce(header, description))                    AS text
FROM raw_alerts
GROUP BY alert_id;
