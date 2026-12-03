import json
import os

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.overview import LightCache, OverviewCache, OverviewError, build_light, build_overview
from backend.settings import Settings


@pytest.fixture
def source_map(tmp_path):
    root  = tmp_path / "map"
    sheet = root / "Sheet A"
    sheet.mkdir(parents=True)
    matrix = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 100, 200, 300, 1]
    tile   = {
        "boundingVolume": {"sphere": [1, 2, 3, 40]},
        "transform":      matrix,
        "geometricError": 80,
        "refine":         "REPLACE",
        "content":        {"uri": "overview.glb"},
        "children": [{
            "boundingVolume": {"sphere": [1, 2, 3, 40]},
            "geometricError": 16,
            "content":        {"uri": "terrain_medium.glb"},
            "children": [{"geometricError": 0, "content": {"uri": "terrain.glb"}}],
        }],
    }
    document = {
        "asset":          {"version": "1.1", "gltfUpAxis": "Y", "copyright": "Map author"},
        "geometricError": 1000000000,
        "root": {
            "boundingVolume": {"sphere": [100, 200, 300, 1000]},
            "transform":      [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 10, 20, 30, 1],
            "geometricError": 1000000000,
            "refine":         "REPLACE",
            "children": [{
                "boundingVolume": {"sphere": [100, 200, 300, 100]},
                "geometricError": 1000000000,
                "content":        {"uri": "Sheet%20A/tileset.json"},
            }],
        },
    }
    (root / "tileset.json").write_text(json.dumps(document))
    (sheet / "tileset.json").write_text(json.dumps({"asset": {"version": "1.1"}, "root": tile}))
    (sheet / "overview.glb").write_bytes(b"fake-overview")
    return root, document, tile


def test_overview_excludes_heavy_lods_and_preserves_transforms(source_map):
    root, source, sheet = source_map
    before              = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    result              = build_overview(root)
    container           = result["root"]["children"][0]
    leaf                = container["children"][0]
    assert result["asset"] == source["asset"]
    assert result["root"]["transform"] == source["root"]["transform"]
    assert container["boundingVolume"] == source["root"]["children"][0]["boundingVolume"]
    assert leaf["boundingVolume"] == sheet["boundingVolume"]
    assert leaf["transform"] == sheet["transform"]
    assert leaf["refine"] == "REPLACE"
    assert leaf["geometricError"] == 0
    assert leaf["content"]["uri"] == "/tiles/Sheet%20A/overview.glb"
    assert "children" not in leaf
    assert "content" not in container
    assert "terrain" not in json.dumps(result)
    assert "tileset.json" not in json.dumps(result)
    assert before == {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("source_error, light_error", [(80, 80), (4143, 256)])
def test_light_retains_finer_lods_and_caps_only_overview(source_map, source_error, light_error):
    root, source, sheet     = source_map
    sheet["geometricError"] = source_error
    sheet["content"]["boundingVolume"] = {"sphere": [1, 2, 3, 20]}
    sheet["content"]["extras"]         = {"source": "map author"}
    (root / "Sheet A" / "tileset.json").write_text(json.dumps({"asset": {"version": "1.1"}, "root": sheet}))
    before    = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    result    = build_light(root)
    container = result["root"]["children"][0]
    overview  = container["children"][0]
    medium    = overview["children"][0]
    detailed  = medium["children"][0]
    assert result["asset"] == source["asset"]
    assert result["root"]["transform"] == source["root"]["transform"]
    assert result["root"]["geometricError"] == source["root"]["geometricError"]
    assert container["boundingVolume"] == source["root"]["children"][0]["boundingVolume"]
    assert "content" not in container
    assert overview["transform"] == sheet["transform"]
    assert overview["boundingVolume"] == sheet["boundingVolume"]
    assert overview["refine"] == sheet["refine"]
    assert overview["geometricError"] == light_error
    assert overview["content"]["uri"] == "/tiles/Sheet%20A/overview.glb"
    assert overview["content"]["boundingVolume"] == sheet["content"]["boundingVolume"]
    assert overview["content"]["extras"] == sheet["content"]["extras"]
    assert medium["geometricError"] == 16
    assert medium["content"]["uri"] == "/tiles/Sheet%20A/terrain_medium.glb"
    assert detailed["geometricError"] == 0
    assert detailed["content"]["uri"] == "/tiles/Sheet%20A/terrain.glb"
    assert "tileset.json" not in json.dumps(result)
    assert result["extras"]["overviewOnly"] is False
    assert result["extras"]["lightAdaptive"] is True
    assert result["extras"]["overviewErrorLimit"] == 256
    assert before == {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("builder", [build_overview, build_light])
@pytest.mark.parametrize("uri", ["../outside.json", "%2e%2e/outside.json", "/etc/passwd", "https://host/map.json", "file:///etc/passwd", "C:\\map.json"])
def test_indexes_reject_external_or_escaping_references(source_map, uri, builder):
    root, document, _ = source_map
    document["root"]["children"][0]["content"]["uri"] = uri
    (root / "tileset.json").write_text(json.dumps(document))
    with pytest.raises(OverviewError):
        builder(root)


def test_overview_rejects_symlinks_and_reference_cycles(source_map, tmp_path):
    root, document, _ = source_map
    outside           = tmp_path / "outside.json"
    outside.write_text(json.dumps(document))
    (root / "escape.json").symlink_to(outside)
    document["root"]["children"][0]["content"]["uri"] = "escape.json"
    (root / "tileset.json").write_text(json.dumps(document))
    with pytest.raises(OverviewError, match="escapes"):
        build_overview(root)
    document["root"]["children"][0]["content"]["uri"] = "tileset.json"
    (root / "tileset.json").write_text(json.dumps(document))
    with pytest.raises(OverviewError, match="cycle"):
        build_overview(root)


def test_cache_reuse_root_invalidation_and_explicit_rebuild(source_map, tmp_path, monkeypatch):
    root, _, _ = source_map
    cache      = OverviewCache(root, tmp_path / "cache")
    plain, gz  = cache.get()
    first      = plain.read_bytes()
    timestamp  = plain.stat().st_mtime_ns
    # A cache hit must not reread the thousands of nested manifests.
    monkeypatch.setattr("backend.overview.build_overview", lambda _: pytest.fail("Unexpected regeneration"))
    assert OverviewCache(root, tmp_path / "cache").get() == (plain, gz)
    assert plain.stat().st_mtime_ns == timestamp
    monkeypatch.undo()
    sheet = root / "Sheet A" / "tileset.json"
    data  = json.loads(sheet.read_text())
    data["root"]["transform"][12] = 1234
    sheet.write_text(json.dumps(data))
    assert cache.get()[0].read_bytes() == first
    assert cache.get(rebuild=True)[0].read_bytes() != first
    metadata = (root / "tileset.json").stat()
    os.utime(root / "tileset.json", ns=(metadata.st_atime_ns, metadata.st_mtime_ns + 1000000))
    assert cache.get()[0] != plain


def test_cache_separates_overview_light_and_light_error_limit(source_map, tmp_path):
    root, _, _  = source_map
    cache_root  = tmp_path / "cache"
    overview    = OverviewCache(root, cache_root).get()
    light       = LightCache(root, cache_root).get()
    lower_error = LightCache(root, cache_root, overview_error_limit=128).get()
    assert len({overview[0], light[0], lower_error[0]}) == 3
    assert json.loads(overview[0].read_bytes())["extras"]["overviewOnly"] is True
    assert json.loads(light[0].read_bytes())["extras"]["overviewErrorLimit"] == 256
    assert json.loads(lower_error[0].read_bytes())["extras"]["overviewErrorLimit"] == 128
    assert LightCache(root, cache_root).get() == light


@pytest.mark.parametrize("mode, config_key, overview_only", [("overview", "overviewUrl", True), ("light", "lightUrl", False)])
def test_index_routes_gzip_cache_and_missing_map(source_map, tmp_path, monkeypatch, mode, config_key, overview_only):
    root, _, _ = source_map
    frontend   = tmp_path / "frontend"
    frontend.mkdir()
    (frontend / "index.html").write_text("demo")
    monkeypatch.setattr("backend.overview.DEFAULT_CACHE_ROOT", tmp_path / "cache")
    settings = Settings(tiles_root=root, frontend_root=frontend)
    url      = f"/api/tilesets/{mode}.json"
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/config").json()["tiles"][config_key] == url
        response = client.get(url, headers={"Accept-Encoding": "gzip"})
        assert response.status_code == 200
        assert response.headers["content-encoding"] == "gzip"
        assert response.headers["vary"] == "Accept-Encoding"
        assert response.json()["extras"]["overviewOnly"] is overview_only
        assert client.get(url, headers={"If-None-Match": response.headers["etag"], "Accept-Encoding": "gzip"}).status_code == 304
        head = client.head(url, headers={"Accept-Encoding": "gzip"})
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-length"] == response.headers["content-length"]
        plain = client.get(url, headers={"Accept-Encoding": "gzip;q=0"})
        assert "content-encoding" not in plain.headers
        assert plain.json() == response.json()
        assert int(plain.headers["content-length"]) > int(response.headers["content-length"])
        (root / "tileset.json").unlink()
        missing = client.get(url)
        assert missing.status_code == 503
        assert "TILES_ROOT" in missing.json()["detail"]
