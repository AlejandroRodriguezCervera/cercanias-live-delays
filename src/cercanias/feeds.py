"""Parse GTFS-Realtime protobuf messages into flat, typed records.

Each parser returns a list of dicts whose keys match the bronze Parquet schemas
in :mod:`cercanias.storage`. Parsing is pure (no I/O) so it is easy to test.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from google.transit import gtfs_realtime_pb2 as rt

FEEDS = ("trip_updates", "vehicle_positions", "alerts")

_TRIP_REL = rt.TripDescriptor.ScheduleRelationship.Name
_STU_REL = rt.TripUpdate.StopTimeUpdate.ScheduleRelationship.Name
_VEH_STATUS = rt.VehiclePosition.VehicleStopStatus.Name
_CAUSE = rt.Alert.Cause.Name
_EFFECT = rt.Alert.Effect.Name


def decode(payload: bytes) -> rt.FeedMessage:
    msg = rt.FeedMessage()
    msg.ParseFromString(payload)
    return msg


def feed_timestamp(msg: rt.FeedMessage) -> datetime | None:
    ts = msg.header.timestamp
    return datetime.fromtimestamp(ts, UTC) if ts else None


def _ts(value: int) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if value else None


def _opt(msg: Any, field: str) -> Any:
    """Return the field value if explicitly set, else None (proto2 semantics)."""
    return getattr(msg, field) if msg.HasField(field) else None


def _translated(text: rt.TranslatedString) -> str | None:
    if not text.translation:
        return None
    for tr in text.translation:
        if tr.language in ("es", ""):
            return tr.text
    return text.translation[0].text


def parse_trip_updates(msg: rt.FeedMessage, fetched_at: datetime) -> list[dict]:
    """One row per stop_time_update; trips without updates yield a single row.

    Renfe's Cercanías feed often reports only a trip-level ``delay`` and no
    per-stop updates, so the trip-level fields are kept on every row.
    """
    feed_ts = feed_timestamp(msg)
    rows: list[dict] = []
    for ent in msg.entity:
        if not ent.HasField("trip_update"):
            continue
        tu = ent.trip_update
        trip = tu.trip
        base = {
            "fetched_at": fetched_at,
            "feed_ts": feed_ts,
            "entity_id": ent.id,
            "trip_id": trip.trip_id or None,
            "route_id": trip.route_id or None,
            "start_date": trip.start_date or None,
            "start_time": trip.start_time or None,
            "trip_schedule_relationship": _TRIP_REL(trip.schedule_relationship),
            "vehicle_id": tu.vehicle.id or None if tu.HasField("vehicle") else None,
            "trip_delay_s": _opt(tu, "delay"),
            "update_ts": _ts(tu.timestamp),
        }
        if not tu.stop_time_update:
            rows.append(base | _empty_stu())
            continue
        for stu in tu.stop_time_update:
            arr = stu.arrival if stu.HasField("arrival") else None
            dep = stu.departure if stu.HasField("departure") else None
            rows.append(
                base
                | {
                    "stop_sequence": _opt(stu, "stop_sequence"),
                    "stop_id": stu.stop_id or None,
                    "arrival_delay_s": _opt(arr, "delay") if arr else None,
                    "arrival_time": _ts(arr.time) if arr else None,
                    "departure_delay_s": _opt(dep, "delay") if dep else None,
                    "departure_time": _ts(dep.time) if dep else None,
                    "stop_schedule_relationship": _STU_REL(stu.schedule_relationship),
                }
            )
    return rows


def _empty_stu() -> dict:
    return {
        "stop_sequence": None,
        "stop_id": None,
        "arrival_delay_s": None,
        "arrival_time": None,
        "departure_delay_s": None,
        "departure_time": None,
        "stop_schedule_relationship": None,
    }


def parse_vehicle_positions(msg: rt.FeedMessage, fetched_at: datetime) -> list[dict]:
    feed_ts = feed_timestamp(msg)
    rows: list[dict] = []
    for ent in msg.entity:
        if not ent.HasField("vehicle"):
            continue
        vp = ent.vehicle
        pos = vp.position if vp.HasField("position") else None
        rows.append(
            {
                "fetched_at": fetched_at,
                "feed_ts": feed_ts,
                "entity_id": ent.id,
                "trip_id": vp.trip.trip_id or None,
                "route_id": vp.trip.route_id or None,
                "start_date": vp.trip.start_date or None,
                "vehicle_id": vp.vehicle.id or None,
                "vehicle_label": vp.vehicle.label or None,
                "latitude": pos.latitude if pos else None,
                "longitude": pos.longitude if pos else None,
                "bearing": _opt(pos, "bearing") if pos else None,
                "speed_mps": _opt(pos, "speed") if pos else None,
                "current_status": _VEH_STATUS(vp.current_status)
                if vp.HasField("current_status")
                else None,
                "stop_id": vp.stop_id or None,
                "current_stop_sequence": _opt(vp, "current_stop_sequence"),
                "position_ts": _ts(vp.timestamp),
            }
        )
    return rows


def parse_alerts(msg: rt.FeedMessage, fetched_at: datetime) -> list[dict]:
    feed_ts = feed_timestamp(msg)
    rows: list[dict] = []
    for ent in msg.entity:
        if not ent.HasField("alert"):
            continue
        al = ent.alert
        period = al.active_period[0] if al.active_period else None
        rows.append(
            {
                "fetched_at": fetched_at,
                "feed_ts": feed_ts,
                "alert_id": ent.id,
                "cause": _CAUSE(al.cause),
                "effect": _EFFECT(al.effect),
                "active_start": _ts(period.start) if period else None,
                "active_end": _ts(period.end) if period else None,
                "route_ids": sorted({ie.route_id for ie in al.informed_entity if ie.route_id}),
                "stop_ids": sorted({ie.stop_id for ie in al.informed_entity if ie.stop_id}),
                "header": _translated(al.header_text),
                "description": _translated(al.description_text),
            }
        )
    return rows


PARSERS = {
    "trip_updates": parse_trip_updates,
    "vehicle_positions": parse_vehicle_positions,
    "alerts": parse_alerts,
}
