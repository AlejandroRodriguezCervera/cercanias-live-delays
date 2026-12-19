"""Download Renfe's static GTFS and archive it as dated Parquet snapshots.

Renfe publishes a rolling ~30-day schedule: every ``service_id`` is a single
calendar date, and past dates drop out of the file. To join historical
real-time data with the schedule that was valid at the time, each download is
kept as its own snapshot (``data/static/<YYYYMMDD>/*.parquet``). The staging
SQL unions all snapshots and keeps the most recent version of each trip.

The raw text files are fixed-width padded, so every column is trimmed here.
"""

from __future__ import annotations

import io
import logging
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import httpx

from .config import Settings

log = logging.getLogger(__name__)

TABLES = ("routes", "stops", "trips", "stop_times", "calendar")


def download_static(settings: Settings) -> Path:
    log.info("downloading %s", settings.static_gtfs_url)
    resp = httpx.get(settings.static_gtfs_url, timeout=180, follow_redirects=True)
    resp.raise_for_status()
    return archive_static(resp.content, settings.static_dir)


def archive_static(payload: bytes, static_dir: Path, snapshot: str | None = None) -> Path:
    """Convert a GTFS zip into a trimmed Parquet snapshot folder."""
    snapshot = snapshot or datetime.now(UTC).strftime("%Y%m%d")
    target = static_dir / snapshot
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(io.BytesIO(payload)) as zf:
        names = {Path(n).name: n for n in zf.namelist() if n.endswith(".txt")}
        missing = [f"{t}.txt" for t in TABLES if f"{t}.txt" not in names]
        if missing:
            raise ValueError(f"static GTFS is missing {missing}")
        con = duckdb.connect()
        for table in TABLES:
            src = Path(tmp) / f"{table}.txt"
            src.write_bytes(zf.read(names[f"{table}.txt"]))
            cols = con.execute(
                f"DESCRIBE SELECT * FROM read_csv('{src.as_posix()}', header=true, "
                "all_varchar=true)"
            ).fetchall()
            trimmed = ", ".join(f'trim("{c[0]}") AS "{c[0].strip()}"' for c in cols)
            con.execute(
                f"COPY (SELECT {trimmed} FROM read_csv('{src.as_posix()}', header=true, "
                f"all_varchar=true)) TO '{(target / f'{table}.parquet').as_posix()}' "
                "(FORMAT parquet, COMPRESSION zstd)"
            )
    log.info("static snapshot written to %s", target)
    return target
