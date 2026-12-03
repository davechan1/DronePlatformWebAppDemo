#!/usr/bin/env bash
# Start only the ROS WebSocket server; use the existing drone wrapper separately.
set -eo pipefail

ros_setup="${ROS_SETUP_FILE:-/opt/ros/jazzy/setup.bash}"
drone_setup="${DRONE_ROS_SETUP:-$HOME/nav2_ws/install/setup.bash}"
bridge_address="${ROSBRIDGE_ADDRESS:-0.0.0.0}"
bridge_port="${ROSBRIDGE_PORT:-9090}"

if [[ ! "$bridge_port" =~ ^[0-9]+$ ]] || (( 10#$bridge_port < 1 || 10#$bridge_port > 65535 )); then
  printf 'ROSBRIDGE_PORT must be an integer from 1 to 65535.\n' >&2
  exit 1
fi

for setup_file in "$ros_setup" "$drone_setup"; do
  if [[ ! -r "$setup_file" ]]; then
    printf 'ROS setup file is missing: %s\nSet ROS_SETUP_FILE / DRONE_ROS_SETUP to the correct workspace.\n' "$setup_file" >&2
    exit 1
  fi
  # ROS setup scripts expect unset environment variables to be allowed.
  source "$setup_file"
done

if ! ros2 pkg prefix rosbridge_server >/dev/null 2>&1; then
  printf 'Rosbridge is not installed in this ROS environment.\nInstall it with: sudo apt install ros-jazzy-rosbridge-server\n' >&2
  exit 1
fi

# The old nested drone/install overlay has outdated State messages.
if ! /usr/bin/python3 - <<'PY'
from drone_interfaces.msg import Registry, State

required = {"height_reference_valid", "height_above_takeoff_m", "touchdown_confirmed"}
missing  = required.difference(State.get_fields_and_field_types())
if missing:
    raise SystemExit("Outdated drone_interfaces overlay; missing State fields: " + ", ".join(sorted(missing)))
PY
then
  printf 'Build/source the current drone_interfaces in your ROS workspace, then retry.\n' >&2
  exit 1
fi

printf 'Starting Rosbridge on %s:%s using drone_interfaces from %s\n' \
  "$bridge_address" "$bridge_port" "$(ros2 pkg prefix drone_interfaces)"
exec ros2 launch rosbridge_server rosbridge_websocket_launch.xml \
  "address:=$bridge_address" "port:=$bridge_port" "$@"
