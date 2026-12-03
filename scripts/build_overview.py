#!/usr/bin/env python3
"""Warm an overview-only or Light adaptive index in .cache/overview."""

import argparse
import sys
import time
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.overview import LightCache, OverviewCache, OverviewError
from backend.settings import PROJECT_ROOT, Settings


def main():
    parser = argparse.ArgumentParser(
        description="Build a lightweight index without changing or copying source meshes.",
        epilog="Root tileset.json size/mtime changes invalidate the cache automatically. After editing only nested "
               "sheet manifests, use --rebuild or delete .cache/overview. Restarting the server is unnecessary.",
    )
    parser.add_argument("--rebuild", action="store_true", help="Regenerate even if the root tileset identity is unchanged.")
    parser.add_argument("--light", action="store_true", help="Build the Light adaptive index, retaining finer geometry for nearby sections.")
    parser.add_argument("--tiles-root", type=Path, help="Override TILES_ROOT for this build.")
    args     = parser.parse_args()
    env_path = PROJECT_ROOT / ".env"
    if env_path.is_file():
        try:
            from dotenv import load_dotenv
        except ImportError:
            parser.exit(1, "Loading .env requires python-dotenv. Run scripts/setup.sh, then use "
                           ".venv/bin/python scripts/build_overview.py.\n")
        load_dotenv(env_path, override=False)
    source  = args.tiles_root or Settings.from_env().tiles_root
    started = time.perf_counter()
    label   = "Light adaptive" if args.light else "Overview"
    cache   = LightCache(source) if args.light else OverviewCache(source)
    try:
        plain, zipped = cache.get(rebuild=args.rebuild)
    except OverviewError as error:
        parser.exit(1, f"{label} build failed: {error}\n")
    print(f"{label} ready in {time.perf_counter() - started:.2f}s")
    print(f"JSON: {plain.stat().st_size:,} bytes; gzip: {zipped.stat().st_size:,} bytes")
    print(f"Cache: {plain}")


if __name__ == "__main__":
    main()
