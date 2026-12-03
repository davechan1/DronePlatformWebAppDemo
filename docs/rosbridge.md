# Live drones through Rosbridge

The dashboard keeps its built-in **Simulation** fleet and adds a **Rosbridge**
source. Select the source in the drone panel. Simulation works without ROS;
switching sources clears the previous source's map markers and trails.

Live geographic position now comes directly from an AirSim ROS
`sensor_msgs/msg/NavSatFix` message. The browser copies its latitude, longitude
and altitude unchanged. It does not calculate GPS from odometry, use a map-to-odom
transform, or apply an origin or height correction. AirSim/server-side changes
to the published coordinates therefore appear directly on the map.

```text
Cosys-AirSim → existing drone_wrapper → registry, state and odometry ─┐
Cosys-AirSim → GPS publisher → /fleet/V/gps/fix (NavSatFix) ───────────┤
                                                                  ↓
                                                     Rosbridge → browser
```

The existing custom drone wrapper supplies fleet discovery, attitude, velocity
and metadata. Geographic position comes from the separate `NavSatFix` topic.
The supplied publisher topic is `/fleet/Drone1/gps/fix`; the dashboard defaults
to `/fleet/{vehicle}/gps/fix` for the discovered vehicles. This topic naming is
user-confirmed; live publisher verification remains pending.
The dashboard's **GPS topic template** setting supports other namespaces.

The browser only subscribes. It does not acquire control, arm, take off, publish
velocity commands, or call flight services. The web backend continues serving
the map, wind and simulated fleet.

## Start the connection

1. Install the ROS 2 Jazzy WebSocket server if it is not already installed:

   ```bash
   sudo apt install ros-jazzy-rosbridge-server
   ```

2. Keep Unreal and the existing drone wrapper running. If the wrapper is not
   running, its telemetry stack can be started in a separate terminal:

   ```bash
   source /opt/ros/jazzy/setup.bash
   source "$HOME/nav2_ws/install/setup.bash"
   ros2 launch drone_wrapper drone.launch.py host:=127.0.0.1 \
     joystick:=false cameras:=false
   ```

   This example uses `127.0.0.1:41451` for a simulator on the same machine.
   Replace `127.0.0.1` with your simulator's LAN address for a remote simulator.
   Use the already-running wrapper when one exists; a second instance would
   duplicate fleet topics. Keep the publisher for `/fleet/{vehicle}/gps/fix`
   running in the same ROS domain.
   Its launch command depends on the server/wrapper deployment.

3. From this web app directory, start Rosbridge:

   ```bash
   ./scripts/run_rosbridge.sh
   ```

   The launcher sources Jazzy and `~/nav2_ws/install/setup.bash`, checks
   the custom message definitions, then starts port 9090. It starts no drone
   wrapper or simulator. The old overlay at
   `src/airsim_project/drone/install` has an older `State` definition; use the main
   workspace overlay above.

   Optional environment variables:

   ```bash
   ROSBRIDGE_ADDRESS=0.0.0.0 ROSBRIDGE_PORT=9090 ./scripts/run_rosbridge.sh
   ```

   `ROS_SETUP_FILE` and `DRONE_ROS_SETUP` can select other setup files. Keep
   Rosbridge in the same ROS domain as both publishers. Extra launcher arguments
   are forwarded to `ros2 launch`.

4. Start the web app with `./scripts/run.sh`. Choose **ROS · Rosbridge**, check
   the WebSocket URL, **GPS topic template** and **Orientation frame**, then press
   **Connect Rosbridge**.

   The default URL uses the web page's hostname and port 9090. This is the Ubuntu
   ROS host, not the Windows AirSim RPC port 41451. A page served over HTTPS
   requires a `wss://` endpoint configured for TLS.

   The default GPS template is `/fleet/{vehicle}/gps/fix`.
   `{vehicle}` is replaced by each exact, case-sensitive registry name. For
   example, `Drone1` subscribes to `/fleet/Drone1/gps/fix`. Change the template
   when using a publisher with different topic naming.

   Leave **Orientation frame** at **Cesium Unreal (ESU)** for the current AirSim
   ROS wrapper. Select **Geographic ENU (already aligned)** only when the publisher
   already aligns attitude to geographic east/north/up, including after a future
   server-side correction. This avoids applying the conversion twice.

Keep `TELEMETRY_MODE=demo` in `.env` so the generated fleet remains available
alongside the browser's ROS source. Connection settings are saved in this
browser; saved URL, custom template and frame settings take precedence over
server defaults.
A saved legacy `/airsim_node/{vehicle}/global_gps` default migrates to the fleet
default. Other saved custom templates are preserved. Old origin and
height-correction values are no longer used. Saved settings without an orientation
frame, or with an unrecognized frame, default to **Cesium Unreal (ESU)**.
Selecting **Simulation · demo drones** restores the generated drones and closes
the Rosbridge connection.

The connection form folds away after Connect; open **Connection settings** to
edit it. The map uses a forward arrow, wing bar and blue up stem to show attitude.
Marker size is schematic. The panel shows heading, roll, nose-up pitch, 3D speed,
east/north/up velocity in m/s and received GPS altitude. Expand **ROS metadata**
for connection and controller details. The demo supports 100 discovered vehicles
per browser and warns if the registry is larger.

## GPS, orientation and freshness

`NavSatFix` specifies latitude/longitude in degrees and altitude in metres above
the WGS84 ellipsoid. These received values go straight to Cesium. The publisher
is responsible for correct coordinates and altitude datum. No local fallback
position is synthesized if GPS is missing, invalid or stale.

Explicit `STATUS_NO_FIX` (`-1`) is rejected. Finite coordinates with
`STATUS_UNKNOWN` (`-2`) remain usable but are labelled as unreported fix status:
current Jazzy message definitions default to `-2`, while the standard Cosys
`global_gps` helper leaves that field unset. Unknown covariance is not displayed
as zero measurement uncertainty. An empty GPS `header.frame_id` is allowed;
latitude/longitude do not require a TF frame lookup.

The fleet odometry quaternion maps body **forward/left/up** into the wrapper's
ROS world frame. For the current Cesium Unreal setup, assume a fixed
**east/south/up** world: Unreal X points east, Y south and Z up. A raw Unreal vector therefore maps
to geographic ENU as `(X, -Y, Z)`. This raw-vector reflection is not applied
directly to the ROS quaternion: the wrapper has already converted AirSim's
NED world and FRD body conventions into its ROS world and FLU body conventions.

With **Cesium Unreal (ESU)** selected, the remaining correction is a **−90°
rotation about world up**, applied before the received body-to-world quaternion.
This adds **90° to compass heading**. The corrected quaternion supplies the
rendered attitude and rotates body linear velocity into geographic east/north/up,
so both agree. Roll, pitch, speed magnitude and body FLU angular rates are
unchanged. The conversion assumes a pure, fixed ESU world; it does not infer
additional georeference rotations or moving local frames.

**Geographic ENU (already aligned)** passes the received quaternion through
normalization without the world rotation. Use it when the publisher already
produces a geographic body-FLU-to-ENU attitude, including after a server-side
fix. The frame setting affects only live ROS attitude and derived velocity;
simulation is unchanged, and GPS latitude/longitude/altitude remain untouched.
Odometry position is not used for geographic placement.
The registry's `map_valid` flag and `/tf` are not required for GPS placement.

GPS uses its own source timestamp, which need not match the fleet wrapper's
local reception timestamps for state and odometry. Their clocks are not assumed
to match. Each stream is checked for freshness independently; duplicate source
timestamps do not refresh stale GPS.
State validity and reported sample age still apply. Session/generation changes
clear old vehicle samples, and disconnecting clears live markers.

The wrapper's `height_above_takeoff_m` remains separate relative metadata. It is
displacement above the first valid position after connection, assumed to start
on the ground, and is not terrain clearance or GPS altitude. Arming fields
describe acknowledged **arm intent**, not a measured armed state. State supplies
no battery percentage or GPS position.

## Subscription contract

`V` is the exact registry vehicle name; its advertised `ros_namespace` selects
the state and odometry topics.

| Topic | ROS message | Use |
| --- | --- | --- |
| `/fleet/registry` | `drone_interfaces/msg/Registry` | Names, namespaces, session, generation and availability |
| `/fleet/V/state` | `drone_interfaces/msg/State` | Freshness, landed state, control metadata and relative height |
| `/fleet/V/odom` | `nav_msgs/msg/Odometry` | Body FLU attitude in the selected world frame, plus body FLU velocity |
| `/fleet/V/gps/fix` (configurable) | `sensor_msgs/msg/NavSatFix` | Direct latitude, longitude and altitude |

Registry QoS is reliable/transient-local, depth 1. Fleet state and odometry use
best-effort/volatile sensor-data QoS. For GPS, the browser requests a best-effort,
volatile subscription, compatible with reliable or best-effort publishers. The
supplied fleet GPS publisher's QoS has not been verified. The browser does not
subscribe to TF.

Existing fleet and message contracts were inspected in the following files;
the supplied fleet GPS topic naming was not verified in this source inspection:

- `~/nav2_ws/src/airsim_project/drone/docs/INTERFACES.md`
- `~/nav2_ws/src/airsim_project/drone/drone_wrapper/src/wrapper_node.cpp`
- `~/nav2_ws/src/airsim_project/drone/drone_wrapper/include/drone_wrapper/core.hpp`
- `/opt/ros/jazzy/share/sensor_msgs/msg/NavSatFix.msg`
- `/opt/ros/jazzy/share/sensor_msgs/msg/NavSatStatus.msg`

Upstream references: [Cosys ROS2 topic documentation](https://cosys-lab.github.io/Cosys-AirSim/ros2/),
[Cosys GPS publisher source](https://github.com/Cosys-Lab/Cosys-AirSim/blob/main/ros2/src/airsim_ros_pkgs/src/airsim_ros_wrapper.cpp),
[Rosbridge protocol](https://github.com/RobotWebTools/rosbridge_suite/blob/ros2/ROSBRIDGE_PROTOCOL.md),
and [Rosbridge 2.7.1 subscription QoS implementation](https://github.com/RobotWebTools/rosbridge_suite/blob/2.7.1/rosbridge_library/src/rosbridge_library/internal/subscribers.py).

## Read-only checks

Local orientation and subscription regression checks (Node.js):

```bash
node tests/telemetry_math.mjs
node tests/telemetry_frames.mjs
node tests/rosbridge_client.mjs
```

The frame checks cover all four headings, mixed roll/pitch, world-frame rotation
order, ENU bypass and speed/vertical-velocity preservation. The browser mock check
verified both drones, frame-setting persistence and the simulation toggle.
This validates the app conversion; the actual simulator still requires a live
comparison using the confirmed fixed ESU world axes.

After sourcing Jazzy and the main workspace overlay:

```bash
ros2 topic list -t
ros2 topic echo /fleet/registry --once --qos-reliability reliable --qos-durability transient_local
ros2 topic echo /fleet/Drone1/odom --once --qos-reliability best_effort
ros2 topic echo /fleet/Drone1/state --once --qos-reliability best_effort
ros2 topic echo /fleet/Drone1/gps/fix --once --qos-reliability best_effort
```

Replace `Drone1` with a registry name and use your actual GPS topic. If no fleet
appears, check the registry, custom message overlay and ROS domain. If fleet
metadata arrives but no marker appears, check that a fresh `NavSatFix` exists at
the configured topic with valid coordinates, altitude and fix status. Changing
an origin or map TF in the browser is no longer part of setup.

At an earlier read-only inspection on 2026-12-03, the local ROS graph contained only
`/parameter_events` and `/rosout`; no live GPS publisher was available to verify.
The `/fleet/Drone1/gps/fix` topic was supplied afterward. The browser fixture
checks the subscription path, while published simulator coordinates still need
a live check against a known map location.

## Browser fixture without ROS

The optional fixture exercises direct GPS subscriptions without connecting to
ROS or AirSim:

```bash
.venv/bin/python scripts/mock_rosbridge.py
```

Connect to `ws://127.0.0.1:9091` and keep the default GPS topic template and
**Cesium Unreal (ESU)** orientation frame. The fixture publishes attitude in the
same wrapper world convention, exercising the browser's geographic correction.
No origin or altitude adjustment is needed. `QA_Drone1` and `QA_Drone2`, identified as
`MOCK_FIXTURE`, publish analytic geographic circles near Hong Kong harbour with
independent GPS and fleet timestamp domains. Their registry has `map_valid=false`
and the fixture publishes no TF, deliberately checking that neither is needed.
The second drone uses unreported fix status (`-2`). These are generated QA
coordinates, not real AirSim readings.

![Direct-GPS dashboard checked with the local test fleet](gps-preview.png)

Add `--exercise-lifecycle` to cycle the second vehicle through stale state at
16–22 seconds and registry removal at 24–30 seconds, then change session and
generation every 40 seconds. Stop with Ctrl+C. The fixture accepts only
subscribe/unsubscribe messages and does not replace live DDS/Rosbridge testing.
