from pathlib import Path
import hashlib
import json
import os

import numpy as np
import pytest
from pyproj import CRS
from scipy.io import netcdf_file

from scripts.convert_wind import ConversionError, FILL_VALUE, convert_vtk, read_structured_vtk


WKT = ('PROJCS["Hong_Kong_1980_Grid",GEOGCS["GCS_Hong_Kong_1980",'
       'DATUM["D_Hong_Kong_1980",SPHEROID["International_1924",6378388,297]],'
       'PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],'
       'PROJECTION["Transverse_Mercator"],PARAMETER["False_Easting",836694.05],'
       'PARAMETER["False_Northing",819069.8],PARAMETER["Central_Meridian",114.178555555556],'
       'PARAMETER["Scale_Factor",1],PARAMETER["Latitude_Of_Origin",22.3121333333333],UNIT["Meter",1]]')


def sample_volume():
    z_index, y_index, x_index = np.indices((3, 2, 4))
    points  = np.stack((831000 + x_index * 64, 816000 + y_index * 64,
                        x_index * 2 + y_index * 3 + z_index * 20), axis=-1).astype(float)
    vectors = np.stack((x_index + z_index * 10, -y_index - 1, z_index * 0.25), axis=-1).astype(float)
    return points, vectors


def write_vtk(path, points, vectors, encoding="BINARY"):
    nz, ny, nx = points.shape[:3]
    count      = nx * ny * nz
    with path.open("wb") as stream:
        stream.write((f"# vtk DataFile Version 3.0\nTest wind volume\n{encoding}\n"
                      f"DATASET STRUCTURED_GRID\nDIMENSIONS {nx} {ny} {nz}\n"
                      f"POINTS {count} double\n").encode("ascii"))
        for index, values in enumerate((points, vectors)):
            if index:
                stream.write(f"\nPOINT_DATA {count}\nVECTORS wind_vectors double\n".encode("ascii"))
            if encoding == "BINARY":
                stream.write(values.astype(">f8").tobytes())
            else:
                for value in values.reshape(-1, 3):
                    stream.write((" ".join(map(str, value)) + "\n").encode("ascii"))
        stream.write(b"\n")


@pytest.mark.parametrize("encoding", ["BINARY", "ASCII"])
@pytest.mark.parametrize("units,factor", [("m/s", 1), ("mph", 0.44704)])
def test_conversion_preserves_terrain_levels_and_converts_all_components(tmp_path, encoding, units, factor):
    points, vectors = sample_volume()
    source          = tmp_path / "wind.vtk"
    projection      = tmp_path / "wind.prj"
    output          = tmp_path / "data/wind.nc"
    projection.write_text(WKT)
    write_vtk(source, points, vectors, encoding)
    original = source.read_bytes()
    convert_vtk(source, output, projection, units)
    assert source.read_bytes() == original
    with netcdf_file(output, "r", mmap=False) as dataset:
        assert dataset.Conventions == b"CF-1.10"
        assert dataset.vector_reference == b"projected_grid"
        assert dataset.vertical_datum == b"unknown"
        assert dataset.source_velocity_units.decode() == units
        assert dataset.dimensions == {"level": 3, "y": 2, "x": 4}
        assert "time" not in dataset.variables
        assert not hasattr(dataset.variables["z"], "standard_name")
        np.testing.assert_array_equal(dataset.variables["x"][:], points[0, 0, :, 0])
        np.testing.assert_array_equal(dataset.variables["y"][:], points[0, :, 0, 1])
        np.testing.assert_array_equal(dataset.variables["z"][:], points[..., 2])
        np.testing.assert_array_equal(dataset.variables["terrain"][:], points[0, ..., 2])
        for index, name in enumerate(("u", "v", "w")):
            variable = dataset.variables[name]
            assert variable.units == b"m s-1"
            assert variable.grid_mapping == b"crs"
            np.testing.assert_allclose(variable[:], vectors[..., index] * factor, rtol=1e-7)
        assert dataset.variables["crs"].grid_mapping_name == b"transverse_mercator"
        assert dataset.variables["crs"].spatial_ref.decode() == WKT


def test_descending_axes_reverse_positions_and_vectors_without_flipping_sign(tmp_path):
    points, vectors = sample_volume()
    source          = tmp_path / "wind.vtk"
    write_vtk(source, points[:, ::-1, ::-1], vectors[:, ::-1, ::-1])
    wind = read_structured_vtk(source)
    np.testing.assert_array_equal(wind.x, points[0, 0, :, 0])
    np.testing.assert_array_equal(wind.y, points[0, :, 0, 1])
    np.testing.assert_array_equal(wind.z, points[..., 2])
    np.testing.assert_array_equal(wind.vectors, vectors)


def test_invalid_vectors_are_missing_not_calm(tmp_path):
    points, vectors       = sample_volume()
    vectors[0, 0, 0, 0]   = np.nan
    vectors[0, 0, 1, 1]   = np.inf
    vectors[0, 0, 2, 2]   = -9999
    source                = tmp_path / "wind.vtk"
    projection            = tmp_path / "wind.prj"
    output                = tmp_path / "wind.nc"
    projection.write_text(WKT)
    write_vtk(source, points, vectors)
    result = convert_vtk(source, output, projection, "mph", nodata=-9999)
    assert result["missing_vectors"] == 3
    with netcdf_file(output, "r", mmap=False) as dataset:
        for name in ("u", "v", "w"):
            np.testing.assert_array_equal(dataset.variables[name][0, 0, :3], [FILL_VALUE] * 3)
            assert dataset.variables[name]._FillValue == FILL_VALUE
        assert dataset.variables["w"][0, 0, 3] == 0  # Real calm wind is still valid.


@pytest.mark.parametrize("problem", ["curved_x", "nonmonotonic_x", "crossing_levels", "nan_height"])
def test_rejects_geometry_that_cannot_be_sampled_as_rectilinear_columns(tmp_path, problem):
    points, vectors = sample_volume()
    if problem == "curved_x":
        points[1, 1, 1, 0] += 1
    elif problem == "nonmonotonic_x":
        points[:, :, 2, 0] = points[:, :, 0, 0]
    elif problem == "crossing_levels":
        points[1, 0, 0, 2] = points[0, 0, 0, 2]
    else:
        points[0, 0, 0, 2] = np.nan
    source = tmp_path / "wind.vtk"
    write_vtk(source, points, vectors)
    with pytest.raises(ConversionError):
        read_structured_vtk(source)


def test_rejects_truncated_and_extra_arrays(tmp_path):
    points, vectors = sample_volume()
    source          = tmp_path / "wind.vtk"
    write_vtk(source, points, vectors)
    original = source.read_bytes()
    source.write_bytes(original[:-10])
    with pytest.raises(ConversionError, match="Truncated"):
        read_structured_vtk(source)
    source.write_bytes(original + b"VECTORS unrelated double\n")
    with pytest.raises(ConversionError, match="Additional"):
        read_structured_vtk(source)


def test_requires_two_vertical_levels_for_backend_interpolation(tmp_path):
    points, vectors = sample_volume()
    source          = tmp_path / "surface.vtk"
    write_vtk(source, points[:1], vectors[:1])
    with pytest.raises(ConversionError, match="at least 2 x 2 x 2"):
        read_structured_vtk(source)


def test_import_metadata_preserves_simulation_and_vertical_datum(tmp_path):
    points, vectors = sample_volume()
    source          = tmp_path / "demo.vtk"
    projection      = tmp_path / "demo.prj"
    metadata_path   = tmp_path / "demo.json"
    output          = tmp_path / "demo.nc"
    projection.write_text(CRS.from_epsg(2326).to_wkt())
    write_vtk(source, points, vectors)
    metadata = {
        "source_sha256":    hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_units":     "mph",
        "vector_reference": "projected_grid",
        "crs":              "EPSG:2326",
        "vertical_datum":   "WGS84 ellipsoid",
        "terrain_source":   "Regional DEM with explicit geoid conversion",
        "simulation":       {"kind": "synthetic", "seed": 42, "temporalMode": "frozen snapshot"},
    }
    metadata_path.write_text(json.dumps(metadata))
    convert_vtk(source, output, projection, "mph", metadata_json=metadata_path)
    with netcdf_file(output, "r", mmap=False) as document:
        assert document.vertical_datum == b"WGS84 ellipsoid"
        assert document.variables["z"].vertical_datum == b"WGS84 ellipsoid"
        assert document.variables["terrain"].vertical_datum == b"WGS84 ellipsoid"
        assert json.loads(document.simulation_metadata) == metadata["simulation"]
        assert json.loads(document.import_metadata) == metadata
        np.testing.assert_allclose(document.variables["u"][:], vectors[..., 0] * 0.44704, rtol=1e-7)

    original = output.read_bytes()
    for name, wrong, message in (("source_sha256", "0" * 64, "source_sha256"),
                                 ("source_units", "m/s", "source_units"),
                                 ("vector_reference", "geographic_east_north", "projected_grid"),
                                 ("crs", "EPSG:3857", "CRS")):
        metadata_path.write_text(json.dumps({**metadata, name: wrong}))
        with pytest.raises(ConversionError, match=message):
            convert_vtk(source, output, projection, "mph", metadata_json=metadata_path)
        assert output.read_bytes() == original


def test_optional_netcdf_matches_every_source_vector_and_all_twenty_levels():
    source_path = os.environ.get("WINDNINJA_TEST_VTK")
    netcdf_path = os.environ.get("WINDNINJA_TEST_NETCDF")
    if not source_path or not netcdf_path:
        pytest.skip("Set WINDNINJA_TEST_VTK and WINDNINJA_TEST_NETCDF for the optional source comparison.")

    source = Path(source_path).expanduser()
    output = Path(netcdf_path).expanduser()

    # Read the source binary blocks independently of the converter's reader.
    count = 151 * 131 * 20
    with source.open("rb") as stream:
        while not stream.readline().startswith(b"POINTS "):
            pass
        points = np.frombuffer(stream.read(count * 3 * 8), dtype=">f8").reshape(20, 131, 151, 3)
        while not stream.readline().startswith(b"VECTORS "):
            pass
        vectors = np.frombuffer(stream.read(count * 3 * 8), dtype=">f8").reshape(20, 131, 151, 3)
    with netcdf_file(output, "r", mmap=False) as dataset:
        assert dataset.dimensions == {"level": 20, "y": 131, "x": 151}
        assert dataset.source_velocity_units == b"m/s"
        np.testing.assert_array_equal(dataset.variables["z"][:], points[..., 2])
        np.testing.assert_array_equal(dataset.variables["terrain"][:], points[0, ..., 2])
        np.testing.assert_array_equal(dataset.variables["x"][:], points[0, 0, :, 0])
        np.testing.assert_array_equal(dataset.variables["y"][:], points[0, :, 0, 1])
        for index, name in enumerate(("u", "v", "w")):
            np.testing.assert_allclose(dataset.variables[name][:], vectors[..., index], rtol=6e-8, atol=1e-12)
