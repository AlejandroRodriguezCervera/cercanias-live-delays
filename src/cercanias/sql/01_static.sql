-- Staging of the static GTFS schedule from all archived snapshots.
-- ${STATIC}/<YYYYMMDD>/<table>.parquet ; the newest snapshot wins per key.
-- Times past midnight (e.g. 25:10:00) are kept as seconds since the start of
-- the service day.

CREATE OR REPLACE MACRO gtfs_seconds(t) AS
    CAST(split_part(t, ':', 1) AS INTEGER) * 3600
  + CAST(split_part(t, ':', 2) AS INTEGER) * 60
  + CAST(split_part(t, ':', 3) AS INTEGER);

CREATE OR REPLACE MACRO snapshot_of(f) AS regexp_extract(f, '(\d{8})[/\\][a-z_]+\.parquet$$', 1);

CREATE OR REPLACE TABLE stg_routes AS
SELECT route_id, route_short_name AS line, route_long_name, left(route_id, 2) AS nucleo_code
FROM read_parquet('${STATIC}/*/routes.parquet', filename = true, union_by_name = true)
QUALIFY row_number() OVER (PARTITION BY route_id ORDER BY snapshot_of(filename) DESC) = 1;

CREATE OR REPLACE TABLE stg_stops AS
SELECT stop_id, stop_name, CAST(stop_lat AS DOUBLE) AS stop_lat, CAST(stop_lon AS DOUBLE) AS stop_lon
FROM read_parquet('${STATIC}/*/stops.parquet', filename = true, union_by_name = true)
QUALIFY row_number() OVER (PARTITION BY stop_id ORDER BY snapshot_of(filename) DESC) = 1;

-- In Renfe's feed every service_id is exactly one date.
CREATE OR REPLACE TABLE stg_calendar AS
SELECT service_id, strptime(start_date, '%Y%m%d')::DATE AS service_date
FROM read_parquet('${STATIC}/*/calendar.parquet', filename = true, union_by_name = true)
WHERE start_date = end_date
QUALIFY row_number() OVER (PARTITION BY service_id ORDER BY snapshot_of(filename) DESC) = 1;

CREATE OR REPLACE TABLE stg_trips AS
SELECT trip_id, route_id, service_id, snapshot_of(filename) AS snapshot
FROM read_parquet('${STATIC}/*/trips.parquet', filename = true, union_by_name = true)
QUALIFY row_number() OVER (PARTITION BY trip_id ORDER BY snapshot_of(filename) DESC) = 1;

CREATE OR REPLACE TABLE stg_stop_times AS
SELECT
    st.trip_id,
    CAST(st.stop_sequence AS INTEGER)      AS stop_sequence,
    st.stop_id,
    gtfs_seconds(st.arrival_time)          AS sched_arrival_s,
    gtfs_seconds(st.departure_time)        AS sched_departure_s
FROM read_parquet('${STATIC}/*/stop_times.parquet', filename = true, union_by_name = true) st
JOIN stg_trips t ON t.trip_id = st.trip_id AND t.snapshot = snapshot_of(st.filename);

-- One row per scheduled trip with its service date, line and length.
CREATE OR REPLACE TABLE dim_trip AS
SELECT
    t.trip_id,
    t.route_id,
    r.line,
    r.nucleo_code,
    c.service_date,
    count(*)                               AS n_stops,
    min(st.sched_departure_s)              AS sched_start_s,
    max(st.sched_arrival_s)                AS sched_end_s,
    arg_max(st.stop_id, st.stop_sequence)  AS last_stop_id
FROM stg_trips t
JOIN stg_stop_times st USING (trip_id)
LEFT JOIN stg_routes r USING (route_id)
LEFT JOIN stg_calendar c USING (service_id)
GROUP BY ALL;
