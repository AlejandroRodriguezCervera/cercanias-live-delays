-- Silver layer: deduplicated, typed observations at a meaningful grain.

CREATE OR REPLACE MACRO local_ts(service_date, secs) AS
    timezone('Europe/Madrid', service_date::TIMESTAMP + to_seconds(secs));

-- 1) One delay observation per trip and feed snapshot.
--    Renfe's Cercanías feed does not publish a delay field: each trip carries a
--    single stop_time_update with the *predicted arrival time* at the next
--    stop. Delay = predicted time - scheduled time at that stop. If a feed ever
--    provides an explicit delay (trip-level or per stop), that value is used.
CREATE OR REPLACE TABLE silver_trip_observations AS
WITH snap AS (
    SELECT
        trip_id,
        coalesce(feed_ts, fetched_at)                                        AS obs_ts,
        any_value(start_date)                                                AS rt_start_date,
        any_value(route_id)                                                  AS rt_route_id,
        bool_or(trip_schedule_relationship = 'CANCELED')                     AS cancelled,
        max(trip_delay_s)                                                    AS trip_delay_s,
        arg_min(stop_id, coalesce(stop_sequence, 0))                         AS next_stop_id,
        arg_min(coalesce(arrival_delay_s, departure_delay_s), coalesce(stop_sequence, 0))
                                                                             AS stop_delay_s,
        arg_min(coalesce(arrival_time, departure_time), coalesce(stop_sequence, 0))
                                                                             AS predicted_ts
    FROM raw_trip_updates
    WHERE trip_id IS NOT NULL
    GROUP BY trip_id, coalesce(feed_ts, fetched_at)
),
dated AS (
    SELECT
        s.*,
        d.route_id, d.line, d.nucleo_code, d.n_stops,
        coalesce(
            strptime(s.rt_start_date, '%Y%m%d')::DATE,
            d.service_date,
            timezone('Europe/Madrid', s.obs_ts)::DATE
        )                                                                    AS service_date
    FROM snap s
    LEFT JOIN dim_trip d USING (trip_id)
)
SELECT
    x.trip_id,
    x.service_date,
    strftime(x.service_date, '%Y%m%d')                                       AS start_date,
    coalesce(x.route_id, x.rt_route_id)                                      AS route_id,
    x.line,
    coalesce(x.nucleo_code, left(x.trip_id, 2))                              AS nucleo_code,
    x.obs_ts,
    x.cancelled,
    x.next_stop_id,
    st.stop_sequence                                                         AS next_stop_sequence,
    x.n_stops,
    x.predicted_ts,
    local_ts(x.service_date, st.sched_arrival_s)                             AS sched_ts,
    coalesce(
        x.trip_delay_s,
        x.stop_delay_s,
        epoch(x.predicted_ts) - epoch(local_ts(x.service_date, st.sched_arrival_s))
    )::INTEGER                                                               AS delay_raw_s,
    -- The feed occasionally publishes impossible predictions (arrival times in
    -- the past, trains half an hour early). They are kept in delay_raw_s but
    -- excluded from delay_s; quality.py tracks how often this happens.
    CASE WHEN delay_raw_s BETWEEN ${MIN_DELAY_S} AND ${MAX_DELAY_S} THEN delay_raw_s END
                                                                             AS delay_s
FROM dated x
LEFT JOIN stg_stop_times st ON st.trip_id = x.trip_id AND st.stop_id = x.next_stop_id
-- a stop can appear twice on loop lines: keep the visit closest in time
QUALIFY row_number() OVER (
    PARTITION BY x.trip_id, x.obs_ts
    ORDER BY abs(coalesce(epoch(x.predicted_ts)
                          - epoch(local_ts(x.service_date, st.sched_arrival_s)), 0))
) = 1;

-- 2) One row per trip and service day.
--
--    `completed` marks trips whose final delay can be trusted. A collection
--    window is a biased sample: trains scheduled to arrive *before* the
--    collector started but still running late are caught finishing, while
--    their on-time siblings are already gone. So a trip only counts when
--      a) the collector was running at its scheduled departure,
--      b) it was tracked to the terminus (or past its scheduled arrival), and
--      c) it then left the feed while the collector was still running.
CREATE OR REPLACE TABLE silver_trips AS
WITH snapshots AS (
    SELECT DISTINCT obs_ts FROM silver_trip_observations
),
agg AS (
    SELECT
        o.trip_id,
        o.start_date,
        o.service_date,
        any_value(o.route_id)                                   AS route_id,
        any_value(o.line)                                       AS line,
        any_value(o.nucleo_code)                                AS nucleo_code,
        any_value(d.n_stops)                                    AS n_stops,
        any_value(d.sched_start_s)                              AS sched_start_s,
        any_value(d.sched_end_s)                                AS sched_end_s,
        any_value(d.last_stop_id)                               AS last_stop_id,
        min(o.obs_ts)                                           AS first_seen,
        max(o.obs_ts)                                           AS last_seen,
        count(*)                                                AS n_obs,
        bool_or(o.cancelled)                                    AS cancelled,
        arg_min(o.delay_s, o.obs_ts) FILTER (WHERE o.delay_s IS NOT NULL) AS delay_first_s,
        arg_max(o.delay_s, o.obs_ts) FILTER (WHERE o.delay_s IS NOT NULL) AS delay_last_s,
        max(o.delay_s)                                          AS delay_max_s,
        avg(o.delay_s)                                          AS delay_mean_s,
        arg_max(o.next_stop_id, o.obs_ts)                       AS last_next_stop_id,
        any_value(d.trip_id) IS NOT NULL                        AS matched_schedule
    FROM silver_trip_observations o
    LEFT JOIN dim_trip d USING (trip_id)
    GROUP BY o.trip_id, o.start_date, o.service_date
),
flags AS (
    SELECT
        a.*,
        local_ts(a.service_date, a.sched_start_s)               AS sched_start_ts,
        local_ts(a.service_date, a.sched_end_s)                 AS sched_end_ts,
        EXISTS (
            SELECT 1 FROM snapshots s
            WHERE s.obs_ts BETWEEN local_ts(a.service_date, a.sched_start_s) - INTERVAL 3 MINUTE
                               AND local_ts(a.service_date, a.sched_start_s) + INTERVAL 3 MINUTE
        )                                                       AS seen_from_start,
        EXISTS (
            SELECT 1 FROM snapshots s
            WHERE s.obs_ts BETWEEN a.last_seen + INTERVAL 1 MINUTE
                               AND a.last_seen + INTERVAL 10 MINUTE
        )                                                       AS left_feed
    FROM agg a
)
SELECT
    * EXCLUDE (last_stop_id, last_next_stop_id),
    coalesce(
        seen_from_start
        AND left_feed
        AND (last_next_stop_id = last_stop_id OR last_seen >= sched_end_ts - INTERVAL 5 MINUTE),
        false
    )                                                           AS completed
FROM flags;

-- 3) Observed stop arrivals inferred from vehicle positions.
--    The first snapshot where a train is STOPPED_AT a stop approximates its
--    arrival (resolution = poll interval). Comparing it with the timetable gives
--    a delay measured independently of the operator's own prediction.
CREATE OR REPLACE TABLE silver_stop_arrivals AS
WITH stopped AS (
    SELECT
        v.trip_id,
        v.stop_id,
        coalesce(strptime(any_value(v.start_date), '%Y%m%d')::DATE,
                 any_value(d.service_date),
                 timezone('Europe/Madrid', min(coalesce(v.position_ts, v.feed_ts, v.fetched_at)))::DATE)
                                                            AS service_date,
        min(coalesce(v.position_ts, v.feed_ts, v.fetched_at)) AS actual_ts
    FROM raw_vehicle_positions v
    LEFT JOIN dim_trip d USING (trip_id)
    WHERE v.current_status = 'STOPPED_AT'
      AND v.trip_id IS NOT NULL
      AND v.stop_id IS NOT NULL
    GROUP BY v.trip_id, v.stop_id
)
SELECT
    s.trip_id,
    s.service_date,
    strftime(s.service_date, '%Y%m%d')                      AS start_date,
    s.stop_id,
    st.stop_sequence,
    s.actual_ts,
    local_ts(s.service_date, st.sched_arrival_s)            AS sched_ts,
    (epoch(s.actual_ts) - epoch(local_ts(s.service_date, st.sched_arrival_s)))::INTEGER
                                                            AS observed_delay_s
FROM stopped s
JOIN stg_stop_times st USING (trip_id, stop_id)
QUALIFY row_number() OVER (
    PARTITION BY s.trip_id, s.stop_id
    ORDER BY abs(epoch(s.actual_ts) - epoch(local_ts(s.service_date, st.sched_arrival_s)))
) = 1;
