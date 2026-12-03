"""Derive lightweight 3D Tiles indexes without modifying source data.

The cache identity includes the mode, error limit, resolved map directory, root
index size/mtime, and generator version. Replacing or touching tileset.json
invalidates it. When only nested sheet manifests change, rebuild both indexes
with scripts/build_overview.py --rebuild (also --light), or remove .cache/overview.
No source meshes are read, copied, or rewritten.
"""

import gzip
import hashlib
import json
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from backend.settings import PROJECT_ROOT


CACHE_VERSION             = 2
LIGHT_OVERVIEW_ERROR_LIMIT = 256.0
DEFAULT_CACHE_ROOT         = PROJECT_ROOT / ".cache" / "overview"


class OverviewError(ValueError):
    """A source tileset cannot safely provide a derived lightweight layer."""


def _source_path(root, manifest, uri):
    """Resolve only local, relative URLs confined to the configured dataset."""
    if not isinstance(uri, str) or not uri:
        raise OverviewError("A tile content URI is missing.")
    try:
        parsed = urlsplit(uri)
    except ValueError:
        raise OverviewError("A tile content URI is invalid.") from None
    decoded = unquote(parsed.path)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or "\\" in decoded:
        raise OverviewError("Tile content must use local relative paths.")
    if not decoded or decoded.startswith("/"):
        raise OverviewError("Tile content must use local relative paths.")
    try:
        path = (manifest.parent / decoded).resolve()
        path.relative_to(root)
    except (OSError, ValueError, RuntimeError):
        raise OverviewError("Tile content escapes the configured map folder.") from None
    return path


def _read_manifest(path):
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        raise OverviewError("A source tileset manifest is missing or invalid.") from None
    if not isinstance(document, dict) or not isinstance(document.get("root"), dict):
        raise OverviewError("A source tileset manifest has no valid root tile.")
    return document


def _contents(node):
    contents = node.get("contents", [])
    if not isinstance(contents, list):
        raise OverviewError("A tile has invalid content metadata.")
    if "content" in node:
        contents = [node["content"], *contents]
    if not isinstance(contents, list) or any(not isinstance(item, dict) for item in contents):
        raise OverviewError("A tile has invalid content metadata.")
    return contents


def _children(node):
    children = node.get("children", [])
    if not isinstance(children, list) or any(not isinstance(item, dict) for item in children):
        raise OverviewError("A tile has invalid children.")
    return children


def build_overview(tiles_root):
    """Inline sheet roots, preserving transforms and overview meshes only."""
    return _build_index(tiles_root, overview_only=True)


def build_light(tiles_root, overview_error_limit=LIGHT_OVERVIEW_ERROR_LIMIT):
    """Retain every LOD, but prefer the overview farther from each map section.

    The capped error is a performance preference for Light mode, not a claim
    about the source geometry's measured accuracy. Finer LOD errors stay intact.
    """
    if not isinstance(overview_error_limit, (int, float)) or not 0 < overview_error_limit <= LIGHT_OVERVIEW_ERROR_LIMIT:
        raise OverviewError("Light overview error limit must be between 0 and 256 metres.")
    return _build_index(tiles_root, overview_only=False, overview_error_limit=overview_error_limit)


def _build_index(tiles_root, overview_only, overview_error_limit=None):
    root_path = Path(tiles_root).resolve()
    manifest  = _source_path(root_path, root_path / "tileset.json", "tileset.json")
    document  = _read_manifest(manifest)
    pending   = [document["root"]]
    external  = set()

    # Only four concurrent metadata reads: the source may be an SMB mount.
    while pending:
        node = pending.pop()
        for content in _contents(node):
            path = _source_path(root_path, manifest, content.get("uri", content.get("url")))
            if path.suffix.lower() == ".json":
                external.add(path)
        pending.extend(_children(node))
    with ThreadPoolExecutor(max_workers=4) as pool:
        documents = dict(zip(sorted(external), pool.map(_read_manifest, sorted(external))))
    documents[manifest] = document

    def transform(node, source, ancestors):
        if "implicitTiling" in node:
            raise OverviewError("Implicit tilesets are not supported by the overview builder.")
        output   = {key: value for key, value in node.items() if key not in {"content", "contents", "children"}}
        children = []
        contents = []
        for content in _contents(node):
            path = _source_path(root_path, source, content.get("uri", content.get("url")))
            if path.suffix.lower() == ".json":
                if path in ancestors or len(ancestors) >= 32:
                    raise OverviewError("Source tileset references form a cycle or are too deeply nested.")
                if path not in documents:
                    documents[path] = _read_manifest(path)
                child = transform(documents[path]["root"], path, ancestors | {path})
                if child is not None:
                    children.append(child)
            elif not overview_only or path.name.lower() == "overview.glb":
                item        = {key: value for key, value in content.items() if key not in {"uri", "url"}}
                item["uri"] = "/tiles/" + quote(path.relative_to(root_path).as_posix(), safe="/")
                contents.append(item)
        # Ultra light never includes finer descendants. Light includes them so
        # Cesium can replace each visible overview independently as it gets close.
        if not overview_only or not contents:
            for child in _children(node):
                transformed = transform(child, source, ancestors)
                if transformed is not None:
                    children.append(transformed)
        if not contents and not children:
            return None
        if contents:
            output["content" if len(contents) == 1 else "contents"] = contents[0] if len(contents) == 1 else contents
        if children:
            output["children"] = children
        elif overview_only:
            output["geometricError"] = 0
        if not overview_only and any(item["uri"].lower().endswith("/overview.glb") for item in contents):
            error = output.get("geometricError", 0)
            if not isinstance(error, (int, float)) or not error >= 0:
                raise OverviewError("A source overview has an invalid geometric error.")
            output["geometricError"] = min(error, overview_error_limit)
        return output

    derived = transform(document["root"], manifest, {manifest})
    if derived is None:
        raise OverviewError("The map has no overview.glb tiles; select a regular detail mode.")
    result           = {key: value for key, value in document.items() if key != "root"}
    result["root"]   = derived
    result["extras"] = {
        **document.get("extras", {}),
        "overviewOnly": overview_only,
        "description":  "Approximate overview meshes only; no medium or detailed geometry is requested."
                        if overview_only else "Overview meshes at a distance, with original finer geometry up close.",
    }
    if not overview_only:
        result["extras"]["lightAdaptive"]      = True
        result["extras"]["overviewErrorLimit"] = overview_error_limit
    return result


def _atomic_write(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".building-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class OverviewCache:
    mode = "overview"

    def __init__(self, tiles_root, cache_root=None):
        self.tiles_root = Path(tiles_root)
        self.cache_root = Path(cache_root) if cache_root is not None else DEFAULT_CACHE_ROOT

    def get(self, rebuild=False):
        """Return cached JSON/gzip files; call through asyncio.to_thread in HTTP handlers."""
        try:
            source   = self.tiles_root.resolve() / "tileset.json"
            metadata = source.stat()
            identity = f"{CACHE_VERSION}:{self.mode}:{self.cache_options()}:{source}:{metadata.st_mtime_ns}:{metadata.st_size}"
            key      = hashlib.sha256(identity.encode()).hexdigest()[:24]
            plain    = self.cache_root / f"{key}.json"
            zipped   = self.cache_root / f"{key}.json.gz"
            if rebuild or not plain.is_file() or not zipped.is_file():
                document = self.build()
                encoded  = json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                self.cache_root.mkdir(parents=True, exist_ok=True)
                _atomic_write(plain, encoded)
                _atomic_write(zipped, gzip.compress(encoded, compresslevel=6, mtime=0))
            return plain, zipped
        except OSError:
            raise OverviewError("Map overview unavailable. Check TILES_ROOT and the local cache folder.") from None

    def cache_options(self):
        return ""

    def build(self):
        return build_overview(self.tiles_root)


class LightCache(OverviewCache):
    mode = "light"

    def __init__(self, tiles_root, cache_root=None, overview_error_limit=LIGHT_OVERVIEW_ERROR_LIMIT):
        super().__init__(tiles_root, cache_root)
        self.overview_error_limit = overview_error_limit

    def cache_options(self):
        return str(self.overview_error_limit)

    def build(self):
        return build_light(self.tiles_root, self.overview_error_limit)
