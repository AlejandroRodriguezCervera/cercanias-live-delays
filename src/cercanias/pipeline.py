"""Build the DuckDB warehouse (static staging -> silver -> gold) from bronze."""

from __future__ import annotations

import logging
from importlib import resources
from pathlib import Path
from string import Template

import duckdb

from .config import (
    MAX_PLAUSIBLE_DELAY_S,
    MIN_PLAUSIBLE_DELAY_S,
    NUCLEOS,
    ON_TIME_THRESHOLD_S,
    Settings,
)

log = logging.getLogger(__name__)

SQL_FILES = ("00_sources.sql", "01_static.sql", "10_silver.sql", "20_gold.sql")


def _render(name: str, params: dict[str, str]) -> str:
    text = resources.files("cercanias.sql").joinpath(name).read_text(encoding="utf-8")
    return Template(text).substitute(params)


def connect(path: Path | str) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(str(path))
    con.execute("SET TimeZone = 'UTC'")
    return con


def create_raw_views(con: duckdb.DuckDBPyConnection, bronze: Path) -> None:
    """One view per feed over its Parquet files; empty typed table if none exist."""
    from .storage import SCHEMAS

    for feed, schema in SCHEMAS.items():
        name = f"raw_{feed}"
        con.execute(f"DROP VIEW IF EXISTS {name}")
        con.execute(f"DROP TABLE IF EXISTS {name}")
        if any((bronze / feed).glob("*/*.parquet")):
            glob = (bronze / feed).as_posix() + "/*/*.parquet"
            con.execute(
                f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{glob}', "
                "hive_partitioning = true, union_by_name = true)"
            )
        else:
            empty = schema.empty_table()  # noqa: F841 - referenced by DuckDB below
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM empty")


def build(settings: Settings, con: duckdb.DuckDBPyConnection | None = None) -> dict[str, int]:
    """Run every SQL model in order. Returns row counts per table."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    con = con or connect(settings.warehouse)
    params = {
        "BRONZE": settings.bronze_dir.as_posix(),
        "STATIC": settings.static_dir.as_posix(),
        "ON_TIME_S": str(ON_TIME_THRESHOLD_S),
        "MIN_DELAY_S": str(MIN_PLAUSIBLE_DELAY_S),
        "MAX_DELAY_S": str(MAX_PLAUSIBLE_DELAY_S),
    }
    create_raw_views(con, settings.bronze_dir)
    for name in SQL_FILES:
        log.info("running %s", name)
        con.execute(_render(name, params))
    con.execute("CREATE OR REPLACE TABLE dim_nucleo (nucleo_code VARCHAR, nucleo VARCHAR)")
    con.executemany("INSERT INTO dim_nucleo VALUES (?, ?)", list(NUCLEOS.items()))
    tables = [
        r[0]
        for r in con.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_type = 'BASE TABLE' ORDER BY 1"
        ).fetchall()
    ]
    return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def rebuild(settings: Settings):
    """Build into a temporary file and swap it in atomically.

    DuckDB allows a single writer, so readers (the dashboard) keep using the
    previous warehouse until the new one is complete. Returns (counts, checks).
    """
    from .quality import run_checks

    tmp = settings.warehouse.with_suffix(".building.duckdb")
    tmp.unlink(missing_ok=True)
    con = connect(tmp)
    try:
        counts = build(settings, con)
        results = run_checks(con)
    finally:
        con.close()
    tmp.replace(settings.warehouse)
    return counts, results
