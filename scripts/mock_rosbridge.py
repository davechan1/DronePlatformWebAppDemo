#!/usr/bin/env python3
"""Local, read-only Rosbridge JSON fixture; never connects to ROS or AirSim."""

import argparse
import asyncio
import contextlib
import json
import math
import signal
import time

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed


def stamp(now):
    nanoseconds = int(now * 1_000_000_000)
    return {"sec": nanoseconds // 1_000_000_000, "nanosec": nanoseconds % 1_000_000_000}


def quaternion(roll, pitch, yaw):
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return {
        "x": sr * cp * cy - cr * sp * sy,
        "y": cr * sp * cy + sr * cp * sy,
        "z": cr * cp * sy - sr * sp * cy,
        "w": cr * cp * cy + sr * sp * sy,
    }


def body_velocity(vector, q):
    """Inverse quaternion rotation: ENU velocity into the body FLU frame."""
    x, y, z = -q["x"], -q["y"], -q["z"]
    w       = q["w"]
    vx, vy, vz = vector
    tx, ty, tz = 2 * (y * vz - z * vy), 2 * (z * vx - x * vz), 2 * (x * vy - y * vx)
    return {
        "x": vx + w * tx + y * tz - z * ty,
        "y": vy + w * ty + z * tx - x * tz,
        "z": vz + w * tz + x * ty - y * tx,
    }


def fixture_messages(elapsed, exercise_lifecycle=False):
    now        = time.time()
    timestamp  = stamp(now)
    gps_stamp  = stamp(3600 + elapsed)
    generation = 1 + int(elapsed // 40) if exercise_lifecycle else 1
    cycle      = elapsed % 40
    messages   = []
    vehicles   = []

    for index in range(2):
        name    = f"QA_Drone{index + 1}"
        removed = exercise_lifecycle and index == 1 and 24 <= cycle < 30
        stale   = exercise_lifecycle and index == 1 and 16 <= cycle < 22
        if removed:
            continue

        namespace = f"/fleet/{name}"
        header    = {"stamp": timestamp, "frame_id": f"{name}/odom"}
        phase     = elapsed * 0.025 + index * math.pi
        radius    = 350 + index * 150
        position  = {
            "x": radius * math.cos(phase),
            "y": radius * math.sin(phase),
            "z": 220 + index * 100 + 12 * math.sin(elapsed * 0.08),
        }
        roll         = 0.12 * math.sin(elapsed * 0.3)
        yaw          = phase + math.pi / 2
        enu_attitude = quaternion(roll, 0.08, yaw)
        # Publish the wrapped Cesium/Unreal convention: a +90-degree world yaw
        # is the inverse of the browser's correction. Body FLU twist is unchanged.
        attitude     = quaternion(roll, 0.08, yaw + math.pi / 2)
        velocity     = body_velocity((
            -radius * 0.025 * math.sin(phase),
            radius * 0.025 * math.cos(phase),
            0.96 * math.cos(elapsed * 0.08),
        ), enu_attitude)

        vehicles.append({
            "name":          name,
            "ros_namespace": namespace,
            "vehicle_type":  "MOCK_FIXTURE",
            "generation":    generation,
            "available":     not stale,
            "allow_control": False,
            "map_valid":     False,
            "capabilities":  ["state", "odom"],
            "error":         "Fixture stale interval" if stale else "",
        })
        messages.append((f"{namespace}/state", {
            "header":                 header,
            "source_timestamp_ns":    int(now * 1_000_000_000),
            "received_at":            timestamp,
            "vehicle_name":           name,
            "generation":             generation,
            "valid":                  not stale,
            "age_s":                  4.0 if stale else 0.01,
            "landed_state":           0 if stale else 2,
            "touchdown_confirmed":    False,
            "height_reference_valid": not stale,
            "height_above_takeoff_m":  position["z"],
            "api_control":            False,
            "arm_intent_known":       False,
            "arm_intent":             False,
            "controller_id":          "",
            "control_mode":           "stale" if stale else "observing",
            "error":                  "Fixture stale interval" if stale else "",
        }))
        if stale:
            continue

        messages.append((f"{namespace}/odom", {
            "header":         header,
            "child_frame_id": f"{name}/base_link",
            "pose": {
                "pose":       {"position": position, "orientation": attitude},
                "covariance": [1e6 if row == col else 0 for row in range(6) for col in range(6)],
            },
            "twist": {
                "twist": {
                    "linear":  velocity,
                    "angular": {"x": 0.0, "y": 0.0, "z": 0.025},
                },
                "covariance": [1e6 if row == col else 0 for row in range(6) for col in range(6)],
            },
        }))
        # Analytic fixture coordinates are generated directly in degrees. The browser
        # must consume these values unchanged, independently of odometry and TF.
        # Simulated GPS time deliberately differs from the fleet receive-time clock.
        messages.append((f"/fleet/{name}/gps/fix", {
            "header":                   {"stamp": gps_stamp, "frame_id": ""},
            "status":                   {"status": -2 if index else 0, "service": 0},
            "latitude":                 22.29 + index * 0.0027 + (0.00315 + index * 0.00135) * math.sin(phase),
            "longitude":                114.17 + index * 0.0078 + (0.00340 + index * 0.00145) * math.cos(phase),
            "altitude":                 220 + index * 100 + 12 * math.sin(elapsed * 0.08),
            "position_covariance":      [0.0] * 9,
            "position_covariance_type": 0,
        }))

    messages.insert(0, ("/fleet/registry", {
        "discovery_stamp": timestamp,
        "bridge_session":  f"mock-fixture-{generation}",
        "vehicles":        vehicles,
        "error":           "",
    }))
    return messages


async def run(args):
    started = time.monotonic()
    stopped = asyncio.Event()
    loop    = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)

    async def client(socket):
        subscriptions = {}

        async def emit():
            while True:
                messages = fixture_messages(time.monotonic() - started, args.exercise_lifecycle)
                for topic, message in messages:
                    if topic in subscriptions:
                        await socket.send(json.dumps({"op": "publish", "topic": topic, "msg": message}))
                await asyncio.sleep(0.1)

        sender = asyncio.create_task(emit())
        try:
            async for raw in socket:
                try:
                    message = json.loads(raw)
                    if not isinstance(message, dict):
                        raise ValueError("Expected a JSON object")
                    op    = message.get("op")
                    topic = message.get("topic")
                    if not isinstance(topic, str):
                        raise ValueError("A topic string is required")
                    if op == "subscribe":
                        subscriptions.setdefault(topic, set()).add(message.get("id", ""))
                    elif op == "unsubscribe":
                        if "id" in message and topic in subscriptions:
                            subscriptions[topic].discard(message["id"])
                            if not subscriptions[topic]:
                                subscriptions.pop(topic)
                        else:
                            subscriptions.pop(topic, None)
                    else:
                        raise ValueError("This fixture accepts subscribe/unsubscribe only")
                except (ValueError, TypeError) as error:
                    await socket.send(json.dumps({"op": "status", "level": "error", "msg": str(error)}))
        except ConnectionClosed:
            pass
        finally:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, ConnectionClosed):
                await sender

    async with serve(client, args.host, args.port, max_size=64 * 1024):
        print(f"MOCK fixture only: ws://{args.host}:{args.port}", flush=True)
        print("GPS topic template: /fleet/{vehicle}/gps/fix; direct coordinates near Hong Kong harbour.", flush=True)
        print("No ROS or AirSim connection. Stop with Ctrl+C.", flush=True)
        await stopped.wait()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9091)
    parser.add_argument("--exercise-lifecycle", action="store_true",
                        help="Cycle Drone2 stale (16–22 s), removed (24–30 s), and session reset (40 s).")
    arguments = parser.parse_args()
    asyncio.run(run(arguments))
