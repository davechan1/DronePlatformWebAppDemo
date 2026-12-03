import math
from dataclasses import replace
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.app import create_app
from backend.settings import Settings
from backend.telemetry import AirSimAdapter, DemoAdapter, TelemetryHub


@pytest.fixture
def site(tmp_path):
    tiles    = tmp_path / "tiles"
    frontend = tmp_path / "frontend"
    tiles.mkdir()
    frontend.mkdir()
    (tiles / "tileset.json").write_text('{"asset":{"version":"1.1"},"root":{}}')
    (tiles / "nested").mkdir()
    (tiles / "nested" / "map.glb").write_bytes(b"glTF" + bytes(range(128)))
    (frontend / "index.html").write_text("<h1>Demo dashboard</h1>")
    settings = Settings(tiles_root=tiles, frontend_root=frontend)
    return settings, tmp_path


def test_config_health_and_frontend(site):
    settings, _ = site
    with TestClient(create_app(settings)) as client:
        config = client.get("/api/config").json()
        assert config["mode"] == "demo"
        assert config["telemetryHz"] == 5
        assert config["tiles"]["available"] is True
        assert config["tiles"]["tilesetUrl"] == "/tiles/tileset.json"
        assert config["error"] is None
        assert client.get("/api/health").json()["status"] == "ok"
        assert "Demo dashboard" in client.get("/").text


def test_large_tiles_support_ranges_head_and_cache(site):
    settings, _ = site
    with TestClient(create_app(settings)) as client:
        response = client.get("/tiles/nested/map.glb", headers={"Range": "bytes=4-11"})
        assert response.status_code == 206
        assert response.content == bytes(range(8))
        assert response.headers["content-range"] == "bytes 4-11/132"
        assert response.headers["content-type"] == "model/gltf-binary"
        assert response.headers["accept-ranges"] == "bytes"
        assert "max-age" in response.headers["cache-control"]

        full   = client.get("/tiles/nested/map.glb")
        cached = client.get("/tiles/nested/map.glb", headers={"If-None-Match": full.headers["etag"]})
        assert cached.status_code == 304
        assert not cached.content
        head = client.head("/tiles/nested/map.glb")
        assert head.status_code == 200
        assert head.headers["content-length"] == "132"
        assert not head.content
        assert client.get("/tiles/nested/map.glb", headers={"Range": "bytes=999-1000"}).status_code == 416


def test_tile_traversal_and_symlink_escape_are_rejected(site):
    settings, tmp_path = site
    secret             = tmp_path / "secret.txt"
    secret.write_text("private")
    (settings.tiles_root / "escape.txt").symlink_to(secret)
    with TestClient(create_app(settings)) as client:
        for url in ("/tiles/%2e%2e%2fsecret.txt", "/tiles/escape.txt", "/tiles/%2Fetc%2Fpasswd", "/tiles/missing.glb"):
            response = client.get(url)
            assert response.status_code == 404
            assert "private" not in response.text


def test_missing_dataset_keeps_demo_and_api_available(site):
    settings, tmp_path = site
    missing_settings   = Settings(tiles_root=tmp_path / "unmounted", frontend_root=settings.frontend_root)
    with TestClient(create_app(missing_settings)) as client:
        config = client.get("/api/config").json()
        assert config["tiles"]["available"] is False
        assert "TILES_ROOT" in config["error"]
        assert client.get("/api/health").json()["status"] == "degraded"
        assert client.get("/tiles/tileset.json").status_code == 404
        assert client.get("/").status_code == 200


def test_websocket_demo_contract_and_shared_subscription(site):
    settings, _ = site
    app         = create_app(settings)
    with TestClient(app) as client:
        with client.websocket_connect("/ws/telemetry") as first:
            initial = first.receive_json()
            assert initial["type"] == "telemetry"
            assert initial["mode"] == "demo"
            assert initial["timestamp"].endswith("Z")
            assert initial["error"] is None
            assert len(initial["drones"]) == 4
            for drone in initial["drones"]:
                assert set(drone) == {"id", "name", "longitude", "latitude", "altitude", "speed", "heading", "status", "color", "roll", "pitch", "velocity"}
                assert set(drone["velocity"]) == {"east", "north", "up"}
                assert abs(math.hypot(drone["velocity"]["east"], drone["velocity"]["north"]) - drone["speed"]) <= 0.05
                assert 114 < drone["longitude"] < 115
                assert 22 < drone["latitude"] < 23
                assert all(math.isfinite(drone[key]) for key in ("altitude", "speed", "heading"))
                assert drone["status"] == "Flying"
            with client.websocket_connect("/ws/telemetry") as second:
                assert second.receive_json()["mode"] == "demo"
                assert client.get("/api/health").json()["subscribers"] == 2
            updated = first.receive_json()
            assert updated["timestamp"] != initial["timestamp"]


def test_latest_only_queue_does_not_accumulate_stale_frames():
    import asyncio

    async def exercise():
        hub   = TelemetryHub("demo", 5, DemoAdapter())
        queue = hub.subscribe()
        await hub.poll()
        await hub.poll()
        assert queue.qsize() == 1
        assert queue.get_nowait() is hub.last_message
        hub.unsubscribe(queue)
        await hub.stop()

    asyncio.run(exercise())


def test_failed_telemetry_stays_live_mode_without_fake_drones(site):
    class FailedAdapter:
        def sample(self):
            raise ConnectionError("simulator offline")

    settings, _   = site
    live_settings = Settings(tiles_root=settings.tiles_root, frontend_root=settings.frontend_root, telemetry_mode="airsim")
    with TestClient(create_app(live_settings, FailedAdapter())) as client:
        with client.websocket_connect("/ws/telemetry") as websocket:
            message = websocket.receive_json()
            assert message["mode"] == "airsim"
            assert message["drones"] == []
            assert "simulator offline" in message["error"]
            assert client.get("/api/health").json()["status"] == "degraded"


def test_airsim_isolates_one_failed_vehicle_and_maps_live_state(site):
    class FakeClient:
        def listVehicles(self):
            return ["Broken", "Flying"]

        def getMultirotorState(self, vehicle_name):
            if vehicle_name == "Broken":
                raise ConnectionError("vehicle unavailable")
            return SimpleNamespace(
                gps_location         = SimpleNamespace(longitude=114.17, latitude=22.29, altitude=240),
                kinematics_estimated = SimpleNamespace(
                    linear_velocity = SimpleNamespace(x_val=3, y_val=4, z_val=12),
                    orientation     = SimpleNamespace(x_val=0, y_val=0, z_val=math.sqrt(0.5), w_val=math.sqrt(0.5)),
                ),
                landed_state = 1,
            )

    settings, _    = site
    adapter        = AirSimAdapter(settings)
    adapter.airsim = SimpleNamespace()
    adapter.client = FakeClient()
    drones, error  = adapter.sample()
    assert len(drones) == 1
    assert drones[0]["name"] == "Flying"
    # The UI reports ground speed: a vertical climb must not increase it.
    assert drones[0]["speed"] == 5
    assert drones[0]["heading"] == pytest.approx(90)
    assert "Broken" in error


@pytest.fixture
def ros_environment(monkeypatch):
    monkeypatch.setenv("TELEMETRY_MODE", "demo")
    for name in ("ROSBRIDGE_URL", "ROS_ORIGIN_LATITUDE", "ROS_ORIGIN_LONGITUDE",
                 "ROS_ORIGIN_ALTITUDE", "ROS_ALTITUDE_OFFSET"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_ros_config_contains_only_connection_url(site, ros_environment):
    settings, _ = site
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/config").json()["rosbridge"] == {"url": ""}


def test_ros_config_ignores_legacy_origin_and_height_correction(site, ros_environment):
    ros_environment.setenv("ROSBRIDGE_URL", "ws://192.168.1.20:9090")
    ros_environment.setenv("ROS_ORIGIN_LATITUDE", "legacy-unused-value")
    ros_environment.setenv("ROS_ORIGIN_LONGITUDE", "114.1732")
    ros_environment.setenv("ROS_ORIGIN_ALTITUDE", "42.5")
    ros_environment.setenv("ROS_ALTITUDE_OFFSET", "nan")
    configured  = Settings.from_env()
    settings, _ = site
    configured  = replace(configured, tiles_root=settings.tiles_root, frontend_root=settings.frontend_root)
    assert not hasattr(configured, "ros_origin")
    assert not hasattr(configured, "ros_altitude_offset")
    with TestClient(create_app(configured)) as client:
        assert client.get("/api/config").json()["rosbridge"] == {
            "url": "ws://192.168.1.20:9090",
        }


def test_demo_source_remains_available_when_primary_airsim_is_offline(site):
    class FailedAdapter:
        def sample(self):
            raise ConnectionError("simulator offline")

    settings, _ = site
    configured  = replace(settings, telemetry_mode="airsim")
    with TestClient(create_app(configured, FailedAdapter())) as client:
        with client.websocket_connect("/ws/telemetry") as live:
            failed = live.receive_json()
            assert failed["mode"] == "airsim"
            assert failed["drones"] == []
            assert "simulator offline" in failed["error"]
            with client.websocket_connect("/ws/telemetry?mode=demo") as demo:
                simulated = demo.receive_json()
                assert simulated["mode"] == "demo"
                assert simulated["error"] is None
                assert len(simulated["drones"]) == 4
                assert all(drone["id"].startswith("demo-") for drone in simulated["drones"])
                # Selecting demo in another browser cannot replace the live source.
                assert live.receive_json()["mode"] == "airsim"


@pytest.mark.parametrize("requested", ["airsim", "rosbridge", "invalid"])
def test_websocket_rejects_unavailable_server_sources(site, requested):
    settings, _ = site
    with TestClient(create_app(settings)) as client:
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(f"/ws/telemetry?mode={requested}"):
                pytest.fail("The unsupported server source must be rejected before acceptance.")
        assert closed.value.code == 1008
