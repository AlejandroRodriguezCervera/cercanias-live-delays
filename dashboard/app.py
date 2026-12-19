"""Streamlit dashboard over the DuckDB warehouse: `streamlit run dashboard/app.py`."""

from __future__ import annotations

import duckdb
import plotly.express as px
import streamlit as st

from cercanias.config import ON_TIME_THRESHOLD_S, Settings

st.set_page_config(page_title="Cercanías live delays", layout="wide")
settings = Settings()


@st.cache_data(ttl=120)
def query(sql: str, params: tuple = ()):
    with duckdb.connect(str(settings.warehouse), read_only=True) as con:
        return con.execute(sql, list(params)).df()


if not settings.warehouse.exists():
    st.warning("No warehouse yet. Run `cercanias static`, `cercanias collect`, `cercanias build`.")
    st.stop()

nucleos = query(
    "SELECT DISTINCT coalesce(n.nucleo, t.nucleo_code) AS nucleo FROM silver_trips t "
    "LEFT JOIN dim_nucleo n USING (nucleo_code) ORDER BY 1"
)["nucleo"].tolist()
dates = query("SELECT min(service_date) AS lo, max(service_date) AS hi FROM silver_trips")

st.title("Renfe Cercanías — real-time delays")
st.caption(
    f"On time = less than {ON_TIME_THRESHOLD_S // 60} min late (Renfe's own criterion). "
    f"Data from {dates.lo[0]} to {dates.hi[0]}."
)

with st.sidebar:
    nucleo = st.selectbox("Network", ["All"] + nucleos)

flt = "" if nucleo == "All" else "AND coalesce(n.nucleo, t.nucleo_code) = ?"
params = () if nucleo == "All" else (nucleo,)
BASE = f"""
    FROM silver_trips t LEFT JOIN dim_nucleo n USING (nucleo_code)
    WHERE t.completed AND NOT t.cancelled AND t.delay_last_s IS NOT NULL {flt}
"""

kpi = query(
    f"""SELECT count(*) AS trips,
               avg((delay_last_s < {ON_TIME_THRESHOLD_S})::INT) AS punctuality,
               avg(delay_last_s) / 60 AS mean_delay_min,
               quantile_cont(delay_last_s, 0.9) / 60 AS p90_delay_min {BASE}""",
    params,
)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Trips observed", f"{kpi.trips[0]:,}")
c2.metric("Punctuality", f"{kpi.punctuality[0]:.1%}")
c3.metric("Mean final delay", f"{kpi.mean_delay_min[0]:.1f} min")
c4.metric("P90 final delay", f"{kpi.p90_delay_min[0]:.1f} min")

left, right = st.columns(2)
with left:
    st.subheader("Punctuality by line")
    lines = query(
        f"""SELECT coalesce(n.nucleo, t.nucleo_code) || ' · ' || t.line AS line,
                   count(*) AS trips,
                   avg((delay_last_s < {ON_TIME_THRESHOLD_S})::INT) AS punctuality,
                   avg(delay_last_s) / 60 AS mean_delay_min
            {BASE} GROUP BY 1 HAVING count(*) >= 20 ORDER BY punctuality LIMIT 20""",
        params,
    )
    fig = px.bar(lines, x="punctuality", y="line", orientation="h", hover_data=["trips"])
    fig.update_layout(xaxis_tickformat=".0%", yaxis_title=None, height=520)
    st.plotly_chart(fig, width="stretch")

with right:
    st.subheader("Mean delay by hour and weekday")
    heat = query(
        f"""SELECT isodow(service_date) AS weekday,
                   (coalesce(sched_start_s, 0) // 3600) % 24 AS hour,
                   avg(delay_last_s) / 60 AS mean_delay_min
            {BASE} GROUP BY ALL""",
        params,
    )
    if not heat.empty:
        pivot = heat.pivot(index="weekday", columns="hour", values="mean_delay_min")
        pivot.index = [
            ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][i - 1] for i in pivot.index
        ]
        fig = px.imshow(
            pivot, aspect="auto", color_continuous_scale="Reds", labels={"color": "min"}
        )
        fig.update_layout(height=520)
        st.plotly_chart(fig, width="stretch")

st.subheader("Where trains arrive late (observed from vehicle positions)")
spots = query(
    "SELECT stop_name, stop_lat, stop_lon, arrivals, delay_mean_s / 60 AS mean_delay_min, "
    "share_late FROM gold_stop_hotspots WHERE arrivals >= 10 AND stop_lat IS NOT NULL"
)
if not spots.empty:
    fig = px.scatter_map(
        spots,
        lat="stop_lat",
        lon="stop_lon",
        color="mean_delay_min",
        size="arrivals",
        hover_name="stop_name",
        hover_data={"share_late": ":.0%"},
        color_continuous_scale="RdYlGn_r",
        zoom=5,
        height=560,
    )
    st.plotly_chart(fig, width="stretch")

st.subheader("Segments that add the most delay")
st.dataframe(
    query(
        "SELECT from_stop, to_stop, traversals, round(delay_added_mean_s / 60, 2) AS added_min "
        "FROM gold_segment_delay WHERE traversals >= 10 ORDER BY delay_added_mean_s DESC LIMIT 15"
    ),
    hide_index=True,
    width="stretch",
)
