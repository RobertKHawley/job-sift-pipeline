#!/usr/bin/env python3
"""Download, verify and install the latest URL Sifter browser-extension release.

The pipeline uses the Chrome/Edge unpacked build in the shared Chromium profile.
The installer fetches GitHub's latest non-prerelease release, verifies the
archive against the release's SHA256SUMS file, validates the zip and manifest,
and atomically installs it to a stable path under .sift/ so the unpacked
extension (and its browser storage/ID) survives updates.

    python3 scripts/readiness.py --install-extension
    python3 scripts/readiness.py --install-extension --extension-archive <zip>
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

REPO = "RobertKHawley/URL-sifter"
RELEASES_API = "https://api.github.com/repos/%s/releases/latest" % REPO
RELEASES_PAGE = "https://github.com/%s/releases" % REPO
USER_AGENT = "job-sift-pipeline-url-sifter-installer"
TARGET_DIR_NAME = "URL-sifter"
METADATA_NAME = "extension-release.json"
EXPECTED_NAME = "URL Sifter"


class ReleaseError(RuntimeError):
    """The release could not be fetched, verified or installed."""


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _request_headers(token: str | None = None) -> dict:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = "Bearer %s" % token
    return headers


def fetch_latest_release(token: str | None = None, timeout: int = 30) -> dict:
    """Return GitHub's latest published URL Sifter release metadata."""
    request = urllib.request.Request(RELEASES_API, headers=_request_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, ValueError) as exc:
        raise ReleaseError("could not fetch latest URL Sifter release: %s" % exc) from exc
    if not isinstance(data, dict) or not data.get("tag_name"):
        raise ReleaseError("GitHub release response has no tag_name")
    if data.get("draft") or data.get("prerelease"):
        raise ReleaseError("latest release is a draft or prerelease")
    return data


def release_version(release: dict) -> str:
    tag = str(release.get("tag_name") or "").strip()
    version = tag[1:] if tag.lower().startswith("v") else tag
    if not re.fullmatch(r"\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.-]+)?", version):
        raise ReleaseError("unexpected release tag: %r" % tag)
    return version


def select_release_assets(release: dict) -> tuple[dict, dict, str]:
    """Return (chrome_zip_asset, sha256sums_asset, version)."""
    version = release_version(release)
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise ReleaseError("release has no downloadable assets")
    expected = "url-sifter-%s-chrome.zip" % version
    chrome = None
    sums = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if not name or not url:
            continue
        if name == expected:
            chrome = asset
        elif name == "SHA256SUMS":
            sums = asset
    if chrome is None:
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if name.endswith(".zip") and "chrome" in name.lower() and url:
                chrome = asset
                break
    if chrome is None:
        raise ReleaseError("release %s has no Chrome/Edge zip asset" % release.get("tag_name"))
    if sums is None:
        raise ReleaseError("release %s has no SHA256SUMS asset to verify the download"
                           % release.get("tag_name"))
    return chrome, sums, version


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse GNU coreutils-style SHA256SUMS into {filename: lowercase hex}."""
    result: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line)
        if not match:
            continue
        digest, name = match.group(1).lower(), match.group(2).strip()
        if "/" in name or "\\" in name:
            name = name.rsplit("/", 1)[-1]
        result[name] = digest
    return result


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_bytes(url: str, token: str | None = None, timeout: int = 60,
                    limit: int = 1024 * 1024) -> bytes:
    request = urllib.request.Request(url, headers=_request_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = response.read(limit + 1)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
        raise ReleaseError("download failed for %s: %s" % (url, exc)) from exc
    if len(data) > limit:
        raise ReleaseError("download too large for %s" % url)
    return data


def _download_file(url: str, dest: Path, token: str | None = None,
                   timeout: int = 120) -> None:
    request = urllib.request.Request(url, headers=_request_headers(token))
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response, \
                dest.open("wb") as handle:
            shutil.copyfileobj(response, handle)
    except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
        raise ReleaseError("download failed for %s: %s" % (url, exc)) from exc


def _safe_members(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    members = []
    for info in archive.infolist():
        name = info.filename
        if not name or name.startswith("/") or "\\" in name:
            raise ReleaseError("unsafe archive entry: %r" % name)
        parts = PurePosixPath(name).parts
        if any(part in ("", ".", "..") for part in parts) or not parts:
            raise ReleaseError("unsafe archive entry: %r" % name)
        mode = (info.external_attr >> 16) & 0o170000
        if stat.S_ISLNK(mode):
            raise ReleaseError("archive contains a symlink: %r" % name)
        members.append(info)
    return members


def _manifest_from_archive(path: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as archive:
            members = _safe_members(archive)
            names = {info.filename for info in members}
            if "manifest.json" not in names:
                raise ReleaseError("archive has no manifest.json at its root")
            data = json.loads(archive.read("manifest.json").decode("utf-8"))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ReleaseError("invalid extension archive: %s" % exc) from exc
    if not isinstance(data, dict):
        raise ReleaseError("manifest.json is not a JSON object")
    validate_manifest(data)
    return data


def validate_manifest(manifest: dict) -> tuple[str, str]:
    name = str(manifest.get("name") or "").strip()
    version = str(manifest.get("version") or "").strip()
    if name != EXPECTED_NAME:
        raise ReleaseError("archive manifest name is %r, expected %r" % (name, EXPECTED_NAME))
    if not version:
        raise ReleaseError("archive manifest has no version")
    return name, version


def _extract_archive(path: Path, dest: Path) -> dict:
    try:
        with zipfile.ZipFile(path) as archive:
            members = _safe_members(archive)
            dest.mkdir(parents=True, exist_ok=True)
            for info in members:
                target = dest.joinpath(*PurePosixPath(info.filename).parts)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, target.open("wb") as handle:
                    shutil.copyfileobj(source, handle)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ReleaseError("could not extract extension archive: %s" % exc) from exc
    manifest_path = dest / "manifest.json"
    if not manifest_path.is_file():
        raise ReleaseError("extracted archive has no manifest.json at its root")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseError("extracted manifest.json is unreadable: %s" % exc) from exc
    if not isinstance(manifest, dict):
        raise ReleaseError("extracted manifest.json is not a JSON object")
    validate_manifest(manifest)
    return manifest


def read_metadata(home: Path) -> dict | None:
    path = home / METADATA_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def installed_manifest(home: Path) -> dict | None:
    path = home / TARGET_DIR_NAME / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_metadata(home: Path, metadata: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    path = home / METADATA_NAME
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _swap_into_place(staging: Path, target: Path) -> None:
    backup = target.with_name(".%s.old" % target.name)
    if backup.exists():
        shutil.rmtree(backup)
    moved_old = False
    try:
        if target.exists():
            os.replace(target, backup)
            moved_old = True
        os.replace(staging, target)
    except OSError as exc:
        if moved_old and backup.exists() and not target.exists():
            os.replace(backup, target)
        raise ReleaseError("could not replace %s: %s" % (target, exc)) from exc
    finally:
        if backup.exists():
            shutil.rmtree(backup, ignore_errors=True)


def _checksum_from_sibling(archive: Path) -> str | None:
    for name in ("SHA256SUMS", "SHA256SUMS.txt"):
        candidate = archive.with_name(name)
        if not candidate.is_file():
            continue
        try:
            sums = parse_sha256sums(candidate.read_text(encoding="utf-8"))
        except OSError:
            continue
        if archive.name in sums:
            return sums[archive.name]
    return None


def _install_archive(staging_root: Path, archive: Path,
                     expected_version: str, tag: str | None, asset_name: str,
                     checksum: str, source: str) -> dict:
    staging = Path(tempfile.mkdtemp(prefix=".URL-sifter-", dir=str(staging_root)))
    try:
        manifest = _extract_archive(archive, staging)
        name, version = validate_manifest(manifest)
        if version != expected_version:
            raise ReleaseError("archive manifest version %s does not match release %s"
                               % (version, expected_version))
        target = staging_root / TARGET_DIR_NAME
        _swap_into_place(staging, target)
        staging = None
        metadata = {
            "name": name,
            "version": version,
            "tag": tag,
            "asset": asset_name,
            "sha256": checksum,
            "source": source,
            "path": str(target),
            "installed_at": _now(),
        }
        _write_metadata(staging_root, metadata)
        return {"status": "installed", **metadata}
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _existing_result(home: Path, version: str) -> dict | None:
    manifest = installed_manifest(home)
    if not manifest:
        return None
    try:
        name, installed_version = validate_manifest(manifest)
    except ReleaseError:
        return None
    if installed_version != version:
        return None
    target = home / TARGET_DIR_NAME
    metadata = read_metadata(home) or {}
    return {
        "status": "up_to_date",
        "name": name,
        "version": version,
        "tag": metadata.get("tag"),
        "asset": metadata.get("asset"),
        "sha256": metadata.get("sha256"),
        "source": metadata.get("source") or "installed",
        "path": str(target),
        "installed_at": metadata.get("installed_at"),
    }


def install_latest(home: Path, archive: str | Path | None = None,
                   checksum: str | None = None, token: str | None = None) -> dict:
    """Install the latest Chrome/Edge extension release into <home>/URL-sifter.

    With ``archive`` set, install that local zip instead (it still must have a
    SHA-256 checksum via ``checksum`` or a sibling SHA256SUMS file).
    """
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)

    if archive is not None:
        source_path = Path(archive).expanduser().resolve()
        if not source_path.is_file():
            raise ReleaseError("archive not found: %s" % source_path)
        digest = sha256_file(source_path)
        expected = (checksum or _checksum_from_sibling(source_path) or "").strip().lower()
        if not expected:
            raise ReleaseError("no SHA-256 checksum for %s; pass --extension-checksum "
                               "or place SHA256SUMS beside it" % source_path)
        if digest != expected:
            raise ReleaseError("SHA-256 mismatch for %s (expected %s, got %s)"
                               % (source_path.name, expected, digest))
        manifest = _manifest_from_archive(source_path)
        _, version = validate_manifest(manifest)
        existing = _existing_result(home, version)
        if existing is not None:
            return existing
        return _install_archive(
            home, source_path, version, None, source_path.name, digest,
            "local-archive",
        )

    release = fetch_latest_release(token=token)
    chrome_asset, sums_asset, version = select_release_assets(release)
    existing = _existing_result(home, version)
    if existing is not None:
        existing["tag"] = existing.get("tag") or str(release.get("tag_name") or "")
        return existing

    sums_text = _download_bytes(str(sums_asset["browser_download_url"]),
                                token=token).decode("utf-8", errors="replace")
    sums = parse_sha256sums(sums_text)
    asset_name = str(chrome_asset.get("name") or "")
    expected = sums.get(asset_name)
    if not expected:
        raise ReleaseError("SHA256SUMS has no entry for %s" % asset_name)

    with tempfile.TemporaryDirectory(prefix="url-sifter-download-") as tmp:
        archive_path = Path(tmp) / asset_name
        _download_file(str(chrome_asset["browser_download_url"]), archive_path, token=token)
        digest = sha256_file(archive_path)
        if digest != expected:
            raise ReleaseError("SHA-256 mismatch for %s (expected %s, got %s)"
                               % (asset_name, expected, digest))
        return _install_archive(
            home, archive_path, version, str(release.get("tag_name") or ""),
            asset_name, digest, "github-release",
        )
