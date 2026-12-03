"""Wind checks use analytic fields so units, frames, interpolation and masks matter."""

from pathlib import Path
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient
from pyproj import CRS
from scipy.io import netcdf_file

from backend.app import create_app
from backend.settings import PROJECT_ROOT, Settings
from backend.wind import PreparedWind, WindCache, WindError, rotate_grid_vectors, vertical_slice


def write_wind(path, units="m s-1", speed=10.0, reference="projected_grid", descending=False):
    x       = np.linspace(836694.05, 840694.05, 5)
    y       = np.linspace(819069.8, 822069.8, 4)
    grid_x, grid_y = np.meshgrid(x, y)
    terrain = 100 + 0.02 * (grid_x - x[0]) + 0.03 * (grid_y - y[0])
    agl     = np.array([0, 100, 500])[:, None, None]
    z       = terrain[None] + agl
    u       = np.broadcast_to(speed + agl * 0.01, z.shape).copy()
    v       = np.full_like(z, 3.0)
    w       = np.full_like(z, 0.25)
    if descending:
        x, y          = x[::-1], y[::-1]
        z, u, v, w    = [values[:, ::-1, ::-1] for values in (z, u, v, w)]
        terrain       = terrain[::-1, ::-1]
    with netcdf_file(path, "w", version=2) as document:
        for name, length in (("x", 5), ("y", 4), ("level", 3)):
            document.createDimension(name, length)
        fields = (("x", x, ("x",)), ("y", y, ("y",)), ("terrain", terrain, ("y", "x")),
                  ("z", z, ("level", "y", "x")), ("u", u, ("level", "y", "x")),
                  ("v", v, ("level", "y", "x")), ("w", w, ("level", "y", "x")))
        for name, values, dimensions in fields:
            variable       = document.createVariable(name, "d", dimensions)
            variable.units = units if name in {"u", "v", "w"} else "m"
            variable[:]    = values
        mapping                 = document.createVariable("crs", "i", ())
        mapping.crs_wkt         = CRS.from_epsg(2326).to_wkt()
        document.vector_reference = reference
        document.vertical_datum = "unknown"
        document.title          = "Analytic test wind"
    return Path(path)


@pytest.fixture
def source(tmp_path):
    return write_wind(tmp_path / "wind.nc")


def test_hong_kong_datum_transform_and_grid_rotation(source):
    field = PreparedWind(source)
    lon, lat = field.forward.transform(836694.05, 819069.8)
    # Published projection origin transformed with the EPSG HK1980->WGS84
    # operation; merely interpreting the origin as WGS84 is ~300 m wrong.
    assert lon == pytest.approx(114.18100932670514, abs=1e-9)
    assert lat == pytest.approx(22.310602433881996, abs=1e-9)
    east_x, north_x, east_y, north_y = field.rotation
    assert np.all(east_x > 0.9999)
    assert np.all(north_y > 0.9999)
    # East of the central meridian, projected north tilts eastward. Grid-east
    # wind consequently has a negative geographic-north component.
    assert east_y[-1, -1] > 0.0001
    assert north_x[-1, -1] < -0.0001
    east, north = rotate_grid_vectors(10, 0, *field.rotation)
    assert np.hypot(east, north) == pytest.approx(np.full_like(east, 10), abs=1e-10)
    assert field.forward.accuracy == 1


def test_vector_rotation_signs_and_geographic_input(source, tmp_path):
    east, north = rotate_grid_vectors(2, 3, 0, -1, 1, 0)
    assert (east, north) == (3, -2)
    geographic = PreparedWind(write_wind(tmp_path / "east-north.nc", reference="geographic_east_north"))
    result     = geographic.field(100)
    valid      = np.isfinite(result[..., 0])
    assert result[valid, 0] == pytest.approx(np.full(valid.sum(), 11))
    assert result[valid, 1] == pytest.approx(np.full(valid.sum(), 3))


def test_vertical_interpolation_uses_agl_and_does_not_extrapolate():
    terrain = np.array([[0.0, 200.0]])
    z       = terrain[None] + np.array([0, 100, 300])[:, None, None]
    u       = np.broadcast_to(np.array([0.0, 10.0, 30.0])[:, None, None], z.shape).copy()
    result  = vertical_slice(z, terrain, u, u * 2, u * 0.1, 50)
    assert result[0, :, 0] == pytest.approx([5, 5])
    assert result[0, :, 1] == pytest.approx([10, 10])
    assert result[0, :, 2] == pytest.approx([0.5, 0.5])
    assert result[0, :, 3] == pytest.approx([50, 250])
    assert np.isnan(vertical_slice(z, terrain, u, u, u, -1)).all()
    assert np.isnan(vertical_slice(z, terrain, u, u, u, 301)).all()
    assert vertical_slice(z, terrain, u, u, u, 300)[0, 0, 0] == 30
    u[2, 0, 0] = np.nan
    assert vertical_slice(z, terrain, u, u, u, 100)[0, 0, 0] == 10
    assert np.isnan(vertical_slice(z, terrain, u, u, u, 200)[0, 0]).all()


def test_regular_wgs84_grid_masks_domain_corners_and_preserves_units(source):
    field  = PreparedWind(source)
    result = field.field(100)
    valid  = np.isfinite(result).all(axis=-1)
    assert result.shape == (4, 5, 4)
    assert result.dtype == np.dtype("<f4")
    assert 0 < valid.sum() < 20
    assert np.isnan(result[~valid]).all()
    assert np.hypot(result[valid, 0], result[valid, 1]) == pytest.approx(np.full(valid.sum(), np.hypot(11, 3)), rel=2e-6)
    assert result[valid, 2] == pytest.approx(np.full(valid.sum(), 0.25))
    assert np.min(result[valid, 3]) >= 200
    # Increasing longitude along columns and latitude along rows, with source
    # interpolation positions in y,x order rather than a north-up image flip.
    assert np.all(np.diff(field.samples[1, :, 1]) > 0)
    assert np.all(np.diff(field.samples[:, 1, 0]) > 0)


def test_descending_coordinates_are_oriented_with_their_data(source, tmp_path):
    ascending  = PreparedWind(source).field(50)
    descending = PreparedWind(write_wind(tmp_path / "descending.nc", descending=True)).field(50)
    np.testing.assert_allclose(ascending, descending, equal_nan=True)


def test_invalid_units_and_missing_vector_frame_fail_clearly(tmp_path):
    with pytest.raises(WindError, match="unsupported units"):
        PreparedWind(write_wind(tmp_path / "mph.nc", units="mph"))
    with pytest.raises(WindError, match="vector_reference"):
        PreparedWind(write_wind(tmp_path / "unknown-frame.nc", reference="unknown"))


def test_cache_reuses_binary_and_invalidates_replaced_source(source, tmp_path, monkeypatch):
    cache        = WindCache(source, tmp_path / "cache")
    first, etag  = cache.field(100)
    first_bytes  = first.read_bytes()
    first_mtime  = first.stat().st_mtime_ns
    metadata     = cache.metadata()
    assert metadata["verticalDatum"] == "unknown"
    assert metadata["heightReference"] == "above model ground"
    assert metadata["levels"] == [25, 50, 100, 200, 400]
    assert len(first_bytes) == 5 * 4 * 4 * 4
    with monkeypatch.context() as patch:
        patch.setattr(PreparedWind, "field", lambda *_: pytest.fail("A cached field was recomputed"))
        assert cache.field(100) == (first, etag)
        # A fresh process also reuses the persistent slice.
        assert WindCache(source, tmp_path / "cache").field(100) == (first, etag)
    assert first.stat().st_mtime_ns == first_mtime
    write_wind(source, speed=20)
    second, next_etag = cache.field(100)
    assert second != first
    assert next_etag != etag
    assert second.read_bytes() != first_bytes
    assert cache.metadata()["id"] != metadata["id"]


def test_wind_http_contract_cache_head_and_invalid_height(source, tmp_path):
    settings = Settings(wind_file=source, wind_cache_root=tmp_path / "cache")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/config").json()["wind"] == {
            "available": True, "metadataUrl": "/api/wind/metadata",
        }
        metadata = client.get("/api/wind/metadata")
        assert metadata.status_code == 200
        assert metadata.json()["layout"]["rowOrder"] == "south-to-north"
        response = client.get("/api/wind/field?height=100")
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/octet-stream"
        assert len(response.content) == 320
        assert np.frombuffer(response.content, dtype="<f4").size == 80
        head = client.head("/api/wind/field?height=100")
        assert head.status_code == 200
        assert head.headers["content-length"] == "320"
        assert head.content == b""
        cached = client.get("/api/wind/field?height=100", headers={"If-None-Match": response.headers["etag"]})
        assert cached.status_code == 304
        assert cached.content == b""
        assert client.get("/api/wind/field?height=999").status_code == 400
        assert client.get("/api/wind/field?height=50.5").status_code == 422
        assert client.get("/api/wind/field?height=nan").status_code == 422
        dataset_id = metadata.json()["id"]
        assert client.get(f"/api/wind/field?height=100&id={dataset_id}").status_code == 200
        write_wind(source, speed=20)
        stale = client.get(f"/api/wind/field?height=100&id={dataset_id}")
        assert stale.status_code == 409
        assert "Refresh wind metadata" in stale.json()["detail"]
        refreshed_id = client.get("/api/wind/metadata").json()["id"]
        assert refreshed_id != dataset_id
        assert client.get(f"/api/wind/field?height=100&id={refreshed_id}").status_code == 200
        replaced = client.get("/api/wind/field?height=100", headers={"If-None-Match": response.headers["etag"]})
        assert replaced.status_code == 200
        assert replaced.headers["etag"] != response.headers["etag"]


def test_missing_or_invalid_wind_does_not_break_existing_app(tmp_path):
    settings = Settings(wind_file=tmp_path / "missing.nc", wind_cache_root=tmp_path / "cache")
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/config").json()["wind"]["available"] is False
        assert client.get("/api/wind/metadata").status_code == 503
        assert client.get("/api/wind/field").status_code == 503
        assert client.get("/api/health").status_code == 200
        assert client.get("/").status_code == 200
        settings.wind_file.write_text("not netcdf")
        response = client.get("/api/wind/metadata")
        assert response.status_code == 503
        assert "could not be read" in response.json()["detail"]
        assert client.get("/api/config").status_code == 200


def test_wind_file_relative_environment_is_project_relative(monkeypatch):
    monkeypatch.setenv("WIND_FILE", "data/wind/replacement.nc")
    assert Settings.from_env().wind_file == PROJECT_ROOT / "data" / "wind" / "replacement.nc"


def test_simulation_provenance_reaches_metadata_without_inventing_time(source, tmp_path):
    simulation = {"kind": "synthetic", "model": "Dryden-inspired spatial turbulence", "seed": 42,
                  "meanSpeed10m": 8, "meanWindFromDegrees": 45, "temporalMode": "frozen snapshot"}
    with netcdf_file(source, "a") as document:
        document.simulation_metadata = json.dumps(simulation)
        document.vertical_datum      = "WGS84 ellipsoid"
        document.terrain_source      = "Regional DEM"
    settings = Settings(wind_file=source, wind_cache_root=tmp_path / "cache")
    with TestClient(create_app(settings)) as client:
        metadata = client.get("/api/wind/metadata").json()
        assert metadata["simulation"] == simulation
        assert metadata["simulationTime"] == "unknown"
        assert metadata["verticalDatum"] == "WGS84 ellipsoid"
        assert metadata["terrainSource"] == "Regional DEM"
    with netcdf_file(source, "a") as document:
        document.simulation_metadata = '["invalid metadata"]'
    with pytest.raises(WindError, match="JSON object"):
        PreparedWind(source)


def test_default_wind_is_the_regional_synthetic_demo(monkeypatch):
    monkeypatch.delenv("WIND_FILE", raising=False)
    assert Settings.from_env().wind_file == PROJECT_ROOT / "data/wind/hong-kong-demo.nc"


def test_bundled_regional_demo_reaches_hong_kong_islands_and_mountains():
    source = PROJECT_ROOT / "data/wind/hong-kong-demo.nc"
    field  = PreparedWind(source)
    assert field.z.shape == (8, 277, 349)
    assert field.datum == "WGS84 ellipsoid"
    assert field.simulation["kind"] == "synthetic"
    assert field.simulation["temporalMode"] == "frozen snapshot"
    # Cover separated islands, the border, the harbour and the mountain peak.
    places = [(113.86, 22.25), (114.025, 22.21), (114.26, 22.166), (114.434, 22.543),
              (114.113, 22.528), (114.17, 22.29), (114.125, 22.411)]
    for height in (25, 100, 400):
        result = field.field(height)
        for longitude, latitude in places:
            column = round((longitude - field.bounds["west"]) / (field.bounds["east"] - field.bounds["west"]) * (len(field.x) - 1))
            row    = round((latitude - field.bounds["south"]) / (field.bounds["north"] - field.bounds["south"]) * (len(field.y) - 1))
            assert np.isfinite(result[row, column]).all()
        # The prescribed spatial mean points southwest: wind FROM true NE.
        east, north = np.nanmean(result[..., :2], axis=(0, 1))
        assert np.degrees(np.arctan2(-east, -north)) == pytest.approx(45, abs=0.1)
        expected = 8 * (height / 10) ** (1 / 7)
        assert np.hypot(east, north) == pytest.approx(expected, rel=0.002)
        assert np.nanstd(result[..., 2]) > 0.5
