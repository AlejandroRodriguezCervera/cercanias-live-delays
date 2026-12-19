"""Live view: fetch the feeds right now and compute each train's current delay.

Used by the dashboard's "Live now" tab. It reads the GTFS-RT feeds directly
(no collector needed) and joins them in memory with the timetable stored in
the warehouse, using the same delay logic as the silver layer.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa

from .config import MAX_PLAUSIBLE_DELAY_S, MIN_PLAUSIBLE_DELAY_S, NUCLEOS, Settings
from .feeds import decode, feed_timestamp, parse_trip_updates, parse_vehicle_positions
from .storage import to_table

LIVE_SQL = f"""
WITH tu AS (
    SELECT trip_id,
           arg_min(stop_id, coalesce(stop_sequence, 0))                         AS next_stop_id,
           arg_min(coalesce(arrival_time, departure_time), coalesce(stop_sequence, 0))
                                                                                 AS predicted_ts,
           max(trip_delay_s)                                                     AS trip_delay_s,
           bool_or(trip_schedule_relationship = 'CANCELED')                      AS cancelled
    FROM live_tu GROUP BY trip_id
),
delays AS (
    SELECT tu.trip_id, tu.next_stop_id, tu.cancelled,
           coalesce(tu.trip_delay_s,
                    epoch(tu.predicted_ts) - epoch(timezone('Europe/Madrid',
                        d.service_date::TIMESTAMP + to_seconds(st.sched_arrival_s)))) AS delay_s
    FROM tu
    LEFT JOIN wh.dim_trip d USING (trip_id)
    LEFT JOIN wh.stg_stop_times st ON st.trip_id = tu.trip_id AND st.stop_id = tu.next_stop_id
    QUALIFY row_number() OVER (PARTITION BY tu.trip_id ORDER BY abs(coalesce(
        epoch(tu.predicted_ts) - epoch(timezone('Europe/Madrid',
            d.service_date::TIMESTAMP + to_seconds(st.sched_arrival_s))), 0))) = 1
)
SELECT
    v.trip_id,
    d.line,
    coalesce(n.nucleo, left(v.trip_id, 2))                                  AS nucleo,
    v.latitude, v.longitude, v.current_status,
    s.stop_name,
    v.vehicle_label,
    CASE WHEN x.delay_s BETWEEN {MIN_PLAUSIBLE_DELAY_S} AND {MAX_PLAUSIBLE_DELAY_S}
         THEN x.delay_s / 60.0 END                                          AS delay_min,
    coalesce(x.cancelled, false)                                            AS cancelled
FROM live_vp v
LEFT JOIN delays x USING (trip_id)
LEFT JOIN wh.dim_trip d USING (trip_id)
LEFT JOIN wh.stg_stops s ON s.stop_id = v.stop_id
LEFT JOIN nucleos n ON n.nucleo_code = left(v.trip_id, 2)
WHERE v.latitude IS NOT NULL
"""


def fetch(settings: Settings, feed: str, client: httpx.Client) -> bytes:
    resp = client.get(settings.feed_url(feed))
    resp.raise_for_status()
    return resp.content


def live_snapshot(settings: Settings, warehouse: Path | None = None):
    """Return (feed timestamp, DataFrame with one row per running train)."""
    with httpx.Client(timeout=settings.timeout_s, follow_redirects=True) as client:
        tu_msg = decode(fetch(settings, "trip_updates", client))
        vp_msg = decode(fetch(settings, "vehicle_positions", client))
    now = datetime.now(UTC)
    return feed_timestamp(vp_msg) or now, compute(
        to_table("trip_updates", parse_trip_updates(tu_msg, now)),
        to_table("vehicle_positions", parse_vehicle_positions(vp_msg, now)),
        warehouse or settings.warehouse,
    )


def compute(live_tu: pa.Table, live_vp: pa.Table, warehouse: Path):
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute(f"ATTACH '{Path(warehouse).as_posix()}' AS wh (READ_ONLY)")
    con.register("live_tu", live_tu)
    con.register("live_vp", live_vp)
    nucleos = pa.table({"nucleo_code": list(NUCLEOS), "nucleo": list(NUCLEOS.values())})
    con.register("nucleos", nucleos)
    try:
        return con.execute(LIVE_SQL).df()
    finally:
        con.close()
