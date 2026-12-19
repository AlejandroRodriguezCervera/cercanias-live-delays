"""Runtime configuration: feed endpoints and local paths.

Everything can be overridden with environment variables so the same code runs
locally, in Docker and in GitHub Actions.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

RENFE_RT_BASE = "https://gtfsrt.renfe.com"
RENFE_STATIC_GTFS = "https://ssl.renfe.com/ftransit/Fichero_CER_FOMENTO/fomento_transit.zip"

# Renfe encodes the Cercanías network ("núcleo") in the first two digits of route_id.
NUCLEOS: dict[str, str] = {
    "10": "Madrid",
    "20": "Asturias",
    "30": "Sevilla",
    "31": "Cádiz",
    "32": "Málaga",
    "40": "Valencia",
    "41": "Murcia/Alicante",
    "45": "Cartagena (narrow gauge)",
    "46": "Ferrol (narrow gauge)",
    "47": "León (narrow gauge)",
    "51": "Rodalies de Catalunya",
    "60": "Bilbao",
    "61": "San Sebastián",
    "62": "Santander",
    "70": "Zaragoza",
}

# Renfe's own punctuality criterion for Cercanías: a train is on time if it is
# less than 3 minutes late.
ON_TIME_THRESHOLD_S = 180

# Predictions outside this window are treated as feed errors, not delays.
MIN_PLAUSIBLE_DELAY_S = -15 * 60
MAX_PLAUSIBLE_DELAY_S = 6 * 3600


def _env_path(name: str, default: str) -> Path:
    return Path(os.environ.get(name, default)).expanduser()


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: _env_path("CERCANIAS_DATA_DIR", "data"))
    rt_base_url: str = field(
        default_factory=lambda: os.environ.get("CERCANIAS_RT_BASE", RENFE_RT_BASE)
    )
    static_gtfs_url: str = field(
        default_factory=lambda: os.environ.get("CERCANIAS_STATIC_URL", RENFE_STATIC_GTFS)
    )
    poll_interval_s: float = field(
        default_factory=lambda: float(os.environ.get("CERCANIAS_POLL_INTERVAL", "30"))
    )
    timeout_s: float = 20.0

    @property
    def bronze_dir(self) -> Path:
        return self.data_dir / "bronze"

    @property
    def static_dir(self) -> Path:
        return self.data_dir / "static"

    @property
    def warehouse(self) -> Path:
        return self.data_dir / "cercanias.duckdb"

    def feed_url(self, feed: str) -> str:
        return f"{self.rt_base_url}/{feed}.pb"
