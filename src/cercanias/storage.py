"""Bronze layer: append-only, date-partitioned Parquet files.

Layout::

    data/bronze/<feed>/date=YYYY-MM-DD/part-<HHMMSS>-<n>.parquet

Small files are produced while collecting; ``compact_day`` merges a finished
day into a single file so DuckDB scans stay fast.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

TS = pa.timestamp("us", tz="UTC")

SCHEMAS: dict[str, pa.Schema] = {
    "trip_updates": pa.schema(
        [
            ("fetched_at", TS),
            ("feed_ts", TS),
            ("entity_id", pa.string()),
            ("trip_id", pa.string()),
            ("route_id", pa.string()),
            ("start_date", pa.string()),
            ("start_time", pa.string()),
            ("trip_schedule_relationship", pa.string()),
            ("vehicle_id", pa.string()),
            ("trip_delay_s", pa.int32()),
            ("update_ts", TS),
            ("stop_sequence", pa.int32()),
            ("stop_id", pa.string()),
            ("arrival_delay_s", pa.int32()),
            ("arrival_time", TS),
            ("departure_delay_s", pa.int32()),
            ("departure_time", TS),
            ("stop_schedule_relationship", pa.string()),
        ]
    ),
    "vehicle_positions": pa.schema(
        [
            ("fetched_at", TS),
            ("feed_ts", TS),
            ("entity_id", pa.string()),
            ("trip_id", pa.string()),
            ("route_id", pa.string()),
            ("start_date", pa.string()),
            ("vehicle_id", pa.string()),
            ("vehicle_label", pa.string()),
            ("latitude", pa.float64()),
            ("longitude", pa.float64()),
            ("bearing", pa.float32()),
            ("speed_mps", pa.float32()),
            ("current_status", pa.string()),
            ("stop_id", pa.string()),
            ("current_stop_sequence", pa.int32()),
            ("position_ts", TS),
        ]
    ),
    "alerts": pa.schema(
        [
            ("fetched_at", TS),
            ("feed_ts", TS),
            ("alert_id", pa.string()),
            ("cause", pa.string()),
            ("effect", pa.string()),
            ("active_start", TS),
            ("active_end", TS),
            ("route_ids", pa.list_(pa.string())),
            ("stop_ids", pa.list_(pa.string())),
            ("header", pa.string()),
            ("description", pa.string()),
        ]
    ),
}


def to_table(feed: str, rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(rows, schema=SCHEMAS[feed])


class BronzeWriter:
    """Buffers parsed rows per feed and flushes them as partitioned Parquet."""

    def __init__(self, root: Path):
        self.root = root
        self._buffers: dict[str, list[dict]] = defaultdict(list)
        self._counter = 0

    def add(self, feed: str, rows: list[dict]) -> None:
        self._buffers[feed].extend(rows)

    def pending(self) -> int:
        return sum(len(v) for v in self._buffers.values())

    def flush(self) -> list[Path]:
        written: list[Path] = []
        for feed, rows in self._buffers.items():
            if not rows:
                continue
            table = to_table(feed, rows)
            # Partition by the UTC date the snapshot was fetched.
            by_day: dict[str, list[int]] = defaultdict(list)
            for i, r in enumerate(rows):
                by_day[r["fetched_at"].strftime("%Y-%m-%d")].append(i)
            for day, idx in by_day.items():
                self._counter += 1
                stamp = rows[idx[0]]["fetched_at"].strftime("%H%M%S")
                name = f"part-{stamp}-{self._counter:05d}.parquet"
                path = self.root / feed / f"date={day}" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                pq.write_table(table.take(idx), path, compression="zstd")
                written.append(path)
        self._buffers.clear()
        return written


def compact_day(root: Path, feed: str, day: str) -> Path | None:
    """Merge all part files of one feed/day into ``data.parquet``."""
    folder = root / feed / f"date={day}"
    parts = sorted(folder.glob("part-*.parquet"))
    if not parts:
        return None
    existing = folder / "data.parquet"
    sources = ([existing] if existing.exists() else []) + parts
    table = pa.concat_tables([pq.read_table(p, schema=SCHEMAS[feed]) for p in sources])
    table = table.sort_by([("fetched_at", "ascending")])
    tmp = folder / "data.parquet.tmp"
    pq.write_table(table, tmp, compression="zstd")
    tmp.replace(existing)
    for p in parts:
        p.unlink()
    return existing


def days_with_parts(root: Path, feed: str, before: datetime | None = None) -> list[str]:
    days = []
    for folder in sorted((root / feed).glob("date=*")):
        day = folder.name.removeprefix("date=")
        if before and day >= before.strftime("%Y-%m-%d"):
            continue
        if any(folder.glob("part-*.parquet")):
            days.append(day)
    return days
