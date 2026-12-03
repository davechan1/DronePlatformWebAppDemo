#!/usr/bin/env python3
"""Build one locally hosted Hong Kong background from a bounded imagery area.

The source is the public Lands Department Imagery Map API. Only 88 zoom-12
tiles are requested, at most one request per second. Cached tiles make an
interrupted download resumable; running again rebuilds the image without
redownloading valid source files.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:
    from PIL import Image
except ImportError:
    raise SystemExit(
        "Background preparation needs Pillow. Install it in your Python environment "
        "with: python3 -m pip install Pillow"
    )


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT  = PROJECT_ROOT / "frontend" / "background"
CACHE_ROOT   = PROJECT_ROOT / ".cache" / "background"
BOUNDS       = (113.72, 22.05, 114.56, 22.67)
ZOOM         = 12
TILE_SIZE    = 256
SOURCE_URL   = "https://mapapi.hkmapservice.gov.hk/gs/api/v1.0.0/xyz/imagery/WGS84/{z}/{x}/{y}.png"
LOGO_URL     = "https://api.hkmapservice.gov.hk/mapapi/landsdlogo.jpg"
DOCS_URL     = "https://portal.csdi.gov.hk/csdi-webpage/apidoc/ImageryMapAPI"
TERMS_URL    = "https://portal.csdi.gov.hk/csdi-webpage/doc/TNC"
CREDIT_URL   = "https://api.portal.hkmapservice.gov.hk/disclaimer"
VERSION      = 1


def atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


def validate_image(content: bytes, expected_size: tuple[int, int]) -> None:
    with Image.open(io.BytesIO(content)) as picture:
        if picture.format not in {"PNG", "JPEG"} or picture.size != expected_size:
            raise ValueError(f"Unexpected image: {picture.format}, {picture.size}; expected {expected_size}")
        picture.verify()


class Downloader:
    def __init__(self) -> None:
        self.last_request = 0.0
        self.downloads    = 0

    def get(self, url: str, path: Path, expected_size: tuple[int, int], max_bytes: int) -> bytes:
        if path.is_file() and path.stat().st_size <= max_bytes:
            content = path.read_bytes()
            try:
                validate_image(content, expected_size)
                return content
            except (OSError, ValueError):
                print(f"Replacing invalid cached image: {path.name}", flush=True)

        last_error = None
        for attempt in range(3):
            delay = max(0.0, 1.0 - (time.monotonic() - self.last_request))
            time.sleep(delay)
            self.last_request = time.monotonic()
            request           = Request(url, headers={
                "User-Agent": "HarbourDroneDashboard/1.0 (bounded offline background preparation)",
                "Accept":     "image/png,image/jpeg",
            })

            try:
                with urlopen(request, timeout=30) as response:
                    content_type = response.headers.get_content_type()
                    if content_type not in {"image/png", "image/jpeg"}:
                        raise ValueError(f"Expected an image; received {content_type}")
                    content = response.read(max_bytes + 1)
                    if len(content) > max_bytes:
                        raise ValueError(f"Image exceeds the {max_bytes:,}-byte download limit")

                validate_image(content, expected_size)
                atomic_write(path, content)
                self.downloads += 1
                return content
            except (HTTPError, URLError, OSError, ValueError) as error:
                last_error = error
                if attempt < 2:
                    time.sleep(2 ** (attempt + 1))

        raise RuntimeError(f"Could not download {url}: {last_error}. Run again to resume from the cache.")


def world_x(longitude: float) -> float:
    return (longitude + 180.0) / 360.0 * TILE_SIZE * (2 ** ZOOM)


def world_y(latitude: float) -> float:
    angle = math.radians(latitude)
    return (1.0 - math.asinh(math.tan(angle)) / math.pi) / 2.0 * TILE_SIZE * (2 ** ZOOM)


def reproject(mosaic: Image.Image, x_origin: int, y_origin: int) -> Image.Image:
    west, south, east, north = BOUNDS
    width                    = round(world_x(east) - world_x(west))
    height                   = round(width * (north - south) / (east - west))
    left                     = world_x(west) - x_origin
    right                    = world_x(east) - x_origin
    mesh                     = []

    # Each output row is linear in latitude. The Mercator source is nonlinear
    # in latitude, so using the source as an ordinary rectangle would misalign
    # the photograph. Sixteen-row strips approximate the exact inverse mapping
    # here to much less than 0.01 source pixel, without requiring GIS packages.
    for top in range(0, height, 16):
        bottom       = min(top + 16, height)
        top_latitude = north - top / height * (north - south)
        bot_latitude = north - bottom / height * (north - south)
        source_top   = world_y(top_latitude) - y_origin
        source_bot   = world_y(bot_latitude) - y_origin
        mesh.append(((0, top, width, bottom),
                     (left, source_top, left, source_bot, right, source_bot, right, source_top)))

    return mosaic.transform((width, height), Image.Transform.MESH, mesh, Image.Resampling.BICUBIC)


def main() -> None:
    west, south, east, north = BOUNDS
    x_min                    = math.floor(world_x(west) / TILE_SIZE)
    x_max                    = math.floor(world_x(east) / TILE_SIZE)
    y_min                    = math.floor(world_y(north) / TILE_SIZE)
    y_max                    = math.floor(world_y(south) / TILE_SIZE)
    tile_count               = (x_max - x_min + 1) * (y_max - y_min + 1)

    if tile_count > 100:
        raise RuntimeError("Background download is limited to 100 zoom-12 tiles.")

    mosaic     = Image.new("RGB", ((x_max - x_min + 1) * TILE_SIZE, (y_max - y_min + 1) * TILE_SIZE))
    downloader = Downloader()
    completed  = 0
    print(f"Preparing {tile_count} source tiles at zoom {ZOOM}; valid cached tiles are reused.", flush=True)

    for y in range(y_min, y_max + 1):
        for x in range(x_min, x_max + 1):
            url     = SOURCE_URL.format(z=ZOOM, x=x, y=y)
            path    = CACHE_ROOT / str(ZOOM) / str(x) / f"{y}.png"
            content = downloader.get(url, path, (TILE_SIZE, TILE_SIZE), 2 * 1024 * 1024)
            with Image.open(io.BytesIO(content)) as tile:
                mosaic.paste(tile.convert("RGB"), ((x - x_min) * TILE_SIZE, (y - y_min) * TILE_SIZE))
            completed += 1
            if completed % 10 == 0 or completed == tile_count:
                print(f"Prepared {completed}/{tile_count} tiles ({downloader.downloads} downloaded).", flush=True)

    picture = reproject(mosaic, x_min * TILE_SIZE, y_min * TILE_SIZE)
    encoded = io.BytesIO()
    picture.save(encoded, format="JPEG", quality=88, optimize=True)
    content = encoded.getvalue()
    validate_image(content, picture.size)
    atomic_write(OUTPUT_ROOT / "hong-kong.jpg", content)

    logo = downloader.get(LOGO_URL, CACHE_ROOT / "landsdlogo.jpg", (128, 128), 256 * 1024)
    atomic_write(OUTPUT_ROOT / "landsdlogo.jpg", logo)

    metadata = {
        "version":          VERSION,
        "name":             "Greater Hong Kong imagery",
        "imageUrl":         "/background/hong-kong.jpg",
        "logoUrl":          "/background/landsdlogo.jpg",
        "bounds":           list(BOUNDS),
        "projection":       "EPSG:4326",
        "width":            picture.width,
        "height":           picture.height,
        "bytes":            len(content),
        "sha256":           hashlib.sha256(content).hexdigest(),
        "preparedAtUtc":    datetime.now(timezone.utc).isoformat(),
        "source":           "Lands Department, HKSAR Government / CSDI Portal",
        "sourceUrl":        DOCS_URL,
        "sourceTileUrl":    SOURCE_URL,
        "sourceProjection": "EPSG:3857",
        "sourceZoom":       ZOOM,
        "sourceTileCount":  tile_count,
        "termsUrl":         TERMS_URL,
        "copyrightUrl":     CREDIT_URL,
        "credits": [
            "Map from Lands Department",
            "Aerial Photograph from Lands Department",
            "Guangdong-Hong Kong-Macao Greater Bay Area Satellite Image 2024 (Satellite Images from Landsat)",
            "Pan-Pearl River Delta Satellite Image 2016 (Satellite Images from Landsat)",
            "Globe Satellite Image 2001 (Satellite Images from MODIS)",
            "HKSAR Government / CSDI Portal; satellite imagery NASA/USGS",
        ],
        "reprojection": (
            "Zoom-12 Web Mercator tiles mosaicked and resampled to a north-up EPSG:4326 image "
            "over the exact bounds, using 16-row inverse-Mercator mesh strips and bicubic sampling. "
            "Prepared imagery is for geographic context, not a terrain elevation model."
        ),
    }
    atomic_write(OUTPUT_ROOT / "hong-kong.json", (json.dumps(metadata, indent=2) + "\n").encode())
    print(f"Saved {picture.width} x {picture.height} JPEG, {len(content):,} bytes: {OUTPUT_ROOT / 'hong-kong.jpg'}")
    print(f"SHA-256: {metadata['sha256']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Background preparation failed: {error}", file=sys.stderr)
        raise SystemExit(1)
