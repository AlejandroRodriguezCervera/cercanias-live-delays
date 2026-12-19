# Cercanías Live Delays

[![CI](https://github.com/AlejandroRodriguezCervera/cercanias-live-delays/actions/workflows/ci.yml/badge.svg)](https://github.com/AlejandroRodriguezCervera/cercanias-live-delays/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![DuckDB](https://img.shields.io/badge/warehouse-DuckDB-yellow)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**How late are Spain's commuter trains, where does the delay come from, and can
we predict it?** This project builds its own dataset to answer that: it turns
Renfe's real-time GTFS-Realtime feeds for every Cercanías / Rodalies network
into a continuously growing history of trip delays, then analyses and models it.

No clean dataset of Cercanías delays exists. Renfe only publishes a snapshot of
"right now" that is overwritten every 30 seconds, so the history has to be
recorded as it happens.

<!-- RESULTS:START -->
<!-- RESULTS:END -->

## Architecture

```mermaid
flowchart LR
    subgraph Renfe["Renfe open data"]
        RT["GTFS-RT feeds<br/>trip_updates · vehicle_positions · alerts<br/>(protobuf, refreshed ~30 s)"]
        ST["Static GTFS<br/>(rolling 30-day timetable)"]
    end
    subgraph Ingest["Ingestion"]
        C["Collector<br/>poll · dedupe · retry"]
        S["Daily schedule snapshot"]
    end
    subgraph Lake["Bronze (Parquet, partitioned by date)"]
        B[("bronze/&lt;feed&gt;/date=…")]
        SS[("static/&lt;YYYYMMDD&gt;/…")]
    end
    subgraph WH["DuckDB warehouse"]
        SV["Silver<br/>trip observations · trips · stop arrivals"]
        GD["Gold<br/>line KPIs · hourly profile · hotspots · segments"]
        Q["Data quality checks"]
    end
    RT --> C --> B
    ST --> S --> SS
    B --> SV
    SS --> SV --> GD --> DASH["Streamlit dashboard"]
    SV --> ML["LightGBM final-delay model"]
    SV --> Q
    B -. "GitHub Actions every 30 min" .-> HF[("Hugging Face dataset")]
```

| Layer | What it holds | Grain |
|---|---|---|
| **Bronze** | Raw feed snapshots, flattened from protobuf, typed with an explicit Arrow schema | one row per entity per snapshot |
| **Silver** | `silver_trip_observations`: delay of each trip at each snapshot · `silver_trips`: one row per trip and day · `silver_stop_arrivals`: arrivals inferred from train positions | trip × snapshot / trip × day / trip × stop |
| **Gold** | `gold_line_daily`, `gold_line_hourly`, `gold_stop_hotspots`, `gold_segment_delay`, `gold_reported_vs_observed` | analysis-ready marts |

## Data engineering decisions

Things the raw feed does not tell you, found by inspecting it:

- **There is no `delay` field.** Renfe publishes, for each running train, one
  `stop_time_update` with the *predicted arrival time* at the next stop.
  Delay is derived as predicted time minus the scheduled time for that trip
  and stop, which requires joining every observation to the static timetable
  (`src/cercanias/sql/10_silver.sql`).
- **The timetable is a rolling window.** Each `service_id` is a single calendar
  date and past dates disappear from the file. A daily snapshot of the static
  GTFS is archived, and the staging layer unions all snapshots keeping the
  newest version of each trip. Without this, historical real-time data could
  no longer be matched to its schedule.
- **Fixed-width padding.** The static text files pad values with spaces
  (`"10T0001C1  "`), which silently breaks joins. Every column is trimmed when
  the snapshot is converted to Parquet.
- **Truncated trips are not "on time".** A trip whose last observation is mid-route
  (because collection stopped) has no final delay. Only trips tracked to their
  terminus, or past their scheduled end, count as `completed` for punctuality.
- **An independent check on the operator.** Vehicle positions report when a
  train is `STOPPED_AT` a station. The first such snapshot gives an observed
  arrival time, so the feed's own predictions can be validated against what the
  trains actually did (`gold_reported_vs_observed`).
- **Why not Kafka?** The source is a 30-second snapshot, not an event stream.
  A polling collector writing micro-batches to partitioned Parquet gives the
  same guarantees here (idempotent, replayable, append-only) without running a
  broker. The collector's `poll_once()` is the single place where a Kafka
  producer would plug in if consumers ever needed sub-minute latency.
- **Readers never block writers.** DuckDB allows one writer, so `cercanias build`
  writes to a temporary file and atomically swaps it in while the dashboard
  keeps reading the previous version.

## Quick start

```bash
git clone https://github.com/AlejandroRodriguezCervera/cercanias-live-delays
cd cercanias-live-delays
uv venv && uv pip install -e ".[dev,ml,dashboard,hub]"

cercanias static                 # archive today's timetable
cercanias collect --duration 3600  # record one hour of real-time data
cercanias build                  # bronze -> silver -> gold + quality checks
streamlit run dashboard/app.py   # explore
```

Or everything at once with Docker (collector, periodic builds and dashboard on
<http://localhost:8501>):

```bash
docker compose up --build
```

### Commands

| Command | What it does |
|---|---|
| `cercanias static` | Download the static GTFS and archive it as a dated Parquet snapshot |
| `cercanias collect` | Poll the three real-time feeds every 30 s; skip unchanged snapshots; flush to Parquet |
| `cercanias compact` | Merge a finished day's part files into one file per feed |
| `cercanias build` | Rebuild the DuckDB warehouse and run data quality checks (non-zero exit on failure) |
| `cercanias report` | Regenerate the README figures and headline numbers |
| `cercanias train` | Train and evaluate the final-delay model with a temporal split |
| `cercanias push` / `pull` | Publish to / download from the Hugging Face dataset |

## Continuous collection

`.github/workflows/collect.yml` runs every 30 minutes on GitHub Actions: it
records 25 minutes of snapshots and pushes the Parquet files to a public
Hugging Face dataset. Once a day it also archives the timetable. Anyone can
reproduce the analysis without collecting anything:

```bash
export CERCANIAS_HF_DATASET=<user>/cercanias-gtfs-rt
cercanias pull --since 2026-12-01 && cercanias build && cercanias report
```

To enable it on a fork: add a repository secret `HF_TOKEN` (write token) and a
repository variable `HF_DATASET`.

## Delay prediction

*"This C3 is 4 minutes late, 40% through its route. How late will it reach the
terminus?"* `src/cercanias/model.py` trains a LightGBM regressor on current
delay, recent trend, trip progress, line, network, hour and weekday, and
compares it with the persistence baseline (delay stays as it is). Train and
test sets are split **by service date** so no future information leaks into
training. It needs at least two days of collected data.

## Data quality

`cercanias build` fails if any check fails:

- one row per trip and service day
- implausible predictions (more than 15 min early or 6 h late) are quarantined
  in `delay_raw_s` and must stay under 1% of observations
- `last_seen >= first_seen`
- vehicle positions inside Spain's bounding box
- at least 80% of real-time trips match the static timetable

Unit and integration tests (`pytest`) build synthetic protobuf feeds and a tiny
padded GTFS, run the full pipeline in memory and assert exact delays,
punctuality and segment metrics.

## Project layout

```
src/cercanias/
  feeds.py        protobuf -> flat records (pure functions)
  collector.py    polling loop, dedupe by feed timestamp, retries
  storage.py      Arrow schemas, partitioned Parquet writer, compaction
  static_gtfs.py  timetable download and snapshot archive
  sql/            DuckDB models: sources, staging, silver, gold
  pipeline.py     runs the SQL models in order
  quality.py      data quality checks
  model.py        final-delay prediction
  report.py       README figures
  hub.py          Hugging Face dataset sync
dashboard/app.py  Streamlit dashboard
tests/            synthetic-feed tests for parsing, storage and the pipeline
```

## Data source and licence

Real-time and static data: [Renfe Data](https://data.renfe.com/) (GTFS-RT
endpoints `gtfsrt.renfe.com`, static GTFS for Cercanías), published as open
data under Renfe's reuse conditions; see the
[Mobility Database entry](https://mobilitydatabase.org/feeds/gtfs_rt/mdb-2833).
This project is independent and not affiliated with Renfe.

Code: MIT.
