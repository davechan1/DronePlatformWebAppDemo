#!/usr/bin/env python3
"""Install the pinned Cesium browser build locally; no Node build step needed."""

import argparse
import base64
import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath
from urllib.error import URLError
from urllib.request import urlopen


VERSION       = "1.147.0"
REGISTRY_URL  = f"https://registry.npmjs.org/cesium/{VERSION}"
ARCHIVE_URL   = f"https://registry.npmjs.org/cesium/-/cesium-{VERSION}.tgz"
PROJECT_ROOT  = Path(__file__).resolve().parent.parent
DESTINATION   = PROJECT_ROOT / "frontend" / "vendor" / "cesium"
MAX_DOWNLOAD  = 128 * 1024 * 1024
MAX_EXTRACTED = 256 * 1024 * 1024
BUILD_PREFIX  = PurePosixPath("package/Build/Cesium")
NOTICES       = {"LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE", "NOTICE.md",
                 "ThirdParty.json", "ThirdParty.extra.json"}


def fetch(url, limit):
    with urlopen(url, timeout=60) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Download exceeds {limit} bytes")
    return data


def install(archive_file=None, expected_integrity=None):
    marker = DESTINATION / ".cesium-version"
    if marker.is_file() and marker.read_text().strip() == VERSION:
        required = [DESTINATION / "Cesium.js", DESTINATION / "Widgets" / "widgets.css",
                    DESTINATION / "Workers", DESTINATION / "Assets"]
        if all(path.exists() for path in required):
            print(f"Cesium {VERSION} already installed in {DESTINATION}")
            return
    if DESTINATION.exists():
        raise ValueError(f"Refusing to replace existing directory: {DESTINATION}. "
                         "Move it aside before reinstalling the generated dependency.")

    if archive_file is None:
        metadata  = json.loads(fetch(REGISTRY_URL, 1024 * 1024))
        dist      = metadata["dist"]
        integrity = dist.get("integrity", "")
        if metadata.get("version") != VERSION or dist.get("tarball") != ARCHIVE_URL:
            raise ValueError("Registry returned an unexpected Cesium version or archive URL")
        archive_data = fetch(ARCHIVE_URL, MAX_DOWNLOAD)
    else:
        integrity = expected_integrity or ""
        with archive_file.open("rb") as source:
            archive_data = source.read(MAX_DOWNLOAD + 1)
        if len(archive_data) > MAX_DOWNLOAD:
            raise ValueError("Local archive exceeds the download size limit")
    if not integrity.startswith("sha512-"):
        raise ValueError("Expected a SHA-512 integrity value from the pinned npm package metadata")

    digest = base64.b64encode(hashlib.sha512(archive_data).digest()).decode("ascii")
    if integrity != f"sha512-{digest}":
        raise ValueError("Cesium archive integrity verification failed")

    DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".cesium-install-", dir=DESTINATION.parent) as temporary:
        temporary_path = Path(temporary)
        archive_path   = temporary_path / "cesium.tgz"
        staging_path   = temporary_path / "cesium"
        extracted_size = 0
        file_count     = 0
        archive_path.write_bytes(archive_data)
        staging_path.mkdir()

        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive.getmembers():
                archive_name = PurePosixPath(member.name)
                if archive_name.is_absolute() or ".." in archive_name.parts:
                    raise ValueError(f"Unsafe archive path: {member.name}")
                if archive_name.is_relative_to(BUILD_PREFIX):
                    relative_path = archive_name.relative_to(BUILD_PREFIX)
                elif archive_name.parent == PurePosixPath("package") and archive_name.name in NOTICES:
                    relative_path = PurePosixPath(archive_name.name)
                else:
                    continue

                destination = staging_path.joinpath(*relative_path.parts)
                if not destination.resolve().is_relative_to(staging_path.resolve()):
                    raise ValueError(f"Archive path escapes destination: {member.name}")
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise ValueError(f"Unsupported archive member: {member.name}")
                extracted_size += member.size
                if extracted_size > MAX_EXTRACTED:
                    raise ValueError("Cesium extracted files exceed the size limit")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output)
                file_count += 1

        if not (staging_path / "Cesium.js").is_file():
            raise ValueError("Cesium browser build was not found in the archive")
        (staging_path / ".cesium-version").write_text(f"{VERSION}\n")
        (staging_path / "SOURCE.json").write_text(json.dumps({
            "name":      "cesium",
            "version":   VERSION,
            "source":    ARCHIVE_URL,
            "integrity": integrity,
        }, indent=2) + "\n")
        staging_path.rename(DESTINATION)
    print(f"Installed Cesium {VERSION}: {file_count} files, {extracted_size / 1_000_000:.1f} MB")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, help="Use a previously downloaded npm archive without network access")
    parser.add_argument("--integrity", help="Published sha512-... value; required with --archive")
    arguments = parser.parse_args()
    if arguments.archive is not None and not arguments.integrity:
        parser.error("--archive requires --integrity from the pinned npm package metadata")
    if arguments.archive is None and arguments.integrity:
        parser.error("--integrity is only used with --archive")
    try:
        install(arguments.archive, arguments.integrity)
    except (OSError, ValueError, KeyError, tarfile.TarError, URLError) as error:
        print(f"Cesium setup failed: {error}", file=sys.stderr)
        sys.exit(1)
