"""Predict a train's delay at the end of its trip from a mid-trip observation.

Question: "This C3 is 4 minutes late at 08:10 and 40% through its route. How
late will it arrive at the terminus?"

* Target: ``delay_last_s`` (last delay the feed reported for the trip).
* Baseline: persistence, i.e. the current delay stays as it is.
* Model: LightGBM on current delay, recent delay trend, trip progress, line,
  network, hour and weekday.
* Validation: split by service date (train on earlier days, test on later
  days) so no information from the future leaks into training.
"""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

FEATURES_SQL = """
WITH obs AS (
    SELECT
        o.trip_id,
        o.start_date,
        o.obs_ts,
        o.delay_s,
        o.delay_s - lag(o.delay_s) OVER w                       AS delay_trend_s,
        t.service_date,
        t.line,
        t.nucleo_code,
        t.sched_start_s,
        t.sched_end_s,
        t.delay_last_s,
        t.last_seen,
        -- seconds since local midnight of the service day
        epoch(timezone('Europe/Madrid', o.obs_ts))
          - epoch(strptime(o.start_date, '%Y%m%d'))             AS obs_s
    FROM silver_trip_observations o
    JOIN silver_trips t USING (trip_id, start_date)
    WHERE t.completed AND NOT t.cancelled AND t.matched_schedule AND o.delay_s IS NOT NULL
    WINDOW w AS (PARTITION BY o.trip_id, o.start_date ORDER BY o.obs_ts)
)
SELECT
    trip_id,
    service_date,
    line,
    nucleo_code,
    delay_s,
    coalesce(delay_trend_s, 0)                                  AS delay_trend_s,
    greatest(0.0, least(1.0, (obs_s - sched_start_s)
        / nullif(sched_end_s - sched_start_s, 0)))              AS progress,
    (sched_end_s - obs_s) / 60.0                                AS minutes_to_sched_end,
    (sched_start_s // 3600) % 24                                AS hour,
    isodow(service_date)                                        AS weekday,
    delay_last_s                                                AS target
FROM obs
-- keep observations taken before the end of the trip, with real horizon left
WHERE obs_ts < last_seen - INTERVAL 5 MINUTE
"""

NUMERIC = ["delay_s", "delay_trend_s", "progress", "minutes_to_sched_end", "hour", "weekday"]
CATEGORICAL = ["line", "nucleo_code"]


def training_frame(con: duckdb.DuckDBPyConnection):
    return con.execute(FEATURES_SQL).df()


def temporal_split(df, test_frac: float = 0.25):
    dates = sorted(df["service_date"].unique())
    if len(dates) < 2:
        raise ValueError("need at least two service days of data for a temporal split")
    cut = dates[max(1, int(len(dates) * (1 - test_frac)))]
    return df[df["service_date"] < cut], df[df["service_date"] >= cut]


def train_and_evaluate(con: duckdb.DuckDBPyConnection, out_dir: Path) -> dict:
    import lightgbm as lgb
    import numpy as np
    from sklearn.metrics import mean_absolute_error

    df = training_frame(con)
    for c in CATEGORICAL:
        df[c] = df[c].astype("category")
    train, test = temporal_split(df)
    X_cols = NUMERIC + CATEGORICAL

    model = lgb.LGBMRegressor(
        n_estimators=600,
        learning_rate=0.03,
        num_leaves=31,
        min_child_samples=50,
        objective="l1",
        verbose=-1,
    )
    model.fit(train[X_cols], train["target"])

    pred = model.predict(test[X_cols])
    base = test["delay_s"].to_numpy()
    y = test["target"].to_numpy()

    report = {
        "train_rows": len(train),
        "test_rows": len(test),
        "test_days": int(test["service_date"].nunique()),
        "mae_persistence_s": round(float(mean_absolute_error(y, base)), 1),
        "mae_lightgbm_s": round(float(mean_absolute_error(y, pred)), 1),
    }
    report["improvement_pct"] = round(
        100 * (1 - report["mae_lightgbm_s"] / report["mae_persistence_s"]), 1
    )
    # error by remaining horizon, where the model should matter most
    buckets = np.digitize(test["minutes_to_sched_end"], [15, 30, 60])
    for b, label in enumerate(["<15min", "15-30min", "30-60min", ">60min"]):
        m = buckets == b
        if m.sum():
            report[f"mae_{label}"] = (
                f"persistence {mean_absolute_error(y[m], base[m]):.0f}s"
                f" | lgbm {mean_absolute_error(y[m], pred[m]):.0f}s (n={int(m.sum())})"
            )

    out_dir.mkdir(parents=True, exist_ok=True)
    model.booster_.save_model(str(out_dir / "lgbm_final_delay.txt"))
    (out_dir / "metrics.json").write_text(json.dumps(report, indent=2))
    return report
