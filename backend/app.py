"""LAN demo: HTTP 3D Tiles, read-only drone telemetry, and browser assets."""

import asyncio
import mimetypes
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from starlette.responses import FileResponse
from starlette.staticfiles import NotModifiedResponse, StaticFiles

from backend.overview import LightCache, OverviewCache, OverviewError
from backend.settings import Settings
from backend.telemetry import AirSimAdapter, DemoAdapter, TelemetryHub
from backend.wind import SUPPORTED_HEIGHTS, WindCache, WindError, WindVersionError


TILE_MIME_TYPES = {
    ".json": "application/json",
    ".glb":  "model/gltf-binary",
    ".gltf": "model/gltf+json",
    ".b3dm": "application/octet-stream",
    ".i3dm": "application/octet-stream",
    ".pnts": "application/octet-stream",
    ".cmpt": "application/octet-stream",
}


def tile_status(settings):
    try:
        available = (settings.tiles_root / "tileset.json").is_file()
    except OSError:
        available = False
    error = None if available else "Map unavailable. Mount the dataset share or set TILES_ROOT to its local folder."
    return available, error


def tile_file(root, requested_path):
    """Resolve traversal and symlinks before returning a read-only file handle path."""
    try:
        root = root.resolve()
        path = (root / requested_path).resolve()
        path.relative_to(root)
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Tile file not found.")
        return path, path.stat()
    except (ValueError, OSError, RuntimeError):
        raise HTTPException(status_code=404, detail="Tile file not found.") from None


def create_app(settings=None, adapter=None):
    settings = settings or Settings.from_env()
    adapter  = adapter or (AirSimAdapter(settings) if settings.telemetry_mode == "airsim" else DemoAdapter())
    hub      = TelemetryHub(settings.telemetry_mode, settings.telemetry_hz, adapter)
    demo_hub = hub if settings.telemetry_mode == "demo" else TelemetryHub("demo", settings.telemetry_hz, DemoAdapter())

    @asynccontextmanager
    async def lifespan(app):
        await hub.start()
        if demo_hub is not hub:
            await demo_hub.start()
        try:
            yield
        finally:
            await hub.stop()
            if demo_hub is not hub:
                await demo_hub.stop()

    app                = FastAPI(title="Harbour Flight · LAN demo", lifespan=lifespan)
    app.state.settings = settings
    app.state.hub      = hub
    cache_checker      = StaticFiles()
    overview_cache     = OverviewCache(settings.tiles_root)
    overview_lock      = asyncio.Lock()
    light_cache        = LightCache(settings.tiles_root)
    light_lock         = asyncio.Lock()
    wind_cache         = WindCache(settings.wind_file, settings.wind_cache_root)
    app.state.wind     = wind_cache

    @app.get("/api/config")
    async def config():
        available, error = await asyncio.to_thread(tile_status, settings)
        wind_available   = await asyncio.to_thread(wind_cache.available)
        return {
            "mode":        settings.telemetry_mode,
            "telemetryHz": settings.telemetry_hz,
            "rosbridge": {
                "url": settings.rosbridge_url,
            },
            "tiles": {
                "available":   available,
                "tilesetUrl":  "/tiles/tileset.json",
                "overviewUrl": "/api/tilesets/overview.json",
                "lightUrl":    "/api/tilesets/light.json",
                "name":        "CesiumNonTexturedBlueSea",
                "sections":    3439,
                "totalBytes":  27192175147,
            },
            "camera": {
                "longitude": 114.17,
                "latitude":  22.29,
                "height":    6000,
            },
            "wind": {
                "available":   wind_available,
                "metadataUrl": "/api/wind/metadata",
            },
            "error": error,
        }

    @app.get("/api/health")
    async def health():
        available, map_error = await asyncio.to_thread(tile_status, settings)
        telemetry_error      = hub.last_message["error"]
        return {
            "status":         "ok" if available and not telemetry_error else "degraded",
            "mode":           settings.telemetry_mode,
            "tilesReady":     available,
            "mapError":       map_error,
            "telemetryHz":    settings.telemetry_hz,
            "telemetryError": telemetry_error,
            "lastSample":     hub.last_message["timestamp"],
            "drones":         len(hub.last_message["drones"]),
            "subscribers":    len(hub.subscribers),
        }

    async def index_response(request, cache, lock):
        try:
            async with lock:
                plain, zipped = await asyncio.to_thread(cache.get)
        except OverviewError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        encodings = {
            part.split(";", 1)[0].strip().lower(): part.partition(";")[2].replace(" ", "").lower()
            for part in request.headers.get("accept-encoding", "").split(",")
        }
        quality = encodings.get("gzip", encodings.get("*", "q=0"))
        try:
            use_gzip = float(quality.removeprefix("q=") or "1") > 0
        except ValueError:
            use_gzip = False
        headers = {"Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
        if use_gzip:
            headers["Content-Encoding"] = "gzip"
        path     = zipped if use_gzip else plain
        metadata = await asyncio.to_thread(path.stat)
        response = FileResponse(path, stat_result=metadata, media_type="application/json", headers=headers)
        if cache_checker.is_not_modified(response.headers, request.headers):
            return NotModifiedResponse(response.headers)
        return response

    @app.api_route("/api/tilesets/overview.json", methods=["GET", "HEAD"])
    async def overview(request: Request):
        return await index_response(request, overview_cache, overview_lock)

    @app.api_route("/api/tilesets/light.json", methods=["GET", "HEAD"])
    async def light(request: Request):
        return await index_response(request, light_cache, light_lock)

    @app.get("/api/wind/metadata")
    async def wind_metadata():
        try:
            return await asyncio.to_thread(wind_cache.metadata)
        except WindError as error:
            raise HTTPException(status_code=503, detail=str(error)) from None

    @app.api_route("/api/wind/field", methods=["GET", "HEAD"])
    async def wind_field(request: Request, height: int = 100, dataset_id: str | None = Query(default=None, alias="id")):
        if height not in SUPPORTED_HEIGHTS:
            raise HTTPException(status_code=400, detail=f"Wind height must be one of {list(SUPPORTED_HEIGHTS)} metres AGL.")
        try:
            path, etag = await asyncio.to_thread(wind_cache.field, height, dataset_id)
            metadata   = await asyncio.to_thread(path.stat)
        except WindVersionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except (WindError, OSError) as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        headers  = {"Cache-Control": "no-cache", "ETag": etag, "X-Content-Type-Options": "nosniff"}
        response = FileResponse(path, stat_result=metadata, media_type="application/octet-stream", headers=headers)
        if cache_checker.is_not_modified(response.headers, request.headers):
            return NotModifiedResponse(response.headers)
        return response

    @app.api_route("/tiles/{requested_path:path}", methods=["GET", "HEAD"])
    async def tiles(requested_path: str, request: Request):
        path, metadata = await asyncio.to_thread(tile_file, settings.tiles_root, requested_path)
        media_type     = TILE_MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
        response       = FileResponse(
            path,
            stat_result = metadata,
            media_type  = media_type or "application/octet-stream",
            headers     = {"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"},
        )
        if cache_checker.is_not_modified(response.headers, request.headers):
            return NotModifiedResponse(response.headers)
        return response

    @app.websocket("/ws/telemetry")
    async def telemetry(websocket: WebSocket):
        requested = websocket.query_params.get("mode")
        if requested not in (None, "demo", settings.telemetry_mode):
            await websocket.close(code=1008, reason="Unsupported telemetry source.")
            return
        await websocket.accept()
        active_hub = demo_hub if requested == "demo" else hub
        queue      = active_hub.subscribe()
        try:
            while True:
                await websocket.send_json(await queue.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            active_hub.unsubscribe(queue)

    app.mount("/", StaticFiles(directory=settings.frontend_root, html=True, check_dir=False), name="frontend")
    return app


app = create_app()
