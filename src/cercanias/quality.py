"""Data quality checks over the warehouse. Each check is a SQL query that must
return zero offending rows (or, for ratios, stay within a threshold)."""

from __future__ import annotations

from dataclasses import dataclass

import duckdb


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


ZERO_ROW_CHECKS: dict[str, str] = {
    "trips_unique_per_day": """
        SELECT trip_id, start_date FROM silver_trips GROUP BY ALL HAVING count(*) > 1
    """,
    "last_seen_after_first_seen": """
        SELECT * FROM silver_trips WHERE last_seen < first_seen
    """,
    "positions_inside_spain_bbox": """
        SELECT * FROM raw_vehicle_positions
        WHERE latitude IS NOT NULL
          AND NOT (latitude BETWEEN 27 AND 44.5 AND longitude BETWEEN -19 AND 5)
    """,
}

# share of trips that should match the static schedule
MIN_SCHEDULE_MATCH = 0.8
# share of observations whose prediction is rejected as implausible
MAX_REJECTED_SHARE = 0.01


def run_checks(con: duckdb.DuckDBPyConnection) -> list[CheckResult]:
    results = []
    for name, sql in ZERO_ROW_CHECKS.items():
        n = con.execute(f"SELECT count(*) FROM ({sql})").fetchone()[0]
        results.append(CheckResult(name, n == 0, f"{n} offending rows"))
    n, rejected = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE delay_raw_s IS NOT NULL AND delay_s IS NULL) "
        "FROM silver_trip_observations"
    ).fetchone()
    share = rejected / n if n else 0.0
    results.append(
        CheckResult(
            "implausible_predictions_rare",
            share <= MAX_REJECTED_SHARE,
            f"{rejected} of {n} observations rejected ({share:.2%}, max {MAX_REJECTED_SHARE:.0%})",
        )
    )
    total, matched = con.execute(
        "SELECT count(*), count(*) FILTER (WHERE matched_schedule) FROM silver_trips"
    ).fetchone()
    share = matched / total if total else 1.0
    results.append(
        CheckResult(
            "trips_match_static_schedule",
            share >= MIN_SCHEDULE_MATCH,
            f"{share:.1%} of {total} trips matched (min {MIN_SCHEDULE_MATCH:.0%})",
        )
    )
    return results
