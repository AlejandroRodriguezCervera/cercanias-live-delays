from cercanias.pipeline import build, connect
from cercanias.quality import run_checks


def _q(con, sql):
    return con.execute(sql).fetchall()


def test_build_and_metrics(settings):
    con = connect(":memory:")
    counts = build(settings, con)
    assert counts["silver_trips"] == 5

    t1 = _q(
        con,
        "SELECT line, nucleo_code, delay_first_s, delay_last_s, delay_max_s, n_obs "
        "FROM silver_trips WHERE trip_id = 'T1'",
    )[0]
    assert t1 == ("C3", "10", 120, 300, 300, 3)
    assert _q(con, "SELECT cancelled FROM silver_trips WHERE trip_id = 'T3'")[0][0] is True

    # position-inferred arrivals: B at 08:24 vs 08:20 sched, C at 08:45 vs 08:40
    arr = _q(
        con, "SELECT stop_id, observed_delay_s FROM silver_stop_arrivals ORDER BY stop_sequence"
    )
    assert arr == [("B", 240.0), ("C", 300.0)]

    # punctuality for C3: T1 (300 s) and the Renfe-style trip (180 s) late, T2 (60 s) on time
    p = _q(con, "SELECT punctuality, trips_cancelled FROM gold_line_daily WHERE line = 'C3'")[0]
    assert p[1] == 0 and abs(p[0] - 1 / 3) < 1e-9

    seg = _q(con, "SELECT from_stop, to_stop, delay_added_mean_s FROM gold_segment_delay")
    assert seg == [("Pinto", "Atocha", 60.0)]

    rv = _q(
        con,
        "SELECT stop_id, observed_delay_s, reported_delay_s "
        "FROM gold_reported_vs_observed ORDER BY stop_id",
    )
    assert rv == [("B", 240.0, 120), ("C", 300.0, 300)]

    renfe = _q(
        con,
        "SELECT obs_ts, next_stop_id, delay_s FROM silver_trip_observations "
        "WHERE trip_id = '1054L23001C3' ORDER BY obs_ts",
    )
    assert [(r[1], r[2]) for r in renfe] == [("B", 420), ("C", 180)]
    r = _q(
        con,
        "SELECT start_date, delay_last_s, line FROM silver_trips WHERE trip_id = '1054L23001C3'",
    )
    assert r == [("20261214", 180, "C3")]

    done = dict(_q(con, "SELECT trip_id, completed FROM silver_trips"))
    assert done["T1"] and done["T2"] and done["1054L23001C3"]
    # departed before the collector started: a biased sample, excluded
    assert not done["T4"]

    assert all(r.passed for r in run_checks(con)), run_checks(con)

    # feed glitches (e.g. predicted arrival in the past) are quarantined and
    # the quality gate trips when they become frequent
    con.execute(
        "UPDATE silver_trip_observations SET delay_raw_s = -5000, delay_s = NULL "
        "WHERE trip_id = 'T2'"
    )
    check = {r.name: r for r in run_checks(con)}["implausible_predictions_rare"]
    assert not check.passed


def test_implausible_prediction_is_quarantined(settings):
    import datetime as dt

    from cercanias.feeds import parse_trip_updates
    from cercanias.storage import BronzeWriter

    from .conftest import T0, make_renfe_style_update

    # predicted arrival 2 h *before* the scheduled time: a feed glitch
    ts = T0 + dt.timedelta(minutes=31)
    msg = make_renfe_style_update(ts, "1054L23001C3", "B", T0 - dt.timedelta(hours=1))
    w = BronzeWriter(settings.bronze_dir)
    w.add("trip_updates", parse_trip_updates(msg, ts))
    w.flush()
    con = connect(":memory:")
    build(settings, con)
    raw, clean = con.execute(
        "SELECT delay_raw_s, delay_s FROM silver_trip_observations "
        "WHERE trip_id = '1054L23001C3' AND obs_ts = ?",
        [ts],
    ).fetchone()
    assert raw < -3600 and clean is None
