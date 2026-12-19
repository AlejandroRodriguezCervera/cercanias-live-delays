"""Static figures and headline numbers for the README (``cercanias report``)."""

from __future__ import annotations

import json
from pathlib import Path

import duckdb

from .config import ON_TIME_THRESHOLD_S

INK = "#191919"
INK_2 = "#666666"
GRID = "#e6e6e6"
BLUE = "#257de0"


def _style(ax, title: str, subtitle: str | None = None) -> None:
    ax.set_title(title, loc="left", fontsize=13, color=INK, pad=22 if subtitle else 8)
    if subtitle:
        ax.text(0, 1.02, subtitle, transform=ax.transAxes, fontsize=9.5, color=INK_2)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=INK_2, length=0)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def headline(con: duckdb.DuckDBPyConnection) -> dict:
    row = con.execute(
        f"""SELECT count(*), count(DISTINCT service_date), min(first_seen), max(last_seen),
                   avg((delay_last_s < {ON_TIME_THRESHOLD_S})::INT),
                   avg(delay_last_s), quantile_cont(delay_last_s, 0.9),
                   avg(cancelled::INT)
            FROM silver_trips WHERE completed OR cancelled"""
    ).fetchone()
    obs = con.execute("SELECT count(*) FROM silver_trip_observations").fetchone()[0]
    rv = con.execute(
        "SELECT count(*), corr(observed_delay_s, reported_delay_s), "
        "median(abs(observed_delay_s - reported_delay_s)) FROM gold_reported_vs_observed"
    ).fetchone()
    return {
        "trips": row[0],
        "service_days": row[1],
        "from": str(row[2]),
        "to": str(row[3]),
        "observations": obs,
        "punctuality": round(row[4], 4),
        "mean_final_delay_s": round(row[5], 1),
        "p90_final_delay_s": round(row[6], 1),
        "cancelled_share": round(row[7], 4),
        "reported_vs_observed_n": rv[0],
        "reported_vs_observed_corr": round(rv[1], 3) if rv[1] is not None else None,
        "reported_vs_observed_median_abs_err_s": rv[2],
    }


def make_figures(con: duckdb.DuckDBPyConnection, out_dir: Path) -> dict:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.family": "DejaVu Sans", "figure.dpi": 150})

    # 1) punctuality by network
    df = con.execute(
        f"""SELECT coalesce(n.nucleo, t.nucleo_code) AS nucleo, count(*) AS trips,
                   avg((delay_last_s < {ON_TIME_THRESHOLD_S})::INT) AS punctuality
            FROM silver_trips t LEFT JOIN dim_nucleo n USING (nucleo_code)
            WHERE completed AND NOT cancelled AND delay_last_s IS NOT NULL
            GROUP BY 1 HAVING count(*) >= 30 ORDER BY punctuality"""
    ).df()
    fig, ax = plt.subplots(figsize=(8, 0.42 * len(df) + 1.4))
    ax.barh(df.nucleo, df.punctuality, color=BLUE, height=0.6)
    for y, (p, n) in enumerate(zip(df.punctuality, df.trips, strict=True)):
        ax.text(p + 0.01, y, f"{p:.0%}  ·  {n:,} trips", va="center", fontsize=8.5, color=INK_2)
    ax.set_xlim(0, 1.18)
    ax.xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    _style(
        ax,
        "Punctuality by Cercanías network",
        f"Share of trips arriving < {ON_TIME_THRESHOLD_S // 60} min late",
    )
    fig.tight_layout()
    fig.savefig(out_dir / "punctuality_by_network.png")
    plt.close(fig)

    # 2) distribution of final delay
    d = con.execute(
        "SELECT least(delay_last_s / 60.0, 30) AS m FROM silver_trips "
        "WHERE completed AND NOT cancelled AND delay_last_s IS NOT NULL"
    ).df()
    fig, ax = plt.subplots(figsize=(8, 3.6))
    ax.hist(d.m, bins=range(-3, 32), color=BLUE, rwidth=0.85)
    ax.axvline(ON_TIME_THRESHOLD_S / 60, color=INK_2, linewidth=1, linestyle="--")
    ax.text(
        ON_TIME_THRESHOLD_S / 60 + 0.4,
        ax.get_ylim()[1] * 0.9,
        "on-time threshold",
        fontsize=8.5,
        color=INK_2,
    )
    ax.set_xlabel("Final delay (minutes, capped at 30)", color=INK_2)
    _style(ax, "How late do trains arrive?", "Last delay reported per trip")
    ax.grid(axis="x", visible=False)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    fig.tight_layout()
    fig.savefig(out_dir / "delay_distribution.png")
    plt.close(fig)

    # 3) delay through the day
    h = con.execute(
        """SELECT (sched_start_s // 3600) % 24 AS hour, avg(delay_last_s) / 60 AS m,
                  count(*) AS n
           FROM silver_trips WHERE completed AND NOT cancelled AND delay_last_s IS NOT NULL
             AND sched_start_s IS NOT NULL
           GROUP BY 1 HAVING count(*) >= 20 ORDER BY 1"""
    ).df()
    fig, ax = plt.subplots(figsize=(8, 3.4))
    ax.plot(h.hour, h.m, color=BLUE, linewidth=2, marker="o", markersize=4)
    ax.set_xticks(range(0, 24, 2))
    ax.set_xlabel("Scheduled departure hour (local time)", color=INK_2)
    ax.set_ylabel("Mean final delay (min)", color=INK_2)
    _style(ax, "Delay through the day")
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    fig.tight_layout()
    fig.savefig(out_dir / "delay_by_hour.png")
    plt.close(fig)

    # 4) operator prediction vs position-inferred arrival delay
    r = con.execute(
        "SELECT observed_delay_s / 60.0 AS obs, reported_delay_s / 60.0 AS rep "
        "FROM gold_reported_vs_observed WHERE reported_delay_s IS NOT NULL "
        "AND abs(observed_delay_s) < 3600"
    ).df()
    if len(r):
        fig, ax = plt.subplots(figsize=(5.2, 5))
        lim = max(5.0, float(r[["obs", "rep"]].quantile(0.99).max()))
        ax.plot([-2, lim], [-2, lim], color=GRID, linewidth=1.5, zorder=1)
        ax.scatter(r.rep, r.obs, s=10, color=BLUE, alpha=0.35, linewidths=0, zorder=2)
        ax.set_xlim(-2, lim)
        ax.set_ylim(-2, lim)
        ax.set_xlabel("Delay predicted by the feed (min)", color=INK_2)
        ax.set_ylabel("Delay observed from train positions (min)", color=INK_2)
        _style(ax, "Does the feed tell the truth?")
        ax.grid(axis="y", color=GRID, linewidth=0.8)
        fig.tight_layout()
        fig.savefig(out_dir / "reported_vs_observed.png")
        plt.close(fig)

    numbers = headline(con)
    (out_dir / "headline.json").write_text(json.dumps(numbers, indent=2, default=str))
    return numbers
