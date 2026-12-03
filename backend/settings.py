"""Explicit settings; no map files are copied or modified."""

import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT       = Path(__file__).resolve().parent.parent
DEFAULT_TILES_ROOT = Path("/srv/tiles/CesiumNonTexturedBlueSea")


@dataclass(frozen=True)
class Settings:
    tiles_root: Path      = DEFAULT_TILES_ROOT
    frontend_root: Path   = PROJECT_ROOT / "frontend"
    telemetry_mode: str   = "demo"
    telemetry_hz: int     = 5
    airsim_host: str      = "127.0.0.1"
    airsim_port: int      = 41451
    airsim_timeout: float = 3.0
    wind_file: Path       = PROJECT_ROOT / "data" / "wind" / "hong-kong-demo.nc"
    wind_cache_root: Path = PROJECT_ROOT / ".cache" / "wind"
    rosbridge_url: str    = ""

    @classmethod
    def from_env(cls):
        mode = os.getenv("TELEMETRY_MODE", "demo").lower()
        if mode not in {"demo", "airsim"}:
            raise ValueError("TELEMETRY_MODE must be 'demo' or 'airsim'.")
        wind_file = Path(os.getenv("WIND_FILE", "data/wind/hong-kong-demo.nc")).expanduser()
        if not wind_file.is_absolute():
            wind_file = PROJECT_ROOT / wind_file
        return cls(
            tiles_root     = Path(os.getenv("TILES_ROOT", str(DEFAULT_TILES_ROOT))).expanduser(),
            telemetry_mode = mode,
            airsim_host    = os.getenv("AIRSIM_HOST", "127.0.0.1"),
            airsim_port    = int(os.getenv("AIRSIM_PORT", "41451")),
            airsim_timeout = float(os.getenv("AIRSIM_TIMEOUT", "3.0")),
            wind_file      = wind_file,
            rosbridge_url  = os.getenv("ROSBRIDGE_URL", ""),
        )
