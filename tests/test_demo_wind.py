import hashlib
import json
from dataclasses import replace

import numpy as np
import pytest
from pyproj import CRS
from scipy.io import netcdf_file

from scripts.convert_wind import convert_vtk, read_structured_vtk
from scripts.generate_demo_wind import (
    LEVELS_AGL,
    MPH_TO_MPS,
    Profile,
    create_demo,
    dryden_parameters,
    dryden_shape,
    generate_profile,
    geographic_to_grid,
    grid_basis,
    read_terrain,
)


@pytest.fixture
def terrain():
    x = 831000.0 + np.arange(72) * 250.0
    y = 813000.0 + np.arange(64) * 250.0
    xx, yy = np.meshgrid(x, y)
    return {
        "x":              x,
        "y":              y,
        "terrain":        20.0 + 100.0 * np.exp(-((xx - x.mean()) ** 2 + (yy - y.mean()) ** 2) / 1e7),
        "crs_wkt":        CRS.from_epsg(2326).to_wkt(),
        "vertical_datum": "WGS84 ellipsoid",
        "source":         "Test terrain fixture, not production elevations",
    }


def test_reproducible_coherent_field_and_agl_heights(terrain):
    z, vectors, statistics = generate_profile(terrain)
    duplicate_z, duplicate_vectors, _ = generate_profile(terrain)
    _, another_seed, _ = generate_profile(terrain, replace(Profile(), seed=78))
    np.testing.assert_array_equal(z, duplicate_z)
    np.testing.assert_array_equal(vectors, duplicate_vectors)
    assert not np.array_equal(vectors[1:], another_seed[1:])
    np.testing.assert_allclose(z - terrain["terrain"], np.broadcast_to(np.array(LEVELS_AGL)[:, None, None], z.shape))
    np.testing.assert_array_equal(vectors[0], 0.0)
    assert np.isfinite(vectors).all()
    assert np.all(np.diff(z, axis=0) > 0)

    w       = vectors[4, ..., 2]
    nearby  = np.corrcoef(w[:, :-1].ravel(), w[:, 1:].ravel())[0, 1]
    distant = np.corrcoef(w[:, :-24].ravel(), w[:, 24:].ravel())[0, 1]
    vertical = np.corrcoef(vectors[3, ..., 2].ravel(), w.ravel())[0, 1]
    assert nearby > 0.8
    assert nearby > distant + 0.4
    assert 0.5 < vertical < 0.99
    np.testing.assert_allclose(vectors[1:, ..., 2].mean(axis=(1, 2)), 0.0, atol=1e-12)
    np.testing.assert_allclose(vectors[1:, ..., 2].std(axis=(1, 2)),
                               [layer["gust_rms_m_s"][2] for layer in statistics[1:]], rtol=1e-12)


def test_known_dryden_low_altitude_parameters_and_high_frequency_decay():
    physical, resolved, rms = dryden_parameters(304.8, Profile(), 250.0)
    # 1000 ft makes the MIL-F-8785C empirical denominator exactly one.
    np.testing.assert_allclose(physical, [304.8] * 3)
    np.testing.assert_array_equal(resolved, [1000.0] * 3)
    np.testing.assert_allclose(rms, [0.1 * 8.0 * (6.096 / 10) ** (1 / 7)] * 3)
    for transverse in (False, True):
        spectrum = dryden_shape(np.array([10.0, 100.0]), 1.0, transverse)
        # Dryden's high frequency tail approaches inverse wavenumber squared.
        assert 90 < spectrum[0] / spectrum[1] < 105


def test_mean_profile_uses_true_from_direction_and_all_three_vector_units(tmp_path, terrain):
    source   = tmp_path / "terrain.npz"
    output   = tmp_path / "wind.vtk"
    netcdf   = tmp_path / "wind.nc"
    profile  = replace(Profile(), turbulence_scale=0)
    np.savez(source, **terrain)
    metadata = create_demo(source, output, profile)
    wind     = read_structured_vtk(output)
    assert wind.z.shape == (8, 64, 72)
    np.testing.assert_allclose(wind.z[0], terrain["terrain"])
    # An unrotated NE flow would have equal negative components; a geographic
    # mean must vary slightly with grid convergence across Hong Kong.
    assert np.ptp(wind.vectors[1, ..., 0]) > 0.001
    basis = grid_basis(terrain["x"], terrain["y"], terrain["crs_wkt"])
    east  = (wind.vectors[1, ..., 0] * basis[0] + wind.vectors[1, ..., 1] * basis[1]) * MPH_TO_MPS
    north = (wind.vectors[1, ..., 0] * basis[2] + wind.vectors[1, ..., 1] * basis[3]) * MPH_TO_MPS
    np.testing.assert_allclose(east, -8.0 / np.sqrt(2), rtol=1e-7)
    np.testing.assert_allclose(north, -8.0 / np.sqrt(2), rtol=1e-7)
    from_degrees = np.degrees(np.arctan2(-east, -north)) % 360
    np.testing.assert_allclose(from_degrees, 45.0, atol=4e-6)
    convert_vtk(output, netcdf, output.with_suffix(".prj"), "mph")
    with netcdf_file(netcdf, "r", mmap=False) as dataset:
        for component, variable in enumerate(("u", "v", "w")):
            np.testing.assert_allclose(dataset.variables[variable][:], wind.vectors[..., component] * MPH_TO_MPS, rtol=1e-7)
        speed = np.hypot(dataset.variables["u"][4], dataset.variables["v"][4])
        np.testing.assert_allclose(speed, 8.0 * 10 ** (1 / 7), rtol=1e-6)
    assert metadata["source_units"] == "mph"
    assert metadata["vector_reference"] == "projected_grid"
    assert metadata["vertical_datum"] == "WGS84 ellipsoid"
    assert metadata["simulation"]["temporalMode"] == "frozen snapshot"


def test_artifacts_are_reproducible_bound_by_checksum_and_protected(tmp_path, terrain):
    source = tmp_path / "terrain.npz"
    output = tmp_path / "wind.vtk"
    np.savez(source, **terrain)
    create_demo(source, output)
    before = [output.with_suffix(suffix).read_bytes() for suffix in (".vtk", ".prj", ".json")]
    metadata = json.loads(before[2])
    assert metadata["source_sha256"] == hashlib.sha256(before[0]).hexdigest()
    with pytest.raises(FileExistsError, match="overwrite"):
        create_demo(source, output)
    create_demo(source, output, overwrite=True)
    after = [output.with_suffix(suffix).read_bytes() for suffix in (".vtk", ".prj", ".json")]
    assert before == after
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("problem", ["missing", "nan", "axis", "crs"])
def test_rejects_ambiguous_or_missing_terrain(tmp_path, terrain, problem):
    source = tmp_path / "terrain.npz"
    if problem == "missing":
        terrain.pop("vertical_datum")
    elif problem == "nan":
        terrain["terrain"][0, 0] = np.nan
    elif problem == "axis":
        terrain["x"][3] += 12
    else:
        terrain["crs_wkt"] = CRS.from_epsg(3857).to_wkt()
    np.savez(source, **terrain)
    with pytest.raises(ValueError):
        read_terrain(source)


def test_inverse_vector_rotation_works_for_an_off_axis_basis():
    angle = np.deg2rad(12)
    basis = (np.cos(angle), np.sin(angle), -np.sin(angle), np.cos(angle))
    u, v  = geographic_to_grid(-3.0, 5.0, basis)
    np.testing.assert_allclose(u * basis[0] + v * basis[1], -3.0)
    np.testing.assert_allclose(u * basis[2] + v * basis[3], 5.0)


@pytest.mark.parametrize("profile", [replace(Profile(), mean_speed_10m=-1),
                                     replace(Profile(), levels=(10.0, 20.0)),
                                     replace(Profile(), turbulence_scale=float("nan"))])
def test_rejects_invalid_profile_parameters(terrain, profile):
    with pytest.raises(ValueError):
        generate_profile(terrain, profile)
