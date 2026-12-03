import struct

import numpy as np
from pyproj import Transformer
import pytest

from scripts.prepare_wind_terrain import (
    DEFAULT_BOUNDS,
    decode_terrarium,
    mercator_pixels,
    orthometric_to_ellipsoid,
    projected_grid,
    sample_mosaic,
)


def test_terrarium_decoding_preserves_fraction_and_negative_elevations():
    pixels = np.array([[[128, 0, 0], [128, 25, 128], [127, 255, 0]]], dtype=np.uint8)
    np.testing.assert_allclose(decode_terrarium(pixels), [[0, 25.5, -1]])
    with pytest.raises(ValueError, match="missing"):
        decode_terrarium(np.array([[[0, 0, 0]]], dtype=np.uint8))


def test_grid_encloses_geographic_boundary_and_is_regular():
    x, y, crs = projected_grid(DEFAULT_BOUNDS, 250)
    west, south, east, north = DEFAULT_BOUNDS
    lon = np.concatenate([np.linspace(west, east, 201), np.linspace(west, east, 201),
                          np.full(201, west), np.full(201, east)])
    lat = np.concatenate([np.full(201, south), np.full(201, north),
                          np.linspace(south, north, 201), np.linspace(south, north, 201)])
    tx, ty = Transformer.from_crs(4326, crs, always_xy=True).transform(lon, lat)
    assert x[0] <= tx.min() <= tx.max() <= x[-1]
    assert y[0] <= ty.min() <= ty.max() <= y[-1]
    np.testing.assert_allclose(np.diff(x), 250)
    np.testing.assert_allclose(np.diff(y), 250)
    assert crs.to_epsg() == 2326


def test_dem_sampling_uses_pixel_centres_and_interpolates_across_tile_seam():
    mosaic = np.broadcast_to(np.arange(512, dtype=np.float64), (256, 512))
    values = sample_mosaic(mosaic, np.array([0.5, 255.5, 256, 256.5]), np.full(4, 10.5), 0, 0)
    np.testing.assert_allclose(values, [0, 255, 255.5, 256])
    px, py = mercator_pixels(np.array([0.0]), np.array([0.0]), 1)
    np.testing.assert_allclose([px[0], py[0]], [256, 256])
    with pytest.raises(ValueError, match="beyond"):
        sample_mosaic(mosaic, np.array([0.0]), np.array([1.0]), 0, 0)


def test_explicit_geoid_conversion_adds_undulation(tmp_path):
    # GTX nodes run from southwest to northeast. Known +3..+6 m undulations
    # independently check the forward sign and interpolation without the host DEM.
    grid = tmp_path / "test-geoid.gtx"
    with grid.open("wb") as stream:
        stream.write(struct.pack(">ddddii", 20.0, 110.0, 1.0, 1.0, 2, 2))
        stream.write(np.array([[3, 4], [5, 6]], dtype=">f4").tobytes())
    result = orthometric_to_ellipsoid(np.array([110.5, 110.0]), np.array([20.5, 20.0]),
                                      np.array([100.0, 0.0]), grid)
    np.testing.assert_allclose(result, [104.5, 3.0], atol=1e-7)
    with pytest.raises(FileNotFoundError):
        orthometric_to_ellipsoid(np.array([110.0]), np.array([20.0]), np.array([0.0]), tmp_path / "missing.gtx")
