"""Command-line interface: ``cercanias --help``."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

import typer

from .config import Settings

app = typer.Typer(add_completion=False, help="Renfe Cercanías real-time delay pipeline.")


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


@app.command()
def collect(
    duration: float = typer.Option(None, help="Stop after N seconds (default: run forever)."),
    interval: float = typer.Option(None, help="Seconds between polls (default 30)."),
    flush_every: float = typer.Option(300, help="Seconds between Parquet flushes."),
    build: bool = typer.Option(
        False, "--build", help="Rebuild the warehouse after every flush (live dashboard)."
    ),
) -> None:
    """Poll the GTFS-RT feeds and land snapshots in the bronze layer."""
    from .collector import Collector

    settings = Settings()
    if interval:
        settings = Settings(poll_interval_s=interval)
    on_flush = None
    if build:
        from .pipeline import rebuild

        def on_flush() -> None:
            try:
                rebuild(settings)
            except Exception:  # keep collecting even if a build fails
                logging.getLogger(__name__).exception("warehouse rebuild failed")

    Collector(settings, flush_every_s=flush_every, on_flush=on_flush).run(duration_s=duration)


@app.command("static")
def static_cmd() -> None:
    """Download Renfe's static GTFS schedule."""
    from .static_gtfs import download_static

    download_static(Settings())


@app.command()
def compact() -> None:
    """Merge small Parquet part files of finished days into one file per day."""
    from .feeds import FEEDS
    from .storage import compact_day, days_with_parts

    s = Settings()
    today = datetime.now(UTC)
    for feed in FEEDS:
        for day in days_with_parts(s.bronze_dir, feed, before=today):
            path = compact_day(s.bronze_dir, feed, day)
            typer.echo(f"compacted {feed} {day} -> {path}")


@app.command()
def build() -> None:
    """Build silver and gold tables in DuckDB and run data quality checks."""
    from .pipeline import rebuild

    counts, results = rebuild(Settings())
    for table, n in counts.items():
        typer.echo(f"{table:32s} {n:>10,d}")
    failed = 0
    for r in results:
        mark = "PASS" if r.passed else "FAIL"
        failed += not r.passed
        typer.echo(f"[{mark}] {r.name}: {r.detail}")
    raise typer.Exit(code=1 if failed else 0)


@app.command()
def report(out: str = typer.Option("docs/img", help="Output folder for figures.")) -> None:
    """Render README figures and headline numbers from the warehouse."""
    from pathlib import Path

    import duckdb

    from .report import make_figures

    con = duckdb.connect(str(Settings().warehouse), read_only=True)
    for k, v in make_figures(con, Path(out)).items():
        typer.echo(f"{k:40s} {v}")


@app.command()
def push(
    repo: str = typer.Option(None, help="HF dataset id (default: $CERCANIAS_HF_DATASET)."),
    message: str = typer.Option(None, help="Commit message."),
) -> None:
    """Upload collected Parquet files to a Hugging Face dataset."""
    from .hub import push as hub_push

    hub_push(Settings(), repo, message)


@app.command()
def pull(
    repo: str = typer.Option(None, help="HF dataset id (default: $CERCANIAS_HF_DATASET)."),
    since: str = typer.Option(None, help="Only bronze days from this date (YYYY-MM-DD)."),
    days: int = typer.Option(None, help="Only the last N days of bronze data."),
) -> None:
    """Download the published dataset into the local data directory."""
    from datetime import date, timedelta

    from .hub import pull as hub_pull

    if days and not since:
        since = (date.today() - timedelta(days=days - 1)).isoformat()
    hub_pull(Settings(), repo, since)


@app.command()
def train() -> None:
    """Train and evaluate the final-delay model (needs the ``ml`` extra)."""
    from .model import train_and_evaluate
    from .pipeline import connect

    s = Settings()
    report = train_and_evaluate(connect(s.warehouse), s.data_dir / "model")
    for k, v in report.items():
        typer.echo(f"{k:28s} {v}")


if __name__ == "__main__":
    app()
