# Harbour Flight — LAN drone dashboard demo

**Harbour Flight is a web monitoring platform for drones running in Unreal Engine with AirSim / Cosys-AirSim.** It displays each drone's live GPS position, orientation, velocity and flight metadata on an interactive 3D map of Hong Kong using the **CesiumNonTexturedBlueSea** dataset.

Designed for local-network use, the dashboard supports read-only ROS telemetry through Rosbridge, a built-in simulated fleet, vehicle selection and following, adaptive map detail, and an animated synthetic wind overlay. You can switch between live ROS drones and the demo fleet in the browser.

## Libraries and technologies

| Technology | Role |
| --- | --- |
| **CesiumJS** | 3D globe, streamed 3D Tiles, drone visualization and GPU wind rendering. |
| **JavaScript, HTML and CSS** | Browser interface and modular telemetry/wind code; native WebSocket connections. |
| **Python, FastAPI, Starlette and Uvicorn** | Backend HTTP APIs, local tile/asset hosting, cached wind fields and demo telemetry WebSockets. |
| **ROS 2 and Rosbridge** | Connect the AirSim fleet's GPS, odometry and metadata topics to the browser. |
| **NumPy, SciPy and pyproj** | Wind simulation and processing, NetCDF input/output, interpolation and geographic coordinate/vector transforms. |
| **Pillow** | Offline preparation of regional imagery and terrain data. |

Unreal Engine and AirSim run on the simulator machine. The web app uses JavaScript and Python; **no custom C++ or WebAssembly is required**. Python dependencies are pinned in [requirements.txt](requirements.txt), and CesiumJS is bundled locally.

## Screenshots

**Drone monitoring:** live ROS fleet positions and orientation over Hong Kong's 3D buildings, with the selected drone's altitude, heading, velocity and attitude.

![Harbour Flight showing four AirSim drones and the selected drone's telemetry over Hong Kong](docs/drone-monitoring.png)

**Regional wind view:** greater Hong Kong terrain with animated synthetic wind trails, wind-layer controls and live drone telemetry.

![Harbour Flight showing the synthetic wind overlay across greater Hong Kong alongside drone telemetry](docs/regional-wind.png)

## Architecture

```mermaid
flowchart LR
  Unreal[Unreal + Cosys-AirSim] -->|Existing RPC bridge| ROS[ROS drone_wrapper]
  ROS -->|Registry, state and odom| Rosbridge[Rosbridge on Ubuntu]
  Unreal -->|Published fleet GPS: NavSatFix| Rosbridge
  Rosbridge -->|Read-only subscriptions over WebSocket| Browser[JavaScript / CesiumJS dashboard]
  Backend[Python / FastAPI] -->|Demo telemetry WebSocket| Browser
  Tiles[CesiumNonTexturedBlueSea folder] -->|HTTP: requested tiles only| Backend
  Backend -->|HTML, JavaScript, Cesium assets, 3D Tiles| Browser
```

The demo starts with **generated telemetry**, so it works without running Unreal. The drone panel switches between **Simulation · demo drones** and **ROS · Rosbridge** without restarting the web server. Live ROS failures are shown as connection/stale errors; they do not silently substitute simulated drones. A legacy direct AirSim RPC adapter remains available separately.

## Structure

```text
frontend/                    Browser UI, Cesium map, drone cards and trails
  background/                Downloaded regional imagery, bounds and source credits
  vendor/cesium/              Generated local CesiumJS 1.147.0 dependency
backend/                     FastAPI app, settings and telemetry adapters
data/wind/                   Primary NetCDF wind volumes and provenance
frontend/wind/               Wind controller, numerical helpers and rendering
frontend/telemetry/          Rosbridge GPS client, attitude math and source switching
tests/                       Backend checks
scripts/setup.sh             Create a virtual environment and install dependencies
scripts/run.sh               Start the LAN server
scripts/run_rosbridge.sh     Start Rosbridge using the current ROS message overlay
scripts/mock_rosbridge.py    Read-only local WebSocket fixture for browser checks
scripts/vendor_cesium.py      Fetch and verify the pinned Cesium browser build
scripts/download_background.py Download and prepare the local aerial background
scripts/prepare_wind_terrain.py Prepare regional terrain and ellipsoid heights
scripts/generate_demo_wind.py Generate a seeded synthetic regional VTK wind volume
scripts/convert_wind.py       Convert structured VTK wind volumes to CF NetCDF
deploy/nginx.conf.example     Optional static tile server and reverse proxy
.env.example                 Dataset, AirSim endpoint and browser ROS defaults
requirements.txt             Pinned Python dependencies
```

The dataset stays outside this repository. Serving it does not copy it into the application.

## Start the demo

Use Python 3.10–3.12 with `venv` support (tested with Python 3.12). Initial setup needs internet access for Python packages and Cesium; the running demo uses local assets and no Cesium ion token or online basemap.

```bash
./scripts/setup.sh
# Check TILES_ROOT in .env, then:
./scripts/run.sh
```

Open [http://localhost:8000](http://localhost:8000). From another machine on your LAN, open `http://<server-LAN-IP>:8000`. Allow inbound TCP port 8000 through the server firewall if needed. This demo is intended for a trusted LAN and has no login.

`run.sh` prefers `.venv/bin/python` and otherwise uses `python3`. Set `PYTHON` to select an interpreter explicitly; it must have the dependencies from `requirements.txt`. `HOST` and `PORT` are shell environment options:

```bash
HOST=127.0.0.1 PORT=8000 ./scripts/run.sh
```

The script passes `.env` to Uvicorn's dotenv loader; it never evaluates the file as shell code. Existing environment variables take precedence. The direct equivalent is:

```bash
.venv/bin/python -m uvicorn backend.app:app --host 0.0.0.0 --port 8000 --env-file .env
```

The Cesium installer downloads the pinned npm archive, checks its published SHA-512 integrity, extracts only the browser build plus available license/attribution files, and records its source. To install just these assets in an existing Python environment:

```bash
python3 scripts/vendor_cesium.py
```

## Host the map

The supplied `.env.example` uses a generic dataset location. Set `TILES_ROOT` to your local directory or mounted share:

```dotenv
TILES_ROOT="/srv/tiles/CesiumNonTexturedBlueSea"
```

Mount the share on the backend machine before starting. `TILES_ROOT` must contain `tileset.json` and the existing subfolders. A browser cannot use an `smb://` share URL directly; the backend exposes that folder over HTTP at `/tiles/`. Check [the root tileset](http://localhost:8000/tiles/tileset.json) and [server health](http://localhost:8000/api/health).

The measured dataset is **27.19 GB across 19,496 files**, with 3,439 map sections. The server makes all of it available, while Cesium requests only the visible levels of detail. It does not preload 27 GB into the browser. [Cesium's 3D Tiles API](https://cesium.com/learn/cesiumjs/ref-doc/Cesium3DTileset.html) describes this streaming model.

The main performance concern is large individual geometry files: 31 exceed 50 MB and the largest is 164.7 MB. The conversion report also recorded 17 sections with unavailable source geometry; hosting does not repair those gaps. Start with a small flight area and measure frame rate and load time before refining the largest tiles. For sustained use, serve from local SSD storage or a stable system CIFS mount; a per-user GVfs mount depends on that user's session.

### Fast overview and crisp shading

The dashboard starts in **Ultra light · overview only** mode. This layer references only the 3,439 small `overview.glb` files (67.5 MB for the entire dataset, before any HTTP compression), and Cesium still loads only the visible sections. It never requests medium or detailed meshes. A combined, locally cached manifest includes the sheet transforms directly, removing thousands of separate per-sheet JSON requests.

**Light · adaptive detail** includes these same ultra-light overview meshes as the distant level. As you zoom closer, nearby sections refine to their existing medium and detailed geometry; distant sections remain simple. Its combined index includes every level, so zooming does not swap the whole map or fetch a separate manifest for each sheet. **Balanced** and **Detailed** keep the original refinement settings.

Light caps the overview tiles' refinement error at 256 m, preserving their bounds, transforms and finer descendants. This is a relaxed visual quality setting, not a positional accuracy claim. Cesium still decides refinement from projected screen size: the transition depends on distance, viewport size and camera field of view, rather than a fixed camera altitude. Large detailed meshes can still load when you zoom in closely.

The overview uses approximate building silhouettes and coarse terrain. It is intended for flight monitoring and quick navigation; zooming in does not invent missing detail. **Flat faces**, enabled by default, calculates a normal per triangle for crisp walls, roofs and terrain facets. It removes the rounded lighting caused by the source's smoothed corner normals. It does not change geographic coordinates, mesh shapes or drone motion.

The backend builds the overview index once and stores it under `.cache/`, leaving the SMB dataset untouched. To prepare it before opening the dashboard, or rebuild after editing individual sheet manifests:

```bash
python3 scripts/build_overview.py --rebuild
```

Warm the separate Light adaptive index with `python3 scripts/build_overview.py --light`; add `--rebuild` after changing nested source manifests. Ultra-light and Light have separate cache identities. The current Light index is 5.49 MB JSON / 1.38 MB gzip and retains all 12,594 mesh references.

The first build reads the sheet manifests; later loads reuse the generated index. For this dataset the combined index is 3.19 MB, or 963 KB with gzip; the server uses gzip when the browser accepts it. Startup positions the camera directly over the harbour before loading tiles, avoiding requests during an initial globe-wide camera flight. Both side panels are translucent, with the desktop map rendered underneath the left sidebar.

The Python server supports file streaming, byte ranges, ETags, conditional requests and caching. The optional nginx example lets nginx serve tiles and browser assets directly, while proxying `/api/` and `/ws/` to Python. Edit its paths, give nginx read access, and configure the backend's `TILES_ROOT` to the same dataset. No upload or deployment is performed by these scripts.

### Local aerial background

The **Aerial background** switch controls a single, locally hosted image covering 113.72–114.56° E and 22.05–22.67° N: Hong Kong and the surrounding border area. **Hong Kong** fits the camera to this region; **Harbour view** returns to the flight area. The image loads independently of the SMB dataset and remains available when the 3D layer is hidden or its files are unavailable.

The image comes from the [Lands Department Imagery Map API](https://portal.csdi.gov.hk/csdi-webpage/apidoc/ImageryMapAPI). A bounded set of 88 zoom-12 tiles is combined and reprojected from Web Mercator to a north-up geographic image, preserving the map coordinates. The result is **2447 × 1806 pixels and 1.22 MB**. The browser fetches only this local JPEG, with no online map requests or API key. Source notices, ownership, preparation date and image metadata are kept in `frontend/background/`; the map face includes the Lands Department logo and attribution. The official source has visible colour transitions where aerial photography meets satellite imagery.

To restore the bundled background, run:

```bash
python3 scripts/download_background.py
```

The preparation script needs Pillow (the Python image library); it is not required by the running server. It caches source tiles locally and downloads missing tiles at no more than one request per second. This is a regional context image, not a street-resolution map or a terrain elevation model. It is rendered 100 m below the ellipsoid so the supplied terrain and blue sea remain above it; this creates some parallax at oblique viewing angles. GPU texture memory is additional to the dashboard's **tile memory** figure.

Both side panes now use 45% background opacity (55% transparency) and a 3 px blur. Text shadows preserve readability over the map. Browser checks covered the regional view, combined 3D/background display, and independent layer toggles. An offline rebuild reused all cached source images and reproduced the same JPEG hash.

![Regional imagery behind the overview 3D tiles](docs/background-preview.jpg)

## Synthetic Hong Kong wind layer

The default demo now covers **all Hong Kong and the surrounding regional background** with a seeded, **Dryden-inspired** wind profile. The workflow is:

```mermaid
flowchart LR
  DEM[Regional DEM + geoid correction] --> VTK[Synthetic VTK · grid vectors in mph]
  VTK -->|Offline unit normalization| NC[Primary NetCDF · m/s]
  NC -->|HK80 to WGS84 + vector rotation| Cache[Backend cached geographic slices]
  Cache -->|HTTP binary| Wind[JavaScript wind layer]
```

The generated source is `data/wind/hong-kong-demo.vtk` (**27.84 MB**), with a PRJ and checksum-bound JSON provenance. Its converted primary source is `data/wind/hong-kong-demo.nc` (**16.26 MB**). The 349 × 277 grid uses 250 m spacing and eight terrain-following levels: **0, 10, 25, 50, 100, 200, 400 and 800 m AGL**. VTK vectors explicitly use mph; the converter multiplies **all three components by 0.44704** to obtain m/s. Runtime serving reads only NetCDF.

The default profile has **8 m/s mean wind at 10 m AGL, from geographic northeast (45°)**, with a 1/7 power-law height profile and repeatable spatial gusts (seed `20261202`). Its gust spectra use the longitudinal/transverse shapes described in the [official Dryden model documentation](https://www.mathworks.com/help/aeroblks/drydenwindturbulencemodelcontinuous.html), with documented extensions for a regional visualization: crosswind/vertical correlations, a 1 km minimum resolved scale, and a high-frequency taper. This is a **frozen spatial snapshot**, not evolving weather or a validated flight-dynamics turbulence input. Terrain positions the wind layers; it does not create hill acceleration or building wakes.

Ground elevations come from 30 public [Mapzen/AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/). Source EGM96 orthometric heights are converted to WGS84 ellipsoid heights using the explicit EGM96 geoid grid; bathymetry is clamped to sea level before this correction. This gives the wind and Cesium a shared vertical reference. The 250 m terrain sampling remains coarse and can differ from detailed 3D buildings and terrain meshes. Source attribution, tile hashes and geoid provenance are preserved in `data/wind/terrain-hong-kong.json`; all runtime data is local.

The Python backend transforms projected Hong Kong grid positions into WGS84 and rotates grid-relative vectors into geographic east/north. It prepares physical slices at **25, 50, 100, 200 and 400 m above model ground**, masks points outside the source domain and caches results under `.cache/wind/`. Each regional slice is **1,546,768 bytes** before transfer compression: four interleaved little-endian Float32 values per sample (eastward, northward, upward wind, and elevation), with rows south to north. Dataset IDs prevent a source replacement from mixing new vectors with old coordinates.

The structured frontend modules in `frontend/wind/` load wind independently of tiles and drone telemetry. They trace horizontal paths and animate speed-coloured trails on the GPU. Upward velocity remains available in probe readings; particles stay on the selected AGL layer. **SIMULATED · FROZEN SNAPSHOT** labels distinguish this field from live weather. Controls select height, visibility, pause, density, opacity and playback speed; readings always retain physical m/s. **Fit wind area** frames the regional volume. Near views concentrate trails around the camera; distant views show longer trail histories using the same bounded particle budget.

Set `WIND_FILE` in `.env` and restart to choose another compatible NetCDF. The original Kowloon WindNinja volume is not included in this repository. A locally converted copy can use `data/wind/kln-slow.nc`; the original vectors were already m/s and must not be converted as mph. Unknown datums in other datasets stay explicitly unknown. Full schema, model assumptions, parameter controls and the three-step rebuild procedure are documented in [data/wind/README.md](data/wind/README.md).

Inspect `/api/wind/metadata`, then `/api/wind/field?height=100&id=<metadata.id>`. The binary HTTP field is a delivery cache, while NetCDF is the primary scientific archive. Numerical frontend checks run with `node tests/wind_math.mjs` when Node.js is available; Node is not required to serve the app.

Validation: **71 Python tests passed**, covering terrain decoding and geoid sign, seeded spatial/vertical coherence, VTK ordering, units and direction, provenance validation, NetCDF preparation, regional island/mountain coverage, HTTP caching and existing dashboard behavior. JavaScript numerical checks passed. Browser checks verified the harbour and full-region views, height changes including rapid selection, pause/resume, wind visibility and fitted coverage with no console warnings or errors. The harbour view reached the 30 FPS target; the full region with all 3,439 overview meshes loaded ran around 20–22 FPS on this machine, including with wind hidden.

![Synthetic Hong Kong wind flowing over the regional terrain](docs/hong-kong-wind-preview.png)

## Connect live drones through Rosbridge

The preferred live connection uses the existing fleet interface in
`~/nav2_ws/src/airsim_project/drone` for discovery, attitude, velocity and
metadata, plus the published fleet GPS for position. Keep
`TELEMETRY_MODE=demo` in `.env` so the browser can switch between the demo fleet
and ROS. Both streams arrive over Rosbridge; no AirSim Python client is needed
for this path.

The example AirSim endpoint is **127.0.0.1:41451**. Replace `127.0.0.1` with
your simulator's LAN address when it runs on another machine. Rosbridge runs on
the Ubuntu/web server machine, with a browser default of
**ws://the-web-host:9090**. Install its ROS package if needed, then start it in a
separate terminal:

```bash
sudo apt install ros-jazzy-rosbridge-server
./scripts/run_rosbridge.sh
```

The launcher sources Jazzy and `~/nav2_ws/install/setup.bash` so Rosbridge
can deserialize the current `drone_interfaces` messages. It does not start the
wrapper or issue flight commands. Keep the existing wrapper running; if needed,
its launch command is:

```bash
source /opt/ros/jazzy/setup.bash
source "$HOME/nav2_ws/install/setup.bash"
ros2 launch drone_wrapper drone.launch.py host:=127.0.0.1 joystick:=false cameras:=false
```

The supplied GPS publisher topic is `/fleet/Drone1/gps/fix`, carrying
`sensor_msgs/msg/NavSatFix`. The dashboard defaults to
`/fleet/{vehicle}/gps/fix`, substituting each exact registry vehicle name.
Keep that publisher running in the same ROS domain as the fleet interface.
The editable **GPS topic template** supports other publisher namespaces.

In the web app, select **ROS · Rosbridge**, check the WebSocket URL, GPS topic
template and **Orientation frame**, then press **Connect Rosbridge**. The browser
uses received latitude, longitude and altitude directly, with no origin, TF position reconstruction,
height correction or local-position fallback. Previously saved origin settings
are ignored. The server is responsible for correct GPS coordinates. A saved
legacy `/airsim_node/{vehicle}/global_gps` default migrates to the fleet default;
other saved custom templates are preserved. Connection settings, including the
orientation frame, are saved in this browser.

**Cesium Unreal (ESU)** is the default orientation frame for the current AirSim
ROS wrapper. Assuming a fixed Unreal world with X east, Y south and Z up, raw
Unreal vectors map to geographic ENU as `(X, -Y, Z)`. The wrapper already applies
its NED/FRD-to-ROS conversion; the browser applies the remaining **−90° world
yaw** correction to its attitude (equivalent to **+90° compass heading**) and
derived east/north/up velocity together. Roll, pitch, body angular rates and GPS
coordinates remain unchanged. Select **Geographic ENU (already aligned)** if the
server later publishes geographically aligned attitude, avoiding a second
conversion. Old saved settings use the Cesium Unreal default.

Select **Simulation · demo drones** to restore the generated fleet. The selected
drone panel shows GPS position, heading, roll/pitch, speed, geographic velocity
components and ROS metadata. Simulation keeps its existing geographic attitude.
Arming information is labelled as intent; no battery readings are invented.
GPS timestamps need not match the fleet wrapper's local
reception timestamps, and each stream retains its own freshness checks.

An earlier read-only inspection on 2026-12-03 found no live drone or GPS topics.
The fleet GPS topic above was supplied afterward. Browser integration can be
checked with the included mock fixture; published Unreal coordinates still need
a live check. See
[Rosbridge setup, direct GPS and fixture](docs/rosbridge.md) for topic contracts,
unknown GPS fix-status handling and the full procedure.

## Legacy direct AirSim RPC connection

The optional AirSim client is not included in demo setup. Install a Python client compatible with your simulator's AirSim build into the backend environment, following the [official Python API instructions](https://microsoft.github.io/AirSim/apis/#installing-airsim-package). A matching checkout's `PythonClient` can also be used. The client and its RPC dependencies must be tested with your Python version; live AirSim integration has not been verified by this demo.

Then change `.env` and restart the backend:

```dotenv
TELEMETRY_MODE=airsim
AIRSIM_HOST=192.168.1.50
AIRSIM_PORT=41451
AIRSIM_TIMEOUT=3.0
```

Use the simulator machine's LAN IP, enable its AirSim RPC server, and allow access from the backend. The adapter discovers vehicles with `listVehicles()` and reads `getMultirotorState(vehicle_name=...)`, targeting five updates per second. One polling loop serves all browser subscribers, so opening another dashboard does not create another simulator poller. Slow RPC calls reduce the effective update rate. The adapter sends GPS position, speed, heading and landed/flying state; it does not issue flight commands. See [AirSim multi-vehicle APIs](https://microsoft.github.io/AirSim/multi_vehicle/).

Before relying on the overlay, align AirSim's geographic origin with the map and verify its altitude reference. The adapter uses AirSim's reported GPS location; local AirSim coordinates are NED in metres. Compare a known ground location and a known altitude against the tileset to catch offsets. See [AirSim coordinates](https://microsoft.github.io/AirSim/apis/#coordinate-system).

## Endpoints and checks

| Endpoint | Purpose |
|---|---|
| `GET /` | Dashboard and local browser assets |
| `GET /api/config` | Mode, tileset URL, availability and initial camera |
| `GET /api/health` | Map readiness, telemetry errors and subscriber count |
| `GET /api/tilesets/overview.json` | Cached overview-only manifest with sheet transforms included |
| `GET /api/tilesets/light.json` | Cached Light manifest: overview at a distance, finer descendants nearby |
| `GET /api/wind/metadata` | Wind coverage, grid layout, available slice heights and provenance |
| `GET` / `HEAD /api/wind/field?height=100` | Cached geographic wind slice, Float32 binary with conditional HTTP caching |
| `GET` / `HEAD /tiles/{path}` | Read-only map files within `TILES_ROOT` |
| `WS /ws/telemetry` | Latest shared drone snapshot at a target 5 Hz |

Run the backend checks after setup:

```bash
.venv/bin/python -m pytest -q
```

Checks against the original WindNinja volume are optional because its artifacts
are not included. Set `WINDNINJA_TEST_VTK` and `WINDNINJA_TEST_NETCDF` to the paths
of your local copies to enable those checks; the synthetic demo checks run
without them.

Validation after adding Light's distant overview level: **28 backend tests passed**. A cold-cache browser check of regional Light mode requested 3,439 overview meshes and no medium/detail meshes or per-sheet manifests. Zooming into the city then requested medium and detailed geometry from the same Light index. The separate Ultra-light mode remains overview-only. Earlier browser checks also covered flat/smooth shading, mode switching, translucent panes, aerial imagery and live demo telemetry. A representative harbour view in overview mode used about 6 MiB of tile memory; this is one view, not a general performance guarantee.

For a useful browser check, pan and zoom around the flight area, inspect `/tiles/` requests in the browser's Network panel, and confirm that new details load as the view changes. Test several LAN clients together before choosing cache sizes or a tile optimization target.
