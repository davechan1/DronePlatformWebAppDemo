#!/usr/bin/env python3
"""Convert a legacy structured-grid VTK wind volume to the app's CF NetCDF schema.

This is an offline import tool. Runtime serving only reads the resulting NetCDF.
VTK does not declare velocity units or a CRS, so both must be supplied explicitly.
"""

import argparse
import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from pyproj import CRS
from scipy.io import netcdf_file


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MAX_POINTS   = 20_000_000
FILL_VALUE   = np.float32(-9.96921e36)
UNIT_FACTORS = {"m/s": 1.0, "mph": 0.44704}
VTK_DTYPES   = {"float": ">f4", "double": ">f8"}


class ConversionError(ValueError):
    """The input cannot be represented by the supported wind schema."""


@dataclass
class StructuredWind:
    x:       np.ndarray
    y:       np.ndarray
    z:       np.ndarray
    vectors: np.ndarray
    title:   str


def _line(stream):
    while True:
        raw = stream.readline(65_537)
        if not raw:
            raise ConversionError("Unexpected end of VTK file.")
        if len(raw) > 65_536:
            raise ConversionError("VTK header line is too long.")
        try:
            value = raw.decode("ascii").strip()
        except UnicodeDecodeError as error:
            raise ConversionError("Expected an ASCII VTK declaration.") from error
        if value:
            return value


def _numbers(stream, count, dtype, encoding):
    if dtype not in VTK_DTYPES:
        raise ConversionError("Only VTK float and double data are supported.")
    if encoding == "BINARY":
        byte_count = count * np.dtype(VTK_DTYPES[dtype]).itemsize
        raw        = stream.read(byte_count)
        if len(raw) != byte_count:
            raise ConversionError("Truncated VTK numeric block.")
        return np.frombuffer(raw, dtype=VTK_DTYPES[dtype]).astype(np.float64)

    result   = np.empty(count, dtype=np.float64)
    position = 0
    while position < count:
        tokens = _line(stream).split()
        if position + len(tokens) > count:
            raise ConversionError("Too many values in VTK numeric block.")
        try:
            result[position:position + len(tokens)] = [float(token) for token in tokens]
        except ValueError as error:
            raise ConversionError("Invalid VTK ASCII numeric value.") from error
        position += len(tokens)
    return result


def read_structured_vtk(source):
    """Read POINTS + one point VECTORS array; reject ambiguous/unstructured data."""
    with Path(source).open("rb") as stream:
        if not _line(stream).lower().startswith("# vtk datafile version"):
            raise ConversionError("Expected a legacy VTK header.")
        title    = _line(stream)
        encoding = _line(stream).upper()
        if encoding not in ("ASCII", "BINARY"):
            raise ConversionError("Expected ASCII or BINARY VTK encoding.")
        if _line(stream) != "DATASET STRUCTURED_GRID":
            raise ConversionError("Only legacy DATASET STRUCTURED_GRID is supported.")

        declaration = _line(stream).split()
        if len(declaration) != 4 or declaration[0] != "DIMENSIONS":
            raise ConversionError("Expected DIMENSIONS nx ny nz.")
        try:
            nx, ny, nz = (int(value) for value in declaration[1:])
        except ValueError as error:
            raise ConversionError("VTK dimensions must be integers.") from error
        count = math.prod((nx, ny, nz))
        if min(nx, ny, nz) < 2 or count > MAX_POINTS:
            raise ConversionError(f"Expected at least 2 x 2 x 2 and at most {MAX_POINTS:,} points.")

        declaration = _line(stream).split()
        if len(declaration) != 3 or declaration[:2] != ["POINTS", str(count)]:
            raise ConversionError("POINTS count does not match VTK dimensions.")
        points = _numbers(stream, count * 3, declaration[2], encoding).reshape(nz, ny, nx, 3)
        if _line(stream) != f"POINT_DATA {count}":
            raise ConversionError("Expected point-associated wind vectors matching the grid.")
        declaration = _line(stream).split()
        if len(declaration) != 3 or declaration[0] != "VECTORS":
            raise ConversionError("Expected a VECTORS point-data array.")
        vectors = _numbers(stream, count * 3, declaration[2], encoding).reshape(nz, ny, nx, 3)
        while trailing := stream.read(65_536):
            if trailing.strip():
                raise ConversionError("Additional VTK arrays are unsupported; export one wind VECTORS array.")

    if not np.isfinite(points).all():
        raise ConversionError("Grid coordinates must all be finite.")
    x = points[0, 0, :, 0].copy()
    y = points[0, :, 0, 1].copy()
    z = points[..., 2].copy()
    if not np.allclose(points[..., 0], x[None, None, :], rtol=0, atol=1e-6):
        raise ConversionError("X must be rectilinear and independent of y and level.")
    if not np.allclose(points[..., 1], y[None, :, None], rtol=0, atol=1e-6):
        raise ConversionError("Y must be rectilinear and independent of x and level.")
    for axis, values in (("x", x), ("y", y)):
        differences = np.diff(values)
        if not (np.all(differences > 0) or np.all(differences < 0)):
            raise ConversionError(f"{axis} coordinates must be strictly monotonic.")
    if x[0] > x[-1]:
        x       = x[::-1].copy()
        z       = z[:, :, ::-1].copy()
        vectors = vectors[:, :, ::-1, :].copy()
    if y[0] > y[-1]:
        y       = y[::-1].copy()
        z       = z[:, ::-1, :].copy()
        vectors = vectors[:, ::-1, :, :].copy()
    if nz > 1 and not np.all(np.diff(z, axis=0) > 0):
        raise ConversionError("Vertical levels must rise strictly in every grid column.")
    return StructuredWind(x, y, z, vectors, title)


def _variable(dataset, name, dtype, dimensions, values, **attributes):
    variable = dataset.createVariable(name, dtype, dimensions)
    for key, value in attributes.items():
        setattr(variable, key, value)
    variable[...] = values
    return variable


def _import_metadata(path, checksum, source_units, crs):
    """Bind optional provenance to the exact VTK, never infer its units or datum."""
    if path is None:
        return {}
    metadata = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(metadata, dict):
        raise ConversionError("Import metadata must be a JSON object.")
    # Reject non-finite JSON values before they can reach an HTTP response.
    json.dumps(metadata, allow_nan=False)
    if metadata.get("source_sha256") != checksum:
        raise ConversionError("Import metadata source_sha256 does not match this VTK.")
    if metadata.get("source_units") != source_units:
        raise ConversionError("Import metadata source_units disagrees with --source-units.")
    if metadata.get("vector_reference") != "projected_grid":
        raise ConversionError("This converter requires projected_grid vectors.")
    if "crs" not in metadata or not CRS.from_user_input(metadata["crs"]).equals(crs, ignore_axis_order=True):
        raise ConversionError("Import metadata CRS disagrees with the PRJ file.")
    for name in ("vertical_datum", "terrain_source"):
        if name in metadata and (not isinstance(metadata[name], str) or not metadata[name].strip()):
            raise ConversionError(f"Import metadata {name} must be a nonempty string.")
    if "simulation" in metadata and not isinstance(metadata["simulation"], dict):
        raise ConversionError("Import metadata simulation must be an object.")
    return metadata


def convert_vtk(source, output, crs_path, source_units, *, nodata=None,
                title="Kowloon wind volume", units_evidence="Explicit importer configuration",
                metadata_json=None):
    source   = Path(source)
    output   = Path(output)
    crs_path = Path(crs_path)
    if source.resolve() == output.resolve() or crs_path.resolve() == output.resolve():
        raise ConversionError("The output must not replace an input file.")
    if metadata_json is not None and Path(metadata_json).resolve() == output.resolve():
        raise ConversionError("The output must not replace the import metadata.")
    if source_units not in UNIT_FACTORS:
        raise ConversionError("Source velocity units must be m/s or mph.")
    crs_text = crs_path.read_text(encoding="utf-8").strip()
    crs      = CRS.from_wkt(crs_text)
    if not crs.is_projected or len(crs.axis_info) < 2:
        raise ConversionError("Supply a projected horizontal CRS in the PRJ file.")
    if any(abs(axis.unit_conversion_factor - 1.0) > 1e-12 for axis in crs.axis_info[:2]):
        raise ConversionError("Projected coordinates must use metres.")
    # The input contract is X=easting, Y=northing. EPSG:2326 formally lists
    # northing first, while ESRI PRJ commonly lists easting first; the backend
    # uses always_xy=True so both descriptions resolve the same VTK X/Y grid.
    if {axis.direction for axis in crs.axis_info[:2]} != {"east", "north"}:
        raise ConversionError("The projected CRS must describe easting and northing axes.")

    wind    = read_structured_vtk(source)
    factor  = UNIT_FACTORS[source_units]
    invalid = ~np.isfinite(wind.vectors).all(axis=-1)
    if nodata is not None:
        invalid |= (wind.vectors == nodata).any(axis=-1)
    values = wind.vectors * factor
    if np.any(np.abs(values[~invalid]) > np.finfo(np.float32).max):
        raise ConversionError("Wind components exceed the supported Float32 range.")
    values          = np.where(invalid[..., None], FILL_VALUE, values).astype(np.float32)
    nz, ny, nx      = wind.z.shape
    created         = datetime.now(timezone.utc).isoformat()
    with source.open("rb") as stream:
        source_checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    metadata = _import_metadata(metadata_json, source_checksum, source_units, crs)
    datum    = metadata.get("vertical_datum", "unknown")
    output.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=output.name + ".", suffix=".tmp", dir=output.parent)
    os.close(handle)
    try:
        with netcdf_file(temporary, "w", version=2) as dataset:
            dataset.Conventions              = "CF-1.10"
            dataset.title                    = title
            dataset.source                   = source.name
            dataset.source_sha256            = source_checksum
            dataset.source_description       = wind.title
            dataset.source_velocity_units    = source_units
            dataset.velocity_conversion      = f"multiply source U/V/W by {factor:g} to obtain m s-1"
            dataset.velocity_units_evidence  = units_evidence
            dataset.vector_basis             = "grid"
            dataset.vector_reference         = "projected_grid"
            dataset.vertical_datum           = datum.encode("utf-8")
            dataset.terrain_source           = metadata.get("terrain_source", "").encode("utf-8")
            dataset.import_metadata          = json.dumps(metadata, sort_keys=True, allow_nan=False)
            dataset.simulation_metadata      = json.dumps(metadata.get("simulation", {}), sort_keys=True, allow_nan=False)
            dataset.time_reference           = "unknown; no simulation timestamp was supplied"
            dataset.history                  = f"{created}: scripts/convert_wind.py; no spatial resampling"
            dataset.comment                  = ("Horizontal coordinates and vectors retain the source projected grid. "
                                                "The server transforms to WGS84 and geographic east/north. "
                                                "z retains the explicitly declared source vertical_datum, or unknown. "
                                                "terrain is the lowest model level; confirm it is the ground for other solvers.")
            dataset.createDimension("level", nz)
            dataset.createDimension("y", ny)
            dataset.createDimension("x", nx)
            _variable(dataset, "level", "i", ("level",), np.arange(nz),
                      long_name="model level index, bottom to top", units="1")
            _variable(dataset, "x", "d", ("x",), wind.x, standard_name="projection_x_coordinate",
                      long_name="projected easting", units="m", axis="X")
            _variable(dataset, "y", "d", ("y",), wind.y, standard_name="projection_y_coordinate",
                      long_name="projected northing", units="m", axis="Y")
            _variable(dataset, "z", "d", ("level", "y", "x"), wind.z,
                      long_name="model elevation in source DEM reference", units="m", positive="up",
                      vertical_datum=datum.encode("utf-8"), grid_mapping="crs")
            _variable(dataset, "terrain", "d", ("y", "x"), wind.z[0],
                      long_name="lowest model level elevation", units="m", vertical_datum=datum.encode("utf-8"),
                      grid_mapping="crs", coordinates="y x")
            mapping = _variable(dataset, "crs", "i", (), np.int32(0))
            for key, value in crs.to_cf().items():
                setattr(mapping, key, value)
            mapping.spatial_ref = crs_text
            for index, (name, standard_name) in enumerate((
                ("u", "grid_eastward_wind"),
                ("v", "grid_northward_wind"),
                ("w", "upward_air_velocity"),
            )):
                _variable(dataset, name, "f", ("level", "y", "x"), values[..., index],
                          standard_name=standard_name, units="m s-1", grid_mapping="crs",
                          coordinates="z y x", _FillValue=FILL_VALUE)
        os.replace(temporary, output)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return {"path": output, "shape": wind.z.shape, "missing_vectors": int(invalid.sum()), "factor": factor}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Legacy STRUCTURED_GRID VTK with one wind VECTORS array.")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "data/wind/kln-slow.nc")
    parser.add_argument("--crs", type=Path, required=True, help="PRJ/WKT for the source projected metre grid.")
    parser.add_argument("--source-units", choices=UNIT_FACTORS, required=True, help="Actual VTK vector units, not ASC units.")
    parser.add_argument("--nodata", type=float, help="Optional source vector missing-value sentinel.")
    parser.add_argument("--title", default="Kowloon wind volume")
    parser.add_argument("--units-evidence", default="Explicit importer configuration")
    parser.add_argument("--metadata-json", type=Path, help="Optional VTK-checksummed provenance, units, CRS and vertical datum.")
    parser.add_argument("--overwrite", action="store_true", help="Replace an existing NetCDF output.")
    args = parser.parse_args()
    if args.output.exists() and not args.overwrite:
        parser.error("Output already exists; use --overwrite to replace it.")
    try:
        result = convert_vtk(args.source, args.output, args.crs, args.source_units,
                             nodata=args.nodata, title=args.title, units_evidence=args.units_evidence,
                             metadata_json=args.metadata_json)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Wind conversion failed: {error}\n")
    print(f"Created {result['path']} ({result['path'].stat().st_size:,} bytes)")
    print(f"Shape level/y/x: {result['shape']}; missing vectors: {result['missing_vectors']}")
    print(f"Velocity units: {args.source_units} x {result['factor']:g} -> m/s")


if __name__ == "__main__":
    main()
