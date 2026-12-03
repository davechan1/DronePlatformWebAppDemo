#!/usr/bin/env python3
"""Prepare the demo's regional terrain from public Mapzen Terrarium DEM tiles.

This is an offline preparation step. The web app reads the resulting wind
NetCDF, so it does not fetch terrain tiles while running. Source elevations are
EGM96 orthometric heights; bathymetry is clamped to sea level before the explicit
EGM96 geoid correction converts heights to the WGS84 ellipsoid used by Cesium.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import time
from urllib.request import Request, urlopen

import numpy as np
from PIL import Image
from pyproj import CRS, Transformer
from scipy.ndimage import map_coordinates


PROJECT_ROOT   = Path(__file__).resolve().parents[1]
DEFAULT_BOUNDS = (113.72, 22.05, 114.56, 22.67)
DEFAULT_GEOID  = Path("/usr/share/proj/egm96_15.gtx")
TILE_URL       = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
ATTRIBUTION    = (
    "Terrain Tiles by Mapzen, hosted by AWS Open Data. SRTM and GMTED2010 terrain "
    "data courtesy of the U.S. Geological Survey; global ETOPO1 terrain data "
    "courtesy of NOAA/NESDIS/NCEI. Resampled to the demo grid; underwater heights "
    "clamped to zero EGM96 orthometric height before geoid conversion."
)


def decode_terrarium(pixels: np.ndarray) -> np.ndarray:
    """Decode RGB channels without uint8 overflow; reject missing DEM cells."""
    values = np.asarray(pixels)
    if values.ndim != 3 or values.shape[-1] != 3:
        raise ValueError("Terrarium data must have three RGB channels.")
    if np.any(values[..., 0] == 0):
        raise ValueError("Terrarium tile contains missing elevation cells.")
    rgb = values.astype(np.float64)
    return rgb[..., 0] * 256.0 + rgb[..., 1] + rgb[..., 2] / 256.0 - 32768.0


def mercator_pixels(longitude: np.ndarray, latitude: np.ndarray, zoom: int) -> tuple[np.ndarray, np.ndarray]:
    """Return global slippy-map pixel coordinates measured from pixel edges."""
    scale = 256.0 * 2**zoom
    lon   = np.asarray(longitude, dtype=np.float64)
    lat   = np.asarray(latitude, dtype=np.float64)
    if np.any(~np.isfinite(lon)) or np.any(~np.isfinite(lat)) or np.any(np.abs(lat) >= 85.05112878):
        raise ValueError("Coordinates must be finite and inside Web Mercator coverage.")
    x = (lon + 180.0) / 360.0 * scale
    y = (1.0 - np.arcsinh(np.tan(np.deg2rad(lat))) / np.pi) * 0.5 * scale
    return x, y


def projected_grid(bounds: tuple[float, float, float, float], spacing: float) -> tuple[np.ndarray, np.ndarray, CRS]:
    """Enclose the geographic bounds with aligned HK80 grid-point centres."""
    if len(bounds) != 4 or not np.all(np.isfinite(bounds)):
        raise ValueError("Bounds must contain west, south, east, north.")
    west, south, east, north = bounds
    if not (112 <= west < east <= 116 and 20 <= south < north <= 24):
        raise ValueError("This demo terrain preparation is restricted to the Hong Kong region.")
    if not np.isfinite(spacing) or not 100 <= spacing <= 2000:
        raise ValueError("Grid spacing must be between 100 and 2000 metres.")
    crs       = CRS.from_epsg(2326)
    transform = Transformer.from_crs(4326, crs, always_xy=True, allow_ballpark=False, only_best=True)
    left, bottom, right, top = transform.transform_bounds(west, south, east, north, densify_pts=41)
    x = np.arange(np.floor(left / spacing), np.ceil(right / spacing) + 1) * spacing
    y = np.arange(np.floor(bottom / spacing), np.ceil(top / spacing) + 1) * spacing
    if len(x) * len(y) > 2_000_000:
        raise ValueError("Requested terrain grid is too large for this demo preparer.")
    return x, y, crs


def orthometric_to_ellipsoid(longitude: np.ndarray, latitude: np.ndarray,
                            height: np.ndarray, geoid_grid: Path) -> np.ndarray:
    """Apply h = H + N with an explicit required geoid grid, never a fallback."""
    geoid_grid = geoid_grid.resolve(strict=True)
    if any(character.isspace() for character in str(geoid_grid)) or "," in str(geoid_grid):
        raise ValueError("PROJ geoid grid paths must not contain whitespace or commas.")
    pipeline = (
        "+proj=pipeline +step +proj=unitconvert +xy_in=deg +xy_out=rad "
        f"+step +proj=vgridshift +grids={geoid_grid} +multiplier=1 "
        "+step +proj=unitconvert +xy_in=rad +xy_out=deg"
    )
    transform = Transformer.from_pipeline(pipeline)
    _, _, z   = transform.transform(longitude, latitude, height, errcheck=True)
    result    = np.asarray(z, dtype=np.float64)
    if not np.all(np.isfinite(result)):
        raise ValueError("Geoid transformation produced non-finite terrain heights.")
    return result


def load_tile(zoom: int, x: int, y: int, cache: Path) -> tuple[int, int, np.ndarray, dict]:
    path = cache / str(zoom) / str(x) / f"{y}.png"
    url  = TILE_URL.format(z=zoom, x=x, y=y)
    if not path.exists():
        request = Request(url, headers={"User-Agent": "HongKongWindDemo/1.0 terrain preparation"})
        for attempt in range(3):
            try:
                with urlopen(request, timeout=30) as response:
                    content = response.read(2_000_001)
                if len(content) > 2_000_000:
                    raise ValueError(f"Unexpectedly large terrain tile: {url}")
                with Image.open(io.BytesIO(content)) as image:
                    if image.size != (256, 256):
                        raise ValueError(f"Unexpected terrain tile dimensions: {url}")
                    decode_terrarium(np.asarray(image.convert("RGB")))
                path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
                    output.write(content)
                    temporary = Path(output.name)
                temporary.replace(path)
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(attempt + 1)
    content = path.read_bytes()
    with Image.open(io.BytesIO(content)) as image:
        if image.size != (256, 256):
            raise ValueError(f"Cached terrain tile has invalid dimensions: {path}")
        elevations = decode_terrarium(np.asarray(image.convert("RGB")))
    record = {"url": url, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
    return x, y, elevations, record


def sample_mosaic(mosaic: np.ndarray, pixel_x: np.ndarray, pixel_y: np.ndarray,
                  tile_left: int, tile_top: int) -> np.ndarray:
    """Bilinear DEM sampling honours raster pixel centres and adjacent tiles."""
    column = np.asarray(pixel_x) - tile_left * 256 - 0.5
    row    = np.asarray(pixel_y) - tile_top * 256 - 0.5
    if np.any(column < 0) or np.any(row < 0) or np.any(column > mosaic.shape[1] - 1) or np.any(row > mosaic.shape[0] - 1):
        raise ValueError("Terrain samples extend beyond the downloaded mosaic.")
    return map_coordinates(mosaic, [row, column], order=1, mode="nearest")


def prepare_terrain(output: Path, cache: Path, bounds: tuple[float, float, float, float],
                    spacing: float, zoom: int, geoid_grid: Path, overwrite: bool = False) -> dict:
    if output.exists() and not overwrite:
        raise FileExistsError(f"Output exists; pass --overwrite to replace it: {output}")
    if not 7 <= zoom <= 13:
        raise ValueError("Terrain tile zoom must be between 7 and 13.")
    geoid_grid = geoid_grid.resolve(strict=True)
    x, y, crs  = projected_grid(bounds, spacing)
    xx, yy     = np.meshgrid(x, y)
    transform  = Transformer.from_crs(crs, 4326, always_xy=True, allow_ballpark=False, only_best=True)
    lon, lat   = transform.transform(xx, yy, errcheck=True)
    px, py     = mercator_pixels(lon, lat, zoom)
    left       = int(np.floor((px.min() - 1.0) / 256))
    right      = int(np.floor((px.max() + 1.0) / 256))
    top        = int(np.floor((py.min() - 1.0) / 256))
    bottom     = int(np.floor((py.max() + 1.0) / 256))
    tiles      = [(tile_x, tile_y) for tile_y in range(top, bottom + 1) for tile_x in range(left, right + 1)]
    if len(tiles) > 500:
        raise ValueError("More than 500 source tiles requested; reduce bounds or source zoom.")
    mosaic     = np.empty(((bottom - top + 1) * 256, (right - left + 1) * 256), dtype=np.float64)
    manifest   = []
    print(f"Preparing {len(x)} × {len(y)} terrain grid from {len(tiles)} source tiles.", flush=True)
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(load_tile, zoom, tile_x, tile_y, cache) for tile_x, tile_y in tiles]
        for future in futures:
            tile_x, tile_y, elevations, record = future.result()
            row    = (tile_y - top) * 256
            column = (tile_x - left) * 256
            mosaic[row:row + 256, column:column + 256] = elevations
            manifest.append(record)
    orthometric = np.maximum(sample_mosaic(mosaic, px, py, left, top), 0.0)
    terrain     = orthometric_to_ellipsoid(lon, lat, orthometric, geoid_grid)
    geoid       = terrain - orthometric
    source      = "Mapzen/AWS Terrain Tiles, SRTM/GMTED/ETOPO sources; bilinear 250 m HK80 demo sampling."
    source      = source.replace("250 m", f"{spacing:g} m")
    metadata    = {
        "source":              source,
        "sourceUrl":           "https://registry.opendata.aws/terrain-tiles/",
        "sourceAttribution":   "https://github.com/tilezen/joerd/blob/master/docs/attribution.md",
        "sourceFormat":        "https://github.com/tilezen/joerd/blob/master/docs/formats.md",
        "attribution":         ATTRIBUTION,
        "accessedUtc":         datetime.now(timezone.utc).isoformat(),
        "boundsRequested":     list(bounds),
        "projectedBounds":     [float(x[0]), float(y[0]), float(x[-1]), float(y[-1])],
        "width":               len(x),
        "height":              len(y),
        "spacingMetres":       spacing,
        "sourceZoom":          zoom,
        "sourceVerticalDatum": "EGM96 orthometric",
        "verticalDatum":       "WGS84 ellipsoid",
        "verticalConversion":  "h = max(H, 0) + N; explicit PROJ vgridshift +multiplier=1",
        "geoidGrid":           geoid_grid.name,
        "geoidGridSha256":     hashlib.sha256(geoid_grid.read_bytes()).hexdigest(),
        "geoidRangeMetres":    [float(geoid.min()), float(geoid.max())],
        "terrainRangeMetres":  [float(terrain.min()), float(terrain.max())],
        "tiles":               manifest,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".npz", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        np.savez_compressed(temporary_path,
                            x=x, y=y, terrain=terrain, crs_wkt=crs.to_wkt(),
                            vertical_datum="WGS84 ellipsoid", source=source,
                            source_vertical_datum="EGM96 orthometric",
                            source_url=metadata["sourceUrl"], attribution=ATTRIBUTION,
                            geoid_undulation=geoid.astype(np.float32),
                            provenance=json.dumps(metadata, ensure_ascii=False))
        temporary_path.replace(output)
    finally:
        temporary_path.unlink(missing_ok=True)
    output.with_suffix(".json").write_text(json.dumps(metadata, indent=2, ensure_ascii=False) + "\n")
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "data/wind/terrain-hong-kong.npz")
    parser.add_argument("--cache", type=Path, default=PROJECT_ROOT / ".cache/terrain")
    parser.add_argument("--bounds", nargs=4, type=float, default=DEFAULT_BOUNDS, metavar=("WEST", "SOUTH", "EAST", "NORTH"))
    parser.add_argument("--spacing", type=float, default=250.0)
    parser.add_argument("--zoom", type=int, default=11)
    parser.add_argument("--geoid-grid", type=Path, default=DEFAULT_GEOID)
    parser.add_argument("--overwrite", action="store_true")
    arguments = parser.parse_args()
    try:
        metadata = prepare_terrain(arguments.output, arguments.cache, tuple(arguments.bounds),
                                   arguments.spacing, arguments.zoom, arguments.geoid_grid, arguments.overwrite)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Terrain preparation failed: {error}\n")
    print(f"Saved {arguments.output}: {metadata['width']} × {metadata['height']}, WGS84 ellipsoid heights.")


if __name__ == "__main__":
    main()
