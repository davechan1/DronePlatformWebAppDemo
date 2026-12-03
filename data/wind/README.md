# Wind data

The default primary source is **`hong-kong-demo.nc`**, generated through the requested procedure: **synthetic VTK → NetCDF → backend geographic preparation → frontend visualization**. The server reads NetCDF only. The source VTK, its PRJ and JSON provenance remain alongside it for inspection in ParaView or another VTK reader.

## Regional synthetic profile

| Property | Demo value |
|---|---|
| Horizontal coordinates | Hong Kong 1980 Grid, EPSG:2326; X=easting, Y=northing |
| Grid | 349 columns × 277 rows; 250 m spacing |
| Projected extent | E789000–876000 m, N790000–859000 m |
| Geographic coverage | Approximately 113.717–114.563° E, 22.047–22.671° N |
| AGL levels | 0, 10, 25, 50, 100, 200, 400, 800 m |
| Samples | 773,384 |
| Mean wind | 8 m/s at 10 m, from true northeast (45°); toward southwest |
| Height shear | U(h) = 8 × (h / 10)^(1/7), with zero ground velocity |
| Seed | 20261202 |
| VTK units | mph, explicitly written by the generator |
| NetCDF units | m/s, after multiplying U, V and W by 0.44704 |
| Vertical datum | WGS84 ellipsoid, after explicit EGM96 geoid conversion |
| Time | Frozen spatial realization; no simulation timestamp invented |

The generator shapes seeded random noise with the longitudinal and transverse **Dryden spatial spectral forms**. The low-altitude parameter formulas use feet as required by the empirical terms; parameter height is held at 6.096 m below that level and at 304.8 m above it. These equations are documented in [MathWorks' Dryden model reference](https://www.mathworks.com/help/aeroblks/drydenwindturbulencemodelcontinuous.html).

A 250 m regional grid cannot resolve low-altitude aircraft-scale turbulence. This demo therefore floors correlation lengths at **four cells (1 km)**, tapers high spatial frequencies, extends the along-wind spectrum with an exponential crosswind covariance, and correlates successive heights using `exp(-Δh / 400 m)`. Each cropped gust component is normalized to the prescribed layer RMS; unresolved energy is not preserved. The FFT domain is padded by six maximum scale lengths on all sides before cropping, so opposite regional edges are not wrapped together in the renderer. Exact layer parameters are in `hong-kong-demo.json` and embedded in NetCDF.

This is a visualization profile, **not a full three-dimensional Dryden tensor, a divergence-free CFD solution, a weather forecast, or a qualified aircraft turbulence model**. Ground elevations only position the AGL layers: no hill acceleration, building wakes or terrain-flow boundary conditions are solved. The browser animates horizontal motion through fixed wind values. W is stored, converted and served, and appears in hover readings; it does not advect particles out of the selected slice.

## Terrain provenance

`terrain-hong-kong.npz` contains the reusable regular projected elevation grid. Thirty public zoom-11 Terrarium DEM tiles from [Mapzen/AWS Open Data](https://registry.opendata.aws/terrain-tiles/) are bilinearly sampled to 250 m. [Tilezen's attribution](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) credits USGS SRTM/GMTED2010 and NOAA/NESDIS/NCEI ETOPO1; source details and tile hashes are in `terrain-hong-kong.json`.

Source heights are EGM96 orthometric. Bathymetry is clamped to zero orthometric height, then **h = H + N** converts ground and sea to WGS84 ellipsoid heights using the required `/usr/share/proj/egm96_15.gtx` grid and an explicit [PROJ vertical grid shift](https://proj.org/en/stable/operations/transformations/vgridshift.html). A missing grid fails clearly; no zero-correction fallback is used. Negative ellipsoid sea heights are valid. Geoid checksum and correction ranges are recorded in the terrain manifest. The coarse DEM is not expected to match individual buildings or fine mesh features.

## Rebuild the regional demo

Run from the project directory after `./scripts/setup.sh`. Existing artifacts are already included; normal startup needs no downloads or regeneration.

```bash
# 1. Prepare real regional ground elevations (cached public tiles; network on first run).
# Pillow is included in requirements.txt. Supply --geoid-grid PATH on another machine.
.venv/bin/python scripts/prepare_wind_terrain.py --overwrite

# 2. Generate the VTK FIRST, with .prj and checksum-bound .json sidecars.
.venv/bin/python scripts/generate_demo_wind.py --overwrite

# 3. Convert that VTK to the primary NetCDF file.
.venv/bin/python scripts/convert_wind.py data/wind/hong-kong-demo.vtk \
  --crs data/wind/hong-kong-demo.prj \
  --source-units mph \
  --metadata-json data/wind/hong-kong-demo.json \
  --title 'Hong Kong synthetic wind demo' \
  --units-evidence 'generate_demo_wind.py explicitly writes mph vectors; checksum-bound sidecar records units.' \
  --output data/wind/hong-kong-demo.nc \
  --overwrite
```

To change the profile, add `--seed 123`, `--speed-10m 12`, `--from-degrees 90`, or `--turbulence-scale 0.5` to the generator command, then repeat conversion. `--turbulence-scale 0` gives the pure mean height profile. The direction is **wind FROM true north**, clockwise, in degrees. The sidecar binds its units, vector frame, CRS and provenance to the VTK SHA-256; the converter rejects a mismatched sidecar. It propagates the known vertical datum to the NetCDF terrain and elevation variables. Optional import metadata does not change the original converter's unknown-datum behavior for other sources.

Default configuration is `WIND_FILE="data/wind/hong-kong-demo.nc"`. An existing `.env` pointing to another file continues to override the default. After changing `WIND_FILE`, restart the backend. Replacing the configured NetCDF invalidates prepared slice caches automatically.

## Original Kowloon WindNinja dataset

The original Kowloon WindNinja artifacts are not included in this repository.
The regional synthetic demo is the default. If you have the original VTK volume
and its PRJ, you can convert them to a local `kln-slow.nc` using the command below.
The server reads NetCDF; it does not read VTK, ASC or EXR at runtime.

The original validation volume had these properties:

- 20 terrain-following levels, 131 rows and 151 columns: 395,620 samples.
- Projected Hong Kong 1980 Grid coordinates, with the source PRJ embedded.
- U/V/W velocities in metres per second, including vertical motion.
- Original model elevations and the first-level surface, in metres.
- No spatial resampling, no missing vectors, and no invented simulation time.
- 8,077,936 bytes in NetCDF3 64-bit-offset format, with CF-1.10 metadata.

## Units and vertical reference

The VTK wind vectors already use **m/s**, although the companion speed ASC/TIFF
uses mph. The local WindNinja source passes internal `u/v/w` directly to `volVTK`
in `src/ninja/ninja.cpp`; `src/ninja/volVTK.cpp` writes those values unchanged.
`src/ninja/ninjaUnits.cpp` defines the internal velocity base as m/s. The output
speed-unit conversion applies to the separate surface speed grid.

Consequently, this import correctly uses a conversion factor of **1**. Applying
the ASC mph conversion to this VTK would make its wind too slow. The converter
also accepts `--source-units mph` for other VTK files whose actual vector units
are mph, applying **0.44704** to all three components. It never guesses units
from a filename or a neighbouring file. The choice and supporting evidence are
recorded in the NetCDF metadata.

The source does not declare its vertical datum. `z` retains the original model
elevations with `vertical_datum="unknown"`; these values are not labelled as
WGS84 ellipsoid height or mean-sea-level altitude. `terrain` is the lowest model
level. The backend can calculate height above that model surface as
`z - terrain`, but cannot infer a missing geoid/vertical-datum transformation.
For a different solver, confirm that its lowest level represents the ground.

## Rebuild this dataset

From the project directory, after running `scripts/setup.sh`, replace the
example source paths with your own WindNinja VTK and PRJ files:

```bash
.venv/bin/python scripts/convert_wind.py \
  /path/to/windninja/source.vtk \
  --crs /path/to/windninja/source.prj \
  --source-units m/s \
  --output data/wind/kln-slow.nc \
  --units-evidence 'WindNinja volVTK writes internal U/V/W in m/s unchanged.' \
  --overwrite
```

The generated `data/wind/kln-slow.nc` remains local and is ignored by Git.
Optional regression checks for the original volume use `WINDNINJA_TEST_VTK` and
`WINDNINJA_TEST_NETCDF` to locate your local VTK and converted NetCDF files;
without these settings, those checks are skipped. They expect the original
validation volume described above, rather than an arbitrary wind field.

The converter supports legacy ASCII or big-endian binary VTK
`STRUCTURED_GRID`, with float/double points and one point-associated `VECTORS`
array. It validates rectilinear X/Y, strictly rising vertical columns and finite
coordinates. At least two samples per axis are required for interpolation.
Descending X/Y axes are reordered together with their data without
changing vector signs. Nonfinite vectors are stored as missing values; an
explicit `--nodata VALUE` also masks solver-specific missing-value sentinels.
It rejects additional arrays and unstructured meshes rather than guessing which
array is the wind. Other mesh types need a solver-specific resampling adapter.

## NetCDF contract for another solver

Use this schema to replace the solver without changing the renderer:

| Variable | Dimensions | Meaning and units |
|---|---|---|
| `x` | `x` | Strictly increasing projected easting, `m` |
| `y` | `y` | Strictly increasing projected northing, `m` |
| `level` | `level` | Bottom-to-top model-level index |
| `z` | `level, y, x` | Physical elevation in the declared model reference, `m` |
| `terrain` | `y, x` | Ground/model-surface elevation in the same reference, `m` |
| `u` | `level, y, x` | Wind along projected easting, `m s-1` |
| `v` | `level, y, x` | Wind along projected northing, `m s-1` |
| `w` | `level, y, x` | Upward wind, `m s-1` |
| `crs` | scalar | CF grid-mapping attributes plus `crs_wkt` and `spatial_ref` |

Each wind variable declares `grid_mapping="crs"`, `coordinates="z y x"`
and a `_FillValue`. Its CF standard name is respectively `grid_eastward_wind`,
`grid_northward_wind` or `upward_air_velocity`. The global attribute
`vector_reference="projected_grid"` explicitly identifies the horizontal vector
basis. The global `vertical_datum` must describe the real source reference or
remain `unknown`. The sample file includes source filename, checksum and unit
provenance. Time is omitted because no simulation timestamp was supplied.

The backend prepares WGS84 positions and rotates grid-relative horizontal
vectors into geographic east/north for browser delivery. Keeping this operation
at the backend means the source NetCDF retains the solver's original grid and
is independent of a particular display projection.

This is a supported CF schema, not a promise that every possible NetCDF file can
be opened without an adapter. The initial reader uses NetCDF3; NetCDF4/HDF5,
staggered velocity grids, arbitrary variable names, unstructured meshes and time
series require an importer that maps them to the contract above.
