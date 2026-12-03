"""One fleet poller shared by all browsers, with latest-only delivery."""

import asyncio
import importlib
import math
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import datetime, timezone


DRONE_COLORS = ("#51d6be", "#f2b866", "#82aaff", "#e895d0")


class DemoAdapter:
    """Deterministic illustrative flight paths, unrelated to live AirSim."""

    def __init__(self):
        self.started = time.monotonic()

    def sample(self):
        elapsed = time.monotonic() - self.started
        drones  = []
        for index in range(4):
            angle      = elapsed * (0.025 + index * 0.004) + index * math.pi / 2
            radius_lon = 0.010 + index * 0.002
            radius_lat = 0.004 + index * 0.0008
            longitude  = 114.166 + math.cos(angle) * radius_lon
            latitude   = 22.291 + math.sin(angle) * radius_lat
            east       = -math.sin(angle) * radius_lon * 103_000
            north      = math.cos(angle) * radius_lat * 111_000
            rate       = 0.025 + index * 0.004
            speed      = math.hypot(east, north) * rate
            heading    = math.degrees(math.atan2(east, north)) % 360
            drones.append({
                "id":        f"demo-{index + 1:02d}",
                "name":      f"Demo Drone {index + 1:02d}",
                "longitude": round(longitude, 7),
                "latitude":  round(latitude, 7),
                "altitude":  round(220 + index * 35 + 12 * math.sin(angle * 1.3), 1),
                "speed":     round(speed, 1),
                "heading":   round(heading, 1),
                "roll":      0.0,
                "pitch":     0.0,
                "velocity":  {"east": east * rate, "north": north * rate,
                              "up": 12 * 1.3 * math.cos(angle * 1.3) * rate},
                "status":    "Flying",
                "color":     DRONE_COLORS[index],
            })
        return drones, None


class AirSimAdapter:
    """Read-only AirSim RPC adapter. Its client is used by exactly one worker."""

    def __init__(self, settings):
        self.settings = settings
        self.client   = None
        self.airsim   = None

    def sample(self):
        if self.airsim is None:
            try:
                self.airsim = importlib.import_module("airsim")
            except ImportError:
                return [], "AirSim Python client is missing. Install it in this environment to use live mode."

        try:
            if self.client is None:
                self.client = self.airsim.MultirotorClient(
                    ip            = self.settings.airsim_host,
                    port          = self.settings.airsim_port,
                    timeout_value = self.settings.airsim_timeout,
                )
            vehicle_names = self.client.listVehicles()
        except Exception as exc:
            self.client = None
            return [], f"Cannot reach AirSim at {self.settings.airsim_host}:{self.settings.airsim_port}: {exc}"

        drones = []
        errors = []
        for index, vehicle_name in enumerate(vehicle_names):
            try:
                state       = self.client.getMultirotorState(vehicle_name=vehicle_name)
                gps         = state.gps_location
                velocity    = state.kinematics_estimated.linear_velocity
                orientation = state.kinematics_estimated.orientation
                longitude   = float(gps.longitude)
                latitude    = float(gps.latitude)
                altitude    = float(gps.altitude)
                speed       = math.hypot(velocity.x_val, velocity.y_val)
                yaw         = math.atan2(
                    2 * (orientation.w_val * orientation.z_val + orientation.x_val * orientation.y_val),
                    1 - 2 * (orientation.y_val ** 2 + orientation.z_val ** 2),
                )
                heading = math.degrees(yaw) % 360
                values  = (longitude, latitude, altitude, speed, heading)
                if not all(math.isfinite(value) for value in values):
                    raise ValueError("non-finite flight state")
                if not (-180 <= longitude <= 180 and -90 <= latitude <= 90):
                    raise ValueError("GPS location outside valid longitude/latitude bounds")
                drones.append({
                    "id":        vehicle_name,
                    "name":      vehicle_name,
                    "longitude": longitude,
                    "latitude":  latitude,
                    "altitude":  altitude,
                    "speed":     speed,
                    "heading":   heading,
                    "status":    "Landed" if state.landed_state == 0 else "Flying",
                    "color":     DRONE_COLORS[index % len(DRONE_COLORS)],
                })
            except Exception as exc:
                errors.append(f"{vehicle_name}: {exc}")

        if not vehicle_names:
            errors.append("AirSim returned no vehicles. Check its multirotor configuration.")
        return drones, "; ".join(errors) or None


class TelemetryHub:
    def __init__(self, mode, hz, adapter):
        self.mode         = mode
        self.hz           = hz
        self.adapter      = adapter
        self.subscribers  = set()
        self.executor     = ThreadPoolExecutor(max_workers=1, thread_name_prefix="airsim-rpc")
        self.task         = None
        self.last_message = self.message([], "Waiting for the first telemetry sample.")

    def message(self, drones, error):
        return {
            "type":      "telemetry",
            "mode":      self.mode,
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "drones":    drones,
            "error":     error,
        }

    async def start(self):
        await self.poll()
        self.task = asyncio.create_task(self.run(), name="fleet-telemetry")

    async def stop(self):
        if self.task is not None:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        self.executor.shutdown(wait=False, cancel_futures=True)

    async def poll(self):
        try:
            loop          = asyncio.get_running_loop()
            drones, error = await loop.run_in_executor(self.executor, self.adapter.sample)
        except Exception as exc:
            drones = []
            error  = f"Telemetry read failed: {exc}"
        self.last_message = self.message(drones, error)
        for queue in tuple(self.subscribers):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(self.last_message)

    async def run(self):
        while True:
            await asyncio.sleep(1 / self.hz)
            await self.poll()

    def subscribe(self):
        queue = asyncio.Queue(maxsize=1)
        self.subscribers.add(queue)
        queue.put_nowait(self.last_message)
        return queue

    def unsubscribe(self, queue):
        self.subscribers.discard(queue)
