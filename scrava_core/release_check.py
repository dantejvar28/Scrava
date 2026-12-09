"""Check whether a newer Scrava Core release is published on GitHub.

Used by the sidebar to tell administrators that an update is available. The
check is best effort: any network, HTTP or parsing failure yields ``None`` so
the application never breaks because GitHub is unreachable.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from dataclasses import dataclass
from importlib import metadata

from scrava_core import __version__

RELEASE_REPO = "dantejvar28/Scrava"
CACHE_TTL_SECONDS = 3600
FAILURE_TTL_SECONDS = 300
_TIMEOUT_SECONDS = 3.0

_VERSION_PATTERN = re.compile(r"^[vV]?(\d+(?:\.\d+)*)")


@dataclass(frozen=True)
class ReleaseInfo:
    """Latest published release."""

    tag: str
    url: str


def parse_version(value: str) -> tuple[int, ...] | None:
    """Parse ``v0.18.02`` into ``(0, 18, 2)``; ``None`` if it is not numeric.

    Every segment is compared as an integer, so ``0.18.02`` and ``0.18.2``
    are the same version (pip normalizes the former to the latter).
    """
    if not isinstance(value, str):
        return None
    match = _VERSION_PATTERN.match(value.strip())
    if match is None:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(candidate: str, current: str) -> bool:
    """Return True when ``candidate`` is a strictly newer version than ``current``."""
    new = parse_version(candidate)
    old = parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def installed_version() -> str:
    """Version of the installed ``scrava-core`` distribution."""
    try:
        return metadata.version("scrava-core")
    except metadata.PackageNotFoundError:
        return __version__


def fetch_latest_release(repo: str = RELEASE_REPO) -> ReleaseInfo | None:
    """Query GitHub for the latest release of ``repo``; ``None`` on any failure."""
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "scrava-core-release-check",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
        tag = payload["tag_name"]
        url = payload["html_url"]
    except Exception:  # noqa: BLE001 - best effort, never break the UI
        return None
    if not isinstance(tag, str) or not isinstance(url, str):
        return None
    if not url.startswith("https://github.com/"):
        return None
    return ReleaseInfo(tag=tag, url=url)


_lock = threading.Lock()
_cache: tuple[float, ReleaseInfo | None] | None = None


def latest_release_cached(repo: str = RELEASE_REPO) -> ReleaseInfo | None:
    """``fetch_latest_release`` cached in-process.

    A module-level cache is used on purpose: the app clears ``st.cache_data``
    on every page change, which would re-query GitHub on each navigation.
    Failures are cached for a shorter time so an outage is retried soon.
    """
    global _cache
    now = time.monotonic()
    with _lock:
        if _cache is not None:
            stamp, value = _cache
            ttl = CACHE_TTL_SECONDS if value is not None else FAILURE_TTL_SECONDS
            if now - stamp < ttl:
                return value
    value = fetch_latest_release(repo)
    with _lock:
        _cache = (time.monotonic(), value)
    return value


def available_update(repo: str = RELEASE_REPO) -> ReleaseInfo | None:
    """Return the latest release if it is newer than the installed core."""
    release = latest_release_cached(repo)
    if release is None or not is_newer(release.tag, installed_version()):
        return None
    return release
