"""Streamlit dashboard: `streamlit run dashboard/app.py`.

* **Live now** reads Renfe's feeds directly and refreshes itself every minute.
* **History** queries the DuckDB warehouse built from the collected data.
"""

from __future__ import annotations

import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import duckdb
import plotly.express as px
import streamlit as st

from cercanias.config import NUCLEOS, ON_TIME_THRESHOLD_S, Settings
from cercanias.live import live_snapshot

st.set_page_config(page_title="Cercanías live delays", layout="wide")
settings = Settings()
MADRID = ZoneInfo("Europe/Madrid")
REFRESH_S = 60

# Status colors, always paired with a text label in legends and tables.
STATUS = {
    "On time (< 3 min)": "#0aac23",
    "3-10 min late": "#fbb315",
    "> 10 min late": "#dc3c3d",
    "Cancelled": "#666666",
    "No prediction": "#b3b3b3",
}


def status_of(row) -> str:
    if row.cancelled:
        return "Cancelled"
    if row.delay_min != row.delay_min:  # NaN
        return "No prediction"
    if row.delay_min < ON_TIME_THRESHOLD_S / 60:
        return "On time (< 3 min)"
    return "3-10 min late" if row.delay_min <= 10 else "> 10 min late"


DEFAULT_DATASET = "Alexro454/cercanias-gtfs-rt"


@st.cache_resource(show_spinner="Downloading the timetable and recent history...")
def refresh_data(hour: int) -> None:
    """Self-setup for hosted deployments: timetable, recent history, warehouse.

    Runs at most once per hour per process (``hour`` is the cache key).
    """
    from cercanias.hub import pull
    from cercanias.pipeline import rebuild
    from cercanias.static_gtfs import download_static

    today = datetime.now(MADRID).strftime("%Y%m%d")
    if not (settings.static_dir / today).exists():
        download_static(settings)
    try:
        since = datetime.fromtimestamp(time.time() - 13 * 86400).date().isoformat()
        pull(settings, os.environ.get("CERCANIAS_HF_DATASET", DEFAULT_DATASET), since)
    except Exception as exc:  # history is optional; the live tab still works
        st.toast(f"Could not download history: {exc}")
    rebuild(settings)


# A fresh deployment has no data yet: set it up automatically and keep
# refreshing it hourly. Locally, run the CLI instead (or set CERCANIAS_AUTOSETUP=1).
if os.environ.get("CERCANIAS_AUTOSETUP") == "1" or not settings.warehouse.exists():
    os.environ["CERCANIAS_AUTOSETUP"] = "1"
    refresh_data(int(time.time() // 3600))

with st.sidebar:
    st.header("Filters")
    nucleo = st.selectbox("Network", ["All", *sorted(set(NUCLEOS.values()))])
    st.divider()
    st.markdown(
        "Real-time data from Renfe's open GTFS-Realtime feeds. "
        "[Code on GitHub](https://github.com/AlejandroRodriguezCervera/cercanias-live-delays)"
        " · [Dataset](https://huggingface.co/datasets/Alexro454/cercanias-gtfs-rt)"
    )
    st.caption("Independent project, not affiliated with Renfe.")

st.title("Renfe Cercanías: delays in real time")
live_tab, history_tab = st.tabs(["Live now", "History"])


@st.fragment(run_every=REFRESH_S)
def live_view() -> None:
    try:
        feed_ts, df = live_snapshot(settings)
    except Exception as exc:  # network hiccup: keep the page alive
        st.error(f"Could not read the live feed: {exc}")
        return
    # a few vehicles report (0, 0) or other bogus positions: keep Spain only
    df = df[df.latitude.between(27, 44.5) & df.longitude.between(-19, 5)]
    if nucleo != "All":
        df = df[df.nucleo == nucleo]
    df = df.assign(status=df.apply(status_of, axis=1) if len(df) else [])
    running = df[~df.cancelled]
    known = running.delay_min.dropna()

    st.caption(
        f"Feed time {feed_ts.astimezone(MADRID):%H:%M:%S} (Madrid). "
        f"Refreshes every {REFRESH_S} s. On time = less than "
        f"{ON_TIME_THRESHOLD_S // 60} min late, Renfe's own criterion."
    )
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Trains running", f"{len(running):,}")
    c2.metric(
        "On time right now",
        f"{(known < ON_TIME_THRESHOLD_S / 60).mean():.0%}" if len(known) else "n/a",
    )
    c3.metric("Mean delay", f"{known.mean():.1f} min" if len(known) else "n/a")
    c4.metric("Worst delay", f"{known.max():.0f} min" if len(known) else "n/a")

    fig = px.scatter_map(
        df,
        lat="latitude",
        lon="longitude",
        color="status",
        color_discrete_map=STATUS,
        category_orders={"status": list(STATUS)},
        hover_name="vehicle_label",
        hover_data={
            "line": True,
            "nucleo": True,
            "stop_name": True,
            "delay_min": ":.0f",
            "latitude": False,
            "longitude": False,
        },
        center=(
            {"lat": 40.0, "lon": -3.7}
            if nucleo == "All" or df.empty
            else {"lat": float(df.latitude.median()), "lon": float(df.longitude.median())}
        ),
        zoom=4.8 if nucleo == "All" else 8.5,
        height=560,
        map_style="carto-positron",
    )
    fig.update_traces(marker={"size": 10})
    fig.update_layout(
        margin={"l": 0, "r": 0, "t": 0, "b": 0},
        legend={"title": None, "orientation": "h", "y": 1.02},
    )
    st.plotly_chart(fig, width="stretch")

    left, right = st.columns(2)
    with left:
        st.subheader("Most delayed trains now")
        st.dataframe(
            running.dropna(subset=["delay_min"])
            .sort_values("delay_min", ascending=False)
            .head(15)[["nucleo", "line", "vehicle_label", "stop_name", "delay_min", "status"]]
            .rename(
                columns={
                    "vehicle_label": "train",
                    "stop_name": "next / current stop",
                    "delay_min": "delay (min)",
                }
            )
            .round(1),
            hide_index=True,
            width="stretch",
        )
    with right:
        st.subheader("By network")
        by = (
            running.assign(on_time=running.delay_min < ON_TIME_THRESHOLD_S / 60)
            .groupby("nucleo")
            .agg(
                trains=("trip_id", "count"),
                on_time_share=("on_time", "mean"),
                mean_delay_min=("delay_min", "mean"),
            )
            .sort_values("trains", ascending=False)
            .reset_index()
        )
        by["on_time_share"] = (by.on_time_share * 100).round(0).astype(int).astype(str) + " %"
        st.dataframe(by.round(1), hide_index=True, width="stretch")
    st.caption(f"Last refresh {datetime.now(MADRID):%H:%M:%S}.")


with live_tab:
    live_view()


@st.cache_data(ttl=120)
def query(sql: str, params: tuple = ()):
    with duckdb.connect(str(settings.warehouse), read_only=True) as con:
        return con.execute(sql, list(params)).df()


with history_tab:
    flt = "" if nucleo == "All" else "AND coalesce(n.nucleo, t.nucleo_code) = ?"
    params = () if nucleo == "All" else (nucleo,)
    BASE = f"""
        FROM silver_trips t LEFT JOIN dim_nucleo n USING (nucleo_code)
        WHERE t.completed AND NOT t.cancelled AND t.delay_last_s IS NOT NULL {flt}
    """
    kpi = query(
        f"""SELECT count(*) AS trips, min(first_seen) AS lo, max(last_seen) AS hi,
                   avg((delay_last_s < {ON_TIME_THRESHOLD_S})::INT) AS punctuality,
                   avg(delay_last_s) / 60 AS mean_delay_min,
                   quantile_cont(delay_last_s, 0.9) / 60 AS p90_delay_min {BASE}""",
        params,
    )
    if not kpi.trips[0]:
        st.info(
            "No completed trips collected yet. Run `cercanias collect --build` and come "
            "back in a while: this tab fills in as trains reach their terminus."
        )
    else:
        lo = kpi.lo[0].tz_convert(MADRID)
        hi = kpi.hi[0].tz_convert(MADRID)
        st.caption(
            f"Collected trips from {lo:%d %b %H:%M} to {hi:%d %b %H:%M} (Madrid). "
            "Final delay = last prediction before the terminus."
        )
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Completed trips", f"{kpi.trips[0]:,}")
        c2.metric("Punctuality", f"{kpi.punctuality[0]:.1%}")
        c3.metric("Mean final delay", f"{kpi.mean_delay_min[0]:.1f} min")
        c4.metric("P90 final delay", f"{kpi.p90_delay_min[0]:.1f} min")

        left, right = st.columns(2)
        with left:
            st.subheader("Punctuality by line")
            lines = query(
                f"""SELECT coalesce(n.nucleo, t.nucleo_code) || ' · ' || t.line AS line,
                           count(*) AS trips,
                           avg((delay_last_s < {ON_TIME_THRESHOLD_S})::INT) AS punctuality
                    {BASE} GROUP BY 1 HAVING count(*) >= 10 ORDER BY punctuality LIMIT 20""",
                params,
            )
            fig = px.bar(
                lines,
                x="punctuality",
                y="line",
                orientation="h",
                hover_data=["trips"],
                color_discrete_sequence=["#257de0"],
            )
            fig.update_layout(xaxis_tickformat=".0%", yaxis_title=None, height=520)
            st.plotly_chart(fig, width="stretch")
        with right:
            st.subheader("Mean final delay by hour")
            hours = query(
                f"""SELECT (coalesce(sched_start_s, 0) // 3600) % 24 AS hour,
                           avg(delay_last_s) / 60 AS mean_delay_min, count(*) AS trips
                    {BASE} GROUP BY 1 HAVING count(*) >= 10 ORDER BY 1""",
                params,
            )
            fig = px.line(
                hours,
                x="hour",
                y="mean_delay_min",
                markers=True,
                hover_data=["trips"],
                color_discrete_sequence=["#257de0"],
            )
            fig.update_layout(yaxis_title="minutes", height=520)
            st.plotly_chart(fig, width="stretch")

        st.subheader("Segments that add the most delay")
        st.dataframe(
            query(
                "SELECT from_stop, to_stop, traversals, "
                "round(delay_added_mean_s / 60, 2) AS added_min FROM gold_segment_delay "
                "WHERE traversals >= 5 ORDER BY delay_added_mean_s DESC LIMIT 15"
            ),
            hide_index=True,
            width="stretch",
        )
