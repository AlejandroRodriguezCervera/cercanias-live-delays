from datetime import timedelta

import pyarrow.parquet as pq

from cercanias.feeds import parse_trip_updates
from cercanias.storage import BronzeWriter, compact_day, days_with_parts

from .conftest import T0, make_trip_updates


def test_flush_partitions_by_day_and_compacts(tmp_path):
    w = BronzeWriter(tmp_path)
    for i in range(3):
        ts = T0 + timedelta(hours=10 * i)  # spans two UTC days
        w.add("trip_updates", parse_trip_updates(make_trip_updates(ts, [("T1", i, False)]), ts))
        w.flush()
    days = days_with_parts(tmp_path, "trip_updates")
    assert days == ["2026-12-14", "2026-12-15"]
    out = compact_day(tmp_path, "trip_updates", "2026-12-14")
    assert pq.read_table(out).num_rows == 2
    assert not list(out.parent.glob("part-*"))
