"""Read stable PORT22 releases and verify Windows setup downloads from GitHub."""

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

VERSION = "1.1.0"
RELEASES = "https://github.com/smartdevuk/PORT22-Windows/releases"
LATEST = "https://api.github.com/repos/smartdevuk/PORT22-Windows/releases/latest"
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}")
_MAX_METADATA = 1024 * 1024
_MAX_SETUP = 256 * 1024 * 1024


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    sha256: str
    size: int


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    installer: Asset | None


def _version(value):
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise ValueError("Unrecognised release version.")
    return tuple(map(int, value.split(".")))


def parse_release(data, current):
    if (
        not isinstance(data, dict)
        or data.get("draft") is not False
        or data.get("prerelease") is not False
        or not isinstance(data.get("assets"), list)
        or not isinstance(data.get("tag_name"), str)
        or not data["tag_name"].startswith("v")
    ):
        raise ValueError("Expected a published stable release.")
    tag = data["tag_name"]
    version = tag[1:]
    if _version(version) <= _version(current):
        return None

    # Derive both links locally. Never open a link supplied by the release notes.
    name = f"PORT22-{version}-windows-x64-setup.exe"
    url = f"{RELEASES}/download/{tag}/{name}"
    installer = None
    for asset in data["assets"]:
        if not isinstance(asset, dict) or asset.get("name") != name:
            continue
        digest, size = asset.get("digest"), asset.get("size")
        if (
            asset.get("state") == "uploaded"
            and asset.get("browser_download_url") == url
            and isinstance(digest, str)
            and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            and type(size) is int
            and 0 < size <= _MAX_SETUP
        ):
            installer = Asset(name, url, digest[7:], size)
        break
    return Release(version, f"{RELEASES}/tag/{tag}", installer)


class _GitHubRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (
            req.full_url == LATEST
            or target.scheme != "https"
            or target.netloc
            not in {
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }
        ):
            raise ValueError("Unexpected release redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url):
    headers = {"User-Agent": f"PORT22-Windows/{VERSION}"}
    if url == LATEST:
        headers["Accept"] = "application/vnd.github+json"
    return build_opener(_GitHubRedirect).open(Request(url, headers=headers), timeout=15)


def check_for_updates(current=VERSION):
    with _open(LATEST) as response:
        raw = response.read(_MAX_METADATA + 1)
    if len(raw) > _MAX_METADATA:
        raise ValueError("Release data is too large.")
    return parse_release(json.loads(raw), current)


def download_installer(asset, directory, progress, cancelled):
    """Publish a complete checked file only. The caller owns the new directory."""
    target = directory / asset.name
    digest = hashlib.sha256()
    total = previous = 0
    if cancelled.is_set():
        raise InterruptedError()
    with tempfile.NamedTemporaryFile(
        dir=directory, suffix=".part", delete=False
    ) as out:
        partial = Path(out.name)
        try:
            with _open(asset.url) as response:
                while block := response.read(256 * 1024):
                    if cancelled.is_set():
                        raise InterruptedError()
                    total += len(block)
                    if total > asset.size:
                        raise ValueError("Unexpected installer length.")
                    digest.update(block)
                    out.write(block)
                    percent = min(99, total * 100 // asset.size)
                    if percent != previous:
                        progress(percent)
                        previous = percent
            out.close()
            if total != asset.size or digest.hexdigest() != asset.sha256:
                raise ValueError("Installer verification failed.")
            if cancelled.is_set():
                raise InterruptedError()
            if os.name == "nt":
                # Keep Windows Internet-zone protections for the downloaded setup.
                Path(f"{partial}:Zone.Identifier").write_bytes(
                    b"[ZoneTransfer]\r\nZoneId=3\r\n"
                )
            partial.rename(target)
            progress(100)
            return target
        finally:
            out.close()
            partial.unlink(missing_ok=True)
