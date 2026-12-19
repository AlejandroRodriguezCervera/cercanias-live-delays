from datetime import UTC, datetime

from google.transit import gtfs_realtime_pb2 as rt

from cercanias.feeds import decode, parse_alerts, parse_trip_updates, parse_vehicle_positions

from .conftest import T0, make_positions, make_trip_updates


def test_trip_level_delay_without_stop_updates():
    msg = decode(make_trip_updates(T0, [("T1", 120, False)]).SerializeToString())
    rows = parse_trip_updates(msg, T0)
    assert len(rows) == 1
    assert rows[0]["trip_delay_s"] == 120
    assert rows[0]["stop_id"] is None
    assert rows[0]["feed_ts"] == T0


def test_unset_delay_is_none_not_zero():
    rows = parse_trip_updates(make_trip_updates(T0, [("T3", None, True)]), T0)
    assert rows[0]["trip_delay_s"] is None
    assert rows[0]["trip_schedule_relationship"] == "CANCELED"


def test_stop_time_updates_expand_to_rows():
    msg = make_trip_updates(T0, [("T1", None, False)])
    tu = msg.entity[0].trip_update
    for seq, stop, delay in [(2, "B", 60), (3, "C", 90)]:
        stu = tu.stop_time_update.add()
        stu.stop_sequence = seq
        stu.stop_id = stop
        stu.arrival.delay = delay
    rows = parse_trip_updates(msg, T0)
    assert [(r["stop_id"], r["arrival_delay_s"]) for r in rows] == [("B", 60), ("C", 90)]
    assert all(r["departure_delay_s"] is None for r in rows)


def test_vehicle_positions():
    rows = parse_vehicle_positions(make_positions(T0, [("T1", "B", "STOPPED_AT")]), T0)
    assert rows[0]["current_status"] == "STOPPED_AT"
    assert rows[0]["stop_id"] == "B"
    assert abs(rows[0]["latitude"] - 40.4) < 1e-5


def test_alerts():
    msg = rt.FeedMessage()
    msg.header.gtfs_realtime_version = "2.0"
    ent = msg.entity.add()
    ent.id = "a1"
    ent.alert.effect = rt.Alert.SIGNIFICANT_DELAYS
    ent.alert.informed_entity.add().route_id = "10T0001C3"
    tr = ent.alert.header_text.translation.add()
    tr.language = "es"
    tr.text = "Retrasos en C3"
    rows = parse_alerts(msg, datetime(2026, 1, 1, tzinfo=UTC))
    assert rows[0]["effect"] == "SIGNIFICANT_DELAYS"
    assert rows[0]["route_ids"] == ["10T0001C3"]
    assert rows[0]["header"] == "Retrasos en C3"
