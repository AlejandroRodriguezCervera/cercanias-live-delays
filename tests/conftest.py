"""Synthetic GTFS + GTFS-RT fixtures so the pipeline can be tested offline."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from google.transit import gtfs_realtime_pb2 as rt

from cercanias.config import Settings
from cercanias.feeds import parse_trip_updates, parse_vehicle_positions
from cercanias.static_gtfs import archive_static
from cercanias.storage import BronzeWriter

SERVICE_DATE = "20261214"  # a Monday
# 08:00 local (CET, UTC+1) on the service date
T0 = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)


def make_trip_updates(ts: datetime, trips: list[tuple[str, int | None, bool]]) -> rt.FeedMessage:
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(ts.timestamp())
    for trip_id, delay, cancelled in trips:
        ent = msg.entity.add()
        ent.id = trip_id
        tu = ent.trip_update
        tu.trip.trip_id = trip_id
        tu.trip.start_date = SERVICE_DATE
        if cancelled:
            tu.trip.schedule_relationship = rt.TripDescriptor.CANCELED
        if delay is not None:
            tu.delay = delay
    return msg


def make_positions(ts: datetime, vehicles: list[tuple[str, str, str]]) -> rt.FeedMessage:
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(ts.timestamp())
    for trip_id, stop_id, status in vehicles:
        ent = msg.entity.add()
        ent.id = f"v-{trip_id}"
        vp = ent.vehicle
        vp.trip.trip_id = trip_id
        vp.trip.start_date = SERVICE_DATE
        vp.vehicle.id = f"veh-{trip_id}"
        vp.position.latitude = 40.4
        vp.position.longitude = -3.7
        vp.stop_id = stop_id
        vp.current_status = rt.VehiclePosition.VehicleStopStatus.Value(status)
        vp.timestamp = int(ts.timestamp())
    return msg


def static_zip() -> bytes:
    """A tiny GTFS zip, padded with spaces like Renfe's real files."""
    files = {
        "routes.txt": "route_id,route_short_name,route_long_name,route_type\n"
        "10T0001C3  ,C3  ,Aranjuez - Chamartín    ,2\n"
        "51T0001R2  ,R2  ,Castelldefels - Granollers,2\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
        "A,Aranjuez,40.03,-3.60\nB,Pinto,40.24,-3.70\nC,Atocha,40.40,-3.69\n",
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,"
        "start_date,end_date\n1054L,1,0,0,0,0,0,0,20261214,20261214\n"
        "5154L,1,0,0,0,0,0,0,20261214  ,20261214  \n",
        "trips.txt": "route_id,service_id,trip_id\n"
        "10T0001C3,1054L,T1\n10T0001C3,1054L,T2\n51T0001R2,5154L,T3\n"
        "10T0001C3,1054L,1054L23001C3\n10T0001C3,1054L,T4\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
        "T1,08:00:00,08:00:00,A,001\nT1,08:20:00,08:21:00,B,002\nT1,08:40:00,08:40:00,C,003\n"
        "T2,08:10:00,08:10:00,A,001\nT2,08:30:00,08:31:00,B,002\nT2,08:50:00,08:50:00,C,003\n"
        "T3,08:05:00,08:05:00,A,001\nT3,08:45:00,08:45:00,C,002\n"
        "1054L23001C3,08:15:00,08:15:00,A,001\n1054L23001C3,08:35:00,08:36:00,B,002  \n"
        "1054L23001C3,08:55:00,08:55:00,C,003\n"
        "T4,07:30:00,07:30:00,A,001\nT4,08:05:00,08:05:00,C,002\n",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def make_renfe_style_update(ts: datetime, trip_id: str, stop_id: str, predicted: datetime):
    """Renfe's real format: no delay field, no start_date, one stop with arrival.time."""
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    msg.header.timestamp = int(ts.timestamp())
    ent = msg.entity.add()
    ent.id = f"TUUPDATE_{trip_id}"
    stu = ent.trip_update.stop_time_update.add()
    ent.trip_update.trip.trip_id = trip_id
    stu.stop_id = stop_id
    stu.arrival.time = int(predicted.timestamp())
    return msg


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    s = Settings(data_dir=tmp_path / "data")
    archive_static(static_zip(), s.static_dir, snapshot="20261213")
    writer = BronzeWriter(s.bronze_dir)
    # T1: 2 min late -> 5 min late. T2: on time. T3: cancelled.
    # T4 was scheduled to depart before collection started and is running 10 min late.
    snaps = [
        (
            T0 + timedelta(minutes=5),
            [("T1", 120, False), ("T2", 0, False), ("T3", None, True), ("T4", 600, False)],
        ),
        (T0 + timedelta(minutes=25), [("T1", 240, False), ("T2", 30, False), ("T3", None, True)]),
        (T0 + timedelta(minutes=45), [("T1", 300, False), ("T2", 60, False)]),
    ]
    for ts, trips in snaps:
        writer.add("trip_updates", parse_trip_updates(make_trip_updates(ts, trips), ts))
    # T1 observed STOPPED_AT B at 08:24 local (4 min late) and C at 08:45 (5 min late)
    for ts, vehicles in [
        (T0 + timedelta(minutes=24), [("T1", "B", "STOPPED_AT")]),
        (T0 + timedelta(minutes=24, seconds=30), [("T1", "B", "STOPPED_AT")]),
        (T0 + timedelta(minutes=35), [("T1", "C", "IN_TRANSIT_TO")]),
        (T0 + timedelta(minutes=45), [("T1", "C", "STOPPED_AT")]),
    ]:
        writer.add("vehicle_positions", parse_vehicle_positions(make_positions(ts, vehicles), ts))
    # Renfe-style trip: predicted at B (sched 08:35 local) for 08:42 -> 7 min late,
    # then at C (sched 08:55) for 08:58 -> 3 min late.
    for ts, stop, pred in [
        (T0 + timedelta(minutes=30), "B", T0 + timedelta(minutes=42)),
        (T0 + timedelta(minutes=50), "C", T0 + timedelta(minutes=58)),
    ]:
        msg = make_renfe_style_update(ts, "1054L23001C3", stop, pred)
        writer.add("trip_updates", parse_trip_updates(msg, ts))
    # Heartbeat snapshots every 5 min (only the cancelled T3) so the collector
    # is "running" around every scheduled departure and after every arrival.
    for minute in range(-2, 66, 5):
        ts = T0 + timedelta(minutes=minute)
        writer.add(
            "trip_updates", parse_trip_updates(make_trip_updates(ts, [("T3", None, True)]), ts)
        )
    writer.flush()
    return s
