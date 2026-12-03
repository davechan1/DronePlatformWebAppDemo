#!/usr/bin/env python3
"""Create a reproducible synthetic Hong Kong wind VTK, ready for convert_wind.py.

This is a coarse, frozen spatial visualization field. Dryden spectral shapes
inspire its gust structure; its crosswind/vertical correlations, resolved scale
floor, and mean shear are explicit demo choices, not a MIL-qualified simulator.
"""

import argparse
import hashlib
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from pyproj import CRS, Geod, Transformer


PROJECT_ROOT = Path(__file__).resolve().parent.parent
MPH_TO_MPS   = 0.44704
MAX_POINTS   = 2_000_000
LEVELS_AGL   = (0.0, 10.0, 25.0, 50.0, 100.0, 200.0, 400.0, 800.0)
MODEL_SOURCE = "https://www.mathworks.com/help/aeroblks/drydenwindturbulencemodelcontinuous.html"


@dataclass(frozen=True)
class Profile:
    seed:                       int   = 20261202
    mean_speed_10m:              float = 8.0
    mean_from_degrees:           float = 45.0
    shear_exponent:              float = 1.0 / 7.0
    turbulence_scale:            float = 1.0
    minimum_scale_cells:         float = 4.0
    vertical_correlation_metres: float = 400.0
    levels:                     tuple = LEVELS_AGL


def read_terrain(path):
    """Read the explicit regional terrain contract without enabling pickle."""
    with np.load(path, allow_pickle=False) as source:
        required = {"x", "y", "terrain", "crs_wkt", "vertical_datum", "source"}
        if not required.issubset(source.files):
            raise ValueError(f"Terrain NPZ needs these arrays: {', '.join(sorted(required))}.")
        result = {name: source[name].copy() for name in required}
        for name in ("crs_wkt", "vertical_datum", "source"):
            result[name] = str(result[name].item())
    x       = np.asarray(result["x"], dtype=np.float64)
    y       = np.asarray(result["y"], dtype=np.float64)
    terrain = np.asarray(result["terrain"], dtype=np.float64)
    if x.ndim != 1 or y.ndim != 1 or min(x.size, y.size) < 2:
        raise ValueError("Terrain x and y must be one-dimensional axes with at least two samples.")
    if terrain.shape != (y.size, x.size) or not np.isfinite(terrain).all():
        raise ValueError("Terrain must be a finite (y, x) elevation array; fill missing DEM cells first.")
    for name, axis in (("x", x), ("y", y)):
        steps = np.diff(axis)
        if not np.isfinite(axis).all() or steps[0] <= 0 or not np.allclose(steps, steps[0], rtol=0, atol=1e-6):
            raise ValueError(f"Terrain {name} coordinates must be regularly spaced and increasing.")
    crs = CRS.from_wkt(result["crs_wkt"])
    if crs.to_epsg() != 2326:
        raise ValueError("This regional generator requires Hong Kong 1980 Grid (EPSG:2326).")
    result.update(x=x, y=y, terrain=terrain)
    return result


def validate_profile(profile, point_count):
    numbers = (profile.mean_speed_10m, profile.mean_from_degrees, profile.shear_exponent,
               profile.turbulence_scale, profile.minimum_scale_cells, profile.vertical_correlation_metres)
    if not all(math.isfinite(value) for value in numbers):
        raise ValueError("Profile parameters must be finite.")
    if (profile.mean_speed_10m <= 0 or profile.shear_exponent <= 0 or profile.turbulence_scale < 0
            or profile.minimum_scale_cells < 2 or profile.vertical_correlation_metres <= 0):
        raise ValueError("Use positive speeds, shear and correlation lengths; turbulence may be zero.")
    heights = np.asarray(profile.levels, dtype=float)
    if (heights.ndim != 1 or heights.size < 2 or heights[0] != 0
            or not np.isfinite(heights).all() or not np.all(np.diff(heights) > 0)):
        raise ValueError("AGL levels must start at ground (0 m), then increase strictly.")
    if point_count * heights.size > MAX_POINTS:
        raise ValueError(f"Limit this demo generator to {MAX_POINTS:,} VTK points.")
    if not isinstance(profile.seed, int) or profile.seed < 0:
        raise ValueError("Seed must be a nonnegative integer.")


def mean_speed(height, profile):
    return profile.mean_speed_10m * (height / 10.0) ** profile.shear_exponent


def dryden_parameters(height, profile, spacing):
    """MIL-F-8785C low-altitude formulas, with explicit regional-demo limits.

    h in the empirical denominators is feet. Below 20 ft and above 1000 ft
    these demo parameters are held at their endpoint values. No high-altitude
    probability table or aircraft angular turbulence is implied.
    """
    h_feet   = np.clip(height, 6.096, 304.8) / 0.3048
    base     = 0.177 + 0.000823 * h_feet
    w20      = mean_speed(6.096, profile)
    sigma_w  = 0.1 * w20 * profile.turbulence_scale
    sigma_uv = sigma_w / base ** 0.4
    lengths  = np.array((h_feet / base ** 1.2, h_feet / base ** 1.2, h_feet)) * 0.3048
    resolved = np.maximum(lengths, spacing * profile.minimum_scale_cells)
    sigmas   = np.array((sigma_uv, sigma_uv, sigma_w)) if height > 0 else np.zeros(3)
    return lengths, resolved, sigmas


def dryden_shape(wavenumber, length, transverse=False):
    """One-dimensional spatial spectrum shape; overall RMS is set separately."""
    squared = (length * wavenumber) ** 2
    if transverse:
        return length * (1.0 + 3.0 * squared) / (1.0 + squared) ** 2
    return 2.0 * length / (1.0 + squared)


def grid_basis(x, y, crs_wkt):
    """Unit projected x/y vectors expressed as true east/north at every point."""
    xx, yy    = np.meshgrid(x, y)
    transform = Transformer.from_crs(CRS.from_wkt(crs_wkt), "EPSG:4326", always_xy=True,
                                     allow_ballpark=False, only_best=True)
    geod      = Geod(ellps="WGS84")

    lon_x0, lat_x0 = transform.transform(xx - 0.5, yy)
    lon_x1, lat_x1 = transform.transform(xx + 0.5, yy)
    lon_y0, lat_y0 = transform.transform(xx, yy - 0.5)
    lon_y1, lat_y1 = transform.transform(xx, yy + 0.5)
    bearing_x     = np.deg2rad(geod.inv(lon_x0, lat_x0, lon_x1, lat_x1)[0])
    bearing_y     = np.deg2rad(geod.inv(lon_y0, lat_y0, lon_y1, lat_y1)[0])
    return np.sin(bearing_x), np.sin(bearing_y), np.cos(bearing_x), np.cos(bearing_y)


def geographic_to_grid(east, north, basis):
    east_x, east_y, north_x, north_y = basis
    determinant = east_x * north_y - east_y * north_x
    if np.any(np.abs(determinant) < 0.99):
        raise ValueError("Projected axes are not an approximately orthogonal local wind basis.")
    u = (north_y * east - east_y * north) / determinant
    v = (east_x * north - north_x * east) / determinant
    return u, v


def _spectral_filter(shape, spacing, direction, length, transverse):
    """Dryden along-wind spectrum times an exponential crosswind covariance.

    The separable crosswind factor is a demo extension; it is not a prescribed
    3D Dryden tensor. Two grid wavelengths are additionally tapered to prevent
    near-Nyquist noise from appearing as checkerboard gusts.
    """
    dx, dy = spacing
    ky, kx = np.meshgrid(2.0 * np.pi * np.fft.fftfreq(shape[0], dy),
                         2.0 * np.pi * np.fft.fftfreq(shape[1], dx), indexing="ij")
    along  = kx * direction[0] + ky * direction[1]
    across = -kx * direction[1] + ky * direction[0]
    power  = dryden_shape(along, length, transverse) / (1.0 + (length * across) ** 2)
    cutoff = np.pi / (2.0 * max(dx, dy))
    power *= np.exp(-((kx ** 2 + ky ** 2) / cutoff ** 2) ** 4)
    power[0, 0] = 0.0
    # Rotated frequencies are ambiguous at Nyquist; zero those lines explicitly
    # so the remaining real filter preserves conjugate symmetry exactly.
    if shape[0] % 2 == 0:
        power[shape[0] // 2, :] = 0.0
    if shape[1] % 2 == 0:
        power[:, shape[1] // 2] = 0.0
    return np.sqrt(power)


def _filtered_layer(noise, response, crop):
    field = np.fft.ifft2(np.fft.fft2(noise) * response).real[crop].copy()
    field -= field.mean()
    rms    = field.std()
    if rms < 1e-12:
        raise ValueError("The terrain grid is too small for the requested turbulence scales.")
    return field / rms


def generate_profile(terrain, profile=Profile()):
    """Return physical model heights and projected U/V/W in metres per second."""
    x       = terrain["x"]
    y       = terrain["y"]
    ground  = terrain["terrain"]
    ny, nx  = ground.shape
    spacing = (float(x[1] - x[0]), float(y[1] - y[0]))
    validate_profile(profile, nx * ny)
    basis        = grid_basis(x, y, terrain["crs_wkt"])
    from_angle   = math.radians(profile.mean_from_degrees)
    east_along   = -math.sin(from_angle)
    north_along  = -math.cos(from_angle)
    east_across  = -north_along
    north_across = east_along
    direction    = geographic_to_grid(east_along, north_along, tuple(value[ny // 2, nx // 2] for value in basis))
    direction    = np.asarray(direction) / np.linalg.norm(direction)

    parameters = [dryden_parameters(height, profile, max(spacing)) for height in profile.levels]
    max_length = max(float(resolved.max()) for _, resolved, _ in parameters)
    padding_x  = max(8, math.ceil(6.0 * max_length / spacing[0]))
    padding_y  = max(8, math.ceil(6.0 * max_length / spacing[1]))
    shape      = (ny + 2 * padding_y, nx + 2 * padding_x)
    crop       = (slice(padding_y, padding_y + ny), slice(padding_x, padding_x + nx))
    rng        = np.random.default_rng(profile.seed)
    latent     = rng.standard_normal((3, *shape))
    vectors    = np.zeros((len(profile.levels), ny, nx, 3), dtype=np.float64)
    z          = ground[None, :, :] + np.asarray(profile.levels)[:, None, None]
    statistics = []
    previous   = 0.0

    for index, (height, (physical, resolved, sigmas)) in enumerate(zip(profile.levels, parameters)):
        correlation = math.exp(-(height - previous) / profile.vertical_correlation_metres)
        if index:
            latent = correlation * latent + math.sqrt(1.0 - correlation ** 2) * rng.standard_normal(latent.shape)
        previous = height
        gusts    = np.zeros((3, ny, nx))
        for component in range(3):
            if sigmas[component] > 0:
                response         = _spectral_filter(shape, spacing, direction, resolved[component], component != 0)
                gusts[component] = _filtered_layer(latent[component], response, crop) * sigmas[component]
        along = mean_speed(height, profile) + gusts[0]
        east  = east_along * along + east_across * gusts[1]
        north = north_along * along + north_across * gusts[1]
        u, v  = geographic_to_grid(east, north, basis)
        vectors[index, ..., 0] = u
        vectors[index, ..., 1] = v
        vectors[index, ..., 2] = gusts[2]
        statistics.append({
            "height_agl_m":         height,
            "mean_speed_m_s":       mean_speed(height, profile),
            "physical_scale_m":     physical.tolist(),
            "resolved_scale_m":     resolved.tolist(),
            "gust_rms_m_s":         sigmas.tolist(),
            "previous_correlation": correlation,
        })
    return z, vectors, statistics


def write_vtk(path, x, y, z, vectors_mps):
    """Legacy binary structured grid, x fastest, XYZ metres, VECTORS mph."""
    nz, ny, nx = z.shape
    count      = nx * ny * nz
    points     = np.empty((*z.shape, 3), dtype=np.float64)

    points[..., 0] = x[None, None, :]
    points[..., 1] = y[None, :, None]
    points[..., 2] = z
    with Path(path).open("wb") as stream:
        stream.write(("# vtk DataFile Version 3.0\n"
                      "Synthetic Hong Kong Dryden-inspired frozen wind; vectors mph; EPSG:2326\n"
                      f"BINARY\nDATASET STRUCTURED_GRID\nDIMENSIONS {nx} {ny} {nz}\n"
                      f"POINTS {count} double\n").encode("ascii"))
        stream.write(points.astype(">f8").tobytes())
        stream.write(f"\nPOINT_DATA {count}\nVECTORS wind_mph float\n".encode("ascii"))
        stream.write((vectors_mps / MPH_TO_MPS).astype(">f4").tobytes())
        stream.write(b"\n")


def create_demo(terrain_path, output, profile=Profile(), *, overwrite=False):
    terrain_path = Path(terrain_path)
    output       = Path(output)
    targets      = (output, output.with_suffix(".prj"), output.with_suffix(".json"))
    if output.suffix.lower() != ".vtk":
        raise ValueError("Output must have the .vtk extension.")
    if any(path.resolve() == terrain_path.resolve() for path in targets):
        raise ValueError("Generated files must not replace the terrain input.")
    if not overwrite and any(path.exists() for path in targets):
        raise FileExistsError("A VTK or sidecar already exists; use --overwrite to replace the generated profile.")
    terrain = read_terrain(terrain_path)
    z, vectors, statistics = generate_profile(terrain, profile)
    output.parent.mkdir(parents=True, exist_ok=True)
    staged = []
    try:
        for path in targets:
            handle, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
            os.close(handle)
            staged.append(Path(temporary))
        write_vtk(staged[0], terrain["x"], terrain["y"], z, vectors)
        with staged[0].open("rb") as stream:
            checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        with terrain_path.open("rb") as stream:
            terrain_checksum = hashlib.file_digest(stream, "sha256").hexdigest()
        metadata = {
            "schema_version":    1,
            "title":             "Hong Kong synthetic wind demo",
            "source_units":      "mph",
            "source_sha256":     checksum,
            "crs":               "EPSG:2326",
            "vector_reference":  "projected_grid",
            "vertical_datum":    terrain["vertical_datum"],
            "terrain_source":    terrain["source"],
            "terrain_file":      terrain_path.name,
            "terrain_sha256":    terrain_checksum,
            "simulation": {
                "kind":                    "synthetic",
                "model":                   "Dryden-inspired spatial turbulence",
                "description":             "Seeded frozen gust field with mean wind shear, following regional DEM heights.",
                "seed":                    profile.seed,
                "meanSpeed10m":            profile.mean_speed_10m,
                "meanWindFromDegrees":     profile.mean_from_degrees % 360.0,
                "temporalMode":            "frozen snapshot",
                "shearExponent":           profile.shear_exponent,
                "turbulenceScale":         profile.turbulence_scale,
                "gridSpacingMetres":       [float(np.diff(terrain["x"])[0]), float(np.diff(terrain["y"])[0])],
                "levelsAglMetres":          list(profile.levels),
                "minimumScaleCells":        profile.minimum_scale_cells,
                "verticalCorrelationMetres": profile.vertical_correlation_metres,
                "spectrumReference":       MODEL_SOURCE,
                "spectrum":                "Dryden longitudinal/transverse shape along mean wind; exponential crosswind covariance.",
                "altitudeParameters":      "MIL-F-8785C low-altitude lengths and RMS; parameter height clamped to 6.096..304.8 m.",
                "resolutionTreatment":     "Scale lengths floored at 4 grid cells by default; high frequencies tapered, not a small-eddy model.",
                "normalization":           "Each cropped gust component is zero mean with prescribed layer RMS; not unresolved-energy preserving.",
                "spatialCoherence":        "Shared latent noise across layers with exp(-deltaHeight / verticalCorrelationMetres) correlation.",
                "boundaryTreatment":       "FFT domain padded by six maximum scale lengths on every side, then cropped; no regional wraparound.",
                "surfaceTreatment":        "Zero velocity at the ground layer; power-law mean above ground; turbulence axes are geographic horizontal/up.",
                "limitations":             ["Synthetic visualization, not a forecast or validated flight-dynamics input.",
                                            "Terrain only positions the AGL layers; no terrain acceleration, obstacle wake or CFD boundary conditions.",
                                            "Not a full 3D Dryden tensor, divergence-free field, or MIL-qualified turbulence model.",
                                            "Flow animation moves through one frozen field; no time-varying weather is supplied."],
                "layerStatistics":          statistics,
            },
        }
        staged[1].write_text(terrain["crs_wkt"] + "\n", encoding="utf-8")
        staged[2].write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        # Commit complete individual files only. The checksum lets the importer
        # reject a stale sidecar if a process is interrupted between replacements.
        for temporary, target in zip(staged, targets):
            os.replace(temporary, target)
    finally:
        for temporary in staged:
            temporary.unlink(missing_ok=True)
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terrain", type=Path, default=PROJECT_ROOT / "data/wind/terrain-hong-kong.npz")
    parser.add_argument("--output", type=Path, default=PROJECT_ROOT / "data/wind/hong-kong-demo.vtk")
    parser.add_argument("--seed", type=int, default=Profile.seed)
    parser.add_argument("--speed-10m", type=float, default=Profile.mean_speed_10m, help="Mean speed at 10 m AGL, m/s.")
    parser.add_argument("--from-degrees", type=float, default=Profile.mean_from_degrees, help="Meteorological direction FROM true north.")
    parser.add_argument("--turbulence-scale", type=float, default=Profile.turbulence_scale)
    parser.add_argument("--overwrite", action="store_true")
    args    = parser.parse_args()
    profile = Profile(seed=args.seed, mean_speed_10m=args.speed_10m,
                      mean_from_degrees=args.from_degrees, turbulence_scale=args.turbulence_scale)
    try:
        metadata = create_demo(args.terrain, args.output, profile, overwrite=args.overwrite)
    except (ValueError, OSError) as error:
        parser.exit(2, f"Profile generation failed: {error}\n")
    print(f"Created {args.output} ({args.output.stat().st_size:,} bytes), VTK vectors in mph.")
    print(f"Created {args.output.with_suffix('.prj')} and {args.output.with_suffix('.json')}.")
    print(f"Frozen synthetic snapshot, seed {profile.seed}; source SHA256 {metadata['source_sha256']}.")


if __name__ == "__main__":
    main()
