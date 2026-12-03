"""Prepare solver-independent NetCDF wind volumes for the browser.

The input is a CF-described, rectilinear projected grid: x/y in metres, z and
terrain in a documented model elevation reference, and u/v/w in metres/second.
Runtime requests never read VTK or infer units from a filename. The browser gets
one horizontal AGL slice on a regular WGS84 grid, with geographic east/north/up
velocities and model elevation. An unknown vertical datum remains unknown.
"""

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path

import numpy as np
import pyproj
from pyproj import CRS, Geod, Transformer
from scipy.interpolate import RegularGridInterpolator
from scipy.io import netcdf_file

from backend.settings import PROJECT_ROOT


CACHE_VERSION      = 2
SUPPORTED_HEIGHTS  = (25, 50, 100, 200, 400)
DEFAULT_HEIGHT     = 100
DEFAULT_CACHE_ROOT = PROJECT_ROOT / ".cache" / "wind"
SPEED_UNITS        = {"m/s", "m s-1", "m s^-1", "m s**-1"}


class WindError(ValueError):
    """A wind source is absent, unsupported, or has inconsistent metadata."""


class WindVersionError(WindError):
    """The browser must refresh metadata before using a replacement source."""


def _text(value, default=""):
    if value is None:
        return default
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def _values(variable):
    values = np.array(variable[:], dtype=np.float64, copy=True)
    for attribute in ("_FillValue", "missing_value"):
        fill = getattr(variable, attribute, None)
        if fill is not None:
            values[np.isin(values, np.atleast_1d(fill))] = np.nan
    values = values * float(getattr(variable, "scale_factor", 1)) + float(getattr(variable, "add_offset", 0))
    values[~np.isfinite(values)] = np.nan
    return values


def _variable(document, name, dimensions, units):
    variable = document.variables.get(name)
    if variable is None or variable.dimensions != dimensions:
        raise WindError(f"Wind NetCDF needs {name}{dimensions}.")
    if _text(getattr(variable, "units", None)) not in units:
        raise WindError(f"Wind NetCDF {name} has unsupported units; normalize the source before import.")
    return _values(variable)


def rotate_grid_vectors(u, v, east_x, north_x, east_y, north_y):
    """Resolve projected-grid axis components into local geographic east/north."""
    return u * east_x + v * east_y, u * north_x + v * north_y


def vertical_slice(z, terrain, u, v, w, height):
    """Interpolate between adjacent valid levels, never outside the model volume."""
    agl        = z - terrain[np.newaxis, :, :]
    level      = np.sum(agl <= height, axis=0) - 1
    lower      = np.clip(level, 0, z.shape[0] - 2)
    upper      = lower + 1
    lower_z    = np.take_along_axis(agl, lower[np.newaxis], axis=0)[0]
    upper_z    = np.take_along_axis(agl, upper[np.newaxis], axis=0)[0]
    valid      = np.isfinite(terrain) & (height >= agl[0]) & (height <= agl[-1])
    valid     &= np.isfinite(lower_z) & np.isfinite(upper_z) & (upper_z > lower_z)
    fraction   = np.divide(height - lower_z, upper_z - lower_z,
                           out=np.zeros_like(terrain), where=valid)
    components = []
    for values in (u, v, w):
        low    = np.take_along_axis(values, lower[np.newaxis], axis=0)[0]
        high   = np.take_along_axis(values, upper[np.newaxis], axis=0)[0]
        result = low + (high - low) * fraction
        # An exact model level does not need its neighbour's velocity sample.
        result = np.where(fraction == 0, low, np.where(fraction == 1, high, result))
        components.append(result)
    components.append(terrain + height)
    result         = np.stack(components, axis=-1)
    valid         &= np.isfinite(result).all(axis=-1)
    result[~valid] = np.nan
    return result


class PreparedWind:
    """Validated in-memory source plus reusable geographic sampling geometry."""

    def __init__(self, source):
        try:
            with netcdf_file(source, mode="r", mmap=False) as document:
                self.x       = _variable(document, "x", ("x",), {"m", "metre", "meter"})
                self.y       = _variable(document, "y", ("y",), {"m", "metre", "meter"})
                self.z       = _variable(document, "z", ("level", "y", "x"), {"m", "metre", "meter"})
                self.terrain = _variable(document, "terrain", ("y", "x"), {"m", "metre", "meter"})
                self.u       = _variable(document, "u", ("level", "y", "x"), SPEED_UNITS)
                self.v       = _variable(document, "v", ("level", "y", "x"), SPEED_UNITS)
                self.w       = _variable(document, "w", ("level", "y", "x"), SPEED_UNITS)
                mapping      = document.variables.get("crs")
                crs_wkt      = _text(getattr(mapping, "crs_wkt", getattr(mapping, "spatial_ref", None)))
                reference    = _text(getattr(document, "vector_reference", None))
                self.title   = _text(getattr(document, "title", None), "Local wind field")
                self.datum   = _text(getattr(document, "vertical_datum", None), "unknown")
                self.origin  = _text(getattr(document, "source", None), source.name)
                self.time    = _text(getattr(document, "simulation_time", None), "unknown")
                self.terrain_source = _text(getattr(document, "terrain_source", None))
                self.simulation     = json.loads(_text(getattr(document, "simulation_metadata", None), "{}"))
                if not isinstance(self.simulation, dict):
                    raise WindError("Wind NetCDF simulation_metadata must describe a JSON object.")
                json.dumps(self.simulation, allow_nan=False)
            if not crs_wkt or reference not in {"projected_grid", "geographic_east_north"}:
                raise WindError("Wind NetCDF needs CRS WKT and vector_reference projected_grid or geographic_east_north.")
            self.crs = CRS.from_user_input(crs_wkt)
            if not self.crs.is_projected:
                raise WindError("Wind NetCDF x/y must use a projected CRS in metres.")
            if any(not np.isclose(axis.unit_conversion_factor, 1) for axis in self.crs.axis_info[:2]):
                raise WindError("Wind NetCDF projected CRS must use metre coordinates.")
            self._validate_and_orient()
            self._prepare_coordinates(reference)
        except WindError:
            raise
        except (OSError, ValueError, TypeError, AttributeError, UnicodeError, pyproj.exceptions.ProjError) as error:
            raise WindError(f"Wind NetCDF could not be read or transformed: {error}") from None

    def _validate_and_orient(self):
        if len(self.x) < 2 or len(self.y) < 2 or self.z.shape[0] < 2:
            raise WindError("Wind NetCDF needs at least two x/y samples and two vertical levels.")
        if self.z.shape[1:] != (len(self.y), len(self.x)) or self.terrain.shape != self.z.shape[1:]:
            raise WindError("Wind NetCDF coordinate and field dimensions do not match.")
        if any(values.shape != self.z.shape for values in (self.u, self.v, self.w)):
            raise WindError("Wind NetCDF velocity and elevation dimensions do not match.")
        for name, axis in (("x", -1), ("y", -2)):
            values = getattr(self, name)
            if not np.isfinite(values).all() or not (np.all(np.diff(values) > 0) or np.all(np.diff(values) < 0)):
                raise WindError(f"Wind NetCDF {name} coordinates must be finite and strictly monotonic.")
            if values[0] > values[-1]:
                setattr(self, name, values[::-1])
                for field in ("z", "terrain", "u", "v", "w"):
                    setattr(self, field, np.flip(getattr(self, field), axis=axis))
        differences = np.diff(self.z, axis=0)
        if np.any(np.isfinite(differences) & (differences <= 0)):
            raise WindError("Wind NetCDF model elevation must increase with vertical level.")

    def _prepare_coordinates(self, reference):
        # Disallow a silent ballpark datum transform. PROJ selects the available
        # Hong Kong 1980 -> WGS84 operation, including its datum shift.
        self.forward  = Transformer.from_crs(self.crs, "EPSG:4326", always_xy=True,
                                             allow_ballpark=False, only_best=True)
        inverse       = Transformer.from_crs("EPSG:4326", self.crs, always_xy=True,
                                             allow_ballpark=False, only_best=True)
        grid_x, grid_y = np.meshgrid(self.x, self.y)
        lon, lat      = self.forward.transform(grid_x, grid_y, errcheck=True)
        self.bounds   = {
            "west":  float(np.min(lon)),
            "south": float(np.min(lat)),
            "east":  float(np.max(lon)),
            "north": float(np.max(lat)),
        }
        target_lon    = np.linspace(self.bounds["west"], self.bounds["east"], len(self.x))
        target_lat    = np.linspace(self.bounds["south"], self.bounds["north"], len(self.y))
        target_x, target_y = inverse.transform(*np.meshgrid(target_lon, target_lat), errcheck=True)
        self.samples      = np.stack((target_y, target_x), axis=-1)
        if reference == "geographic_east_north":
            self.rotation = (1, 0, 0, 1)
            return
        geod     = Geod(ellps="WGS84")
        rotation = []
        for dx, dy in ((0.5, 0), (0, 0.5)):
            lon_a, lat_a = self.forward.transform(grid_x - dx, grid_y - dy, errcheck=True)
            lon_b, lat_b = self.forward.transform(grid_x + dx, grid_y + dy, errcheck=True)
            azimuth     = geod.inv(lon_a, lat_a, lon_b, lat_b)[0]
            angle       = np.deg2rad(azimuth)
            rotation.extend((np.sin(angle), np.cos(angle)))
        self.rotation = tuple(rotation)

    def metadata(self, key, source):
        return {
            "id":              key,
            "title":           self.title,
            "source":          source.name,
            "provenance":      self.origin,
            "units":           "m/s",
            "bounds":          self.bounds,
            "width":           len(self.x),
            "height":          len(self.y),
            "levels":          list(SUPPORTED_HEIGHTS),
            "defaultHeight":   DEFAULT_HEIGHT,
            "verticalDatum":   self.datum,
            "heightReference": "above model ground",
            "simulationTime":  self.time,
            "simulation":      self.simulation,
            "terrainSource":   self.terrain_source,
            "sourceCrs":       self.crs.to_string(),
            "fieldUrl":        "/api/wind/field",
            "layout": {
                "components":  ["uEast", "vNorth", "wUp", "modelElevation"],
                "dtype":       "float32",
                "byteOrder":   "little",
                "rowOrder":    "south-to-north",
                "coordinates": "grid-point centres; bounds are endpoint centres",
                "missing":     "All four components are NaN outside valid model data.",
            },
        }

    def field(self, height):
        source = vertical_slice(self.z, self.terrain, self.u, self.v, self.w, height)
        source[..., 0], source[..., 1] = rotate_grid_vectors(source[..., 0], source[..., 1], *self.rotation)
        interpolate = RegularGridInterpolator((self.y, self.x), source, bounds_error=False, fill_value=np.nan)
        result      = interpolate(self.samples)
        result[~np.isfinite(result).all(axis=-1)] = np.nan
        return np.asarray(result, dtype="<f4")


def _atomic_write(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".building-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class WindCache:
    def __init__(self, source, cache_root=None):
        self.source     = Path(source)
        self.cache_root = Path(cache_root) if cache_root is not None else DEFAULT_CACHE_ROOT
        self.lock       = threading.RLock()
        self.key        = None
        self.cache_key  = None
        self.prepared   = None

    def available(self):
        try:
            return self.source.is_file()
        except OSError:
            return False

    def _load(self):
        try:
            source   = self.source.resolve()
            stat     = source.stat()
            identity = (CACHE_VERSION, str(source), stat.st_mtime_ns, stat.st_ctime_ns,
                        stat.st_size, stat.st_ino, pyproj.__version__, pyproj.proj_version_str)
            key      = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
            if key != self.key:
                prepared = PreparedWind(source)
                # Include CRS in the persisted cache identity. Source
                # replacement also invalidates the in-memory prepared geometry.
                cache_key      = hashlib.sha256(f"{key}:{prepared.crs.to_wkt()}".encode()).hexdigest()[:24]
                self.prepared  = prepared
                self.key       = key
                self.cache_key = cache_key
            return self.prepared, self.cache_key
        except OSError:
            raise WindError("Wind source unavailable. Set WIND_FILE to a compatible local NetCDF file.") from None

    def metadata(self):
        with self.lock:
            prepared, key = self._load()
            return prepared.metadata(key, self.source)

    def field(self, height, expected_id=None):
        if height not in SUPPORTED_HEIGHTS:
            raise WindError(f"Unsupported wind height. Choose one of {list(SUPPORTED_HEIGHTS)} metres above model ground.")
        with self.lock:
            prepared, key = self._load()
            if expected_id is not None and expected_id != key:
                raise WindVersionError("Wind source changed. Refresh wind metadata before requesting a field.")
            path          = self.cache_root / f"{key}-{int(height)}m.f32"
            try:
                expected_size = len(prepared.x) * len(prepared.y) * 4 * 4
                if not path.is_file() or path.stat().st_size != expected_size:
                    self.cache_root.mkdir(parents=True, exist_ok=True)
                    _atomic_write(path, prepared.field(height).tobytes(order="C"))
                    metadata_path = self.cache_root / f"{key}.json"
                    _atomic_write(metadata_path, json.dumps(prepared.metadata(key, self.source), indent=2).encode())
                return path, f'"{key}-{int(height)}m"'
            except OSError:
                raise WindError("Wind cache unavailable. Check the local cache folder is writable.") from None
