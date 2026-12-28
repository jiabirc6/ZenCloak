"""Silent GitHub Releases update checker for ZenCloak."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import urlsplit

from .. import __version__

GITHUB_REPO = "jiabirc6/ZenCloak"
GITHUB_RELEASE_API = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases"
ALLOWED_RELEASE_PATH_PREFIX = f"/{GITHUB_REPO}/releases"

_SEMVER_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+](.+))?$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_version(raw: str | None) -> tuple[tuple[int, int, int], bool]:
    """Parse a semver-ish string into ((major, minor, patch), is_prerelease)."""
    text = str(raw or "").strip()
    m = _SEMVER_RE.match(text)
    if not m:
        return ((0, 0, 0), True)
    major = int(m.group(1) or 0)
    minor = int(m.group(2) or 0)
    patch = int(m.group(3) or 0)
    suffix = (m.group(4) or "").strip()
    return ((major, minor, patch), bool(suffix))


def is_newer_version(latest: str | None, current: str | None) -> bool:
    """Return True when ``latest`` is strictly newer than ``current``."""
    lat_num, lat_pre = parse_version(latest)
    cur_num, cur_pre = parse_version(current)
    if lat_num == (0, 0, 0):
        return False
    if lat_num != cur_num:
        return lat_num > cur_num
    # Same numeric tuple: stable release beats prerelease
    return cur_pre and not lat_pre


def is_allowed_release_url(url: str | None) -> bool:
    raw = str(url or "").strip()
    if not raw or any(ch.isspace() or ord(ch) < 32 for ch in raw):
        return False
    parsed = urlsplit(raw)
    if parsed.scheme != "https" or parsed.hostname != "github.com":
        return False
    if parsed.username or parsed.password or parsed.port is not None:
        return False
    segments = [seg for seg in parsed.path.split("/") if seg]
    if any(seg in {".", ".."} for seg in segments):
        return False
    return parsed.path == ALLOWED_RELEASE_PATH_PREFIX or parsed.path.startswith(
        ALLOWED_RELEASE_PATH_PREFIX + "/"
    )


def _pick_installer_asset(assets: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer fast-start onedir installer (*-dir.exe), fallback to any .exe."""
    exes = [
        a
        for a in (assets or [])
        if isinstance(a, dict)
        and str(a.get("name") or "").lower().endswith(".exe")
        and is_allowed_release_url(a.get("browser_download_url"))
    ]
    if not exes:
        return None
    for asset in exes:
        if "-dir.exe" in str(asset.get("name") or "").lower():
            return asset
    return exes[0]


def _default_fetch_release_json(url: str, timeout: float = 8.0) -> dict[str, Any]:
    proxies: list[str | None] = [None]
    env_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if env_proxy:
        proxies.append(env_proxy)
    else:
        proxies.append("http://127.0.0.1:7890")

    last_err: Exception | None = None
    for proxy in proxies:
        try:
            handlers = (
                [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
                if proxy
                else []
            )
            opener = urllib.request.build_opener(*handlers)
            req = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/vnd.github+json",
                    "User-Agent": f"ZenCloak/{__version__}",
                },
            )
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read(512 * 1024).decode("utf-8", "replace")
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError("GitHub Releases 返回格式无效")
                return data
        except Exception as exc:  # noqa: BLE001
            last_err = exc
    raise RuntimeError(f"无法连接 GitHub 检查更新: {last_err}") from last_err


class UpdateChecker:
    """Checks GitHub Releases with short TTL caching and non-blocking errors."""

    def __init__(
        self,
        *,
        current_version: str = __version__,
        api_url: str = GITHUB_RELEASE_API,
        cache_ttl_seconds: float = 1800.0,
        fetcher: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.current_version = current_version
        self.api_url = api_url
        self.cache_ttl_seconds = float(cache_ttl_seconds)
        self._fetcher = fetcher or _default_fetch_release_json
        self._lock = threading.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_monotonic: float = 0.0

    def check(self, *, force: bool = False) -> dict[str, Any]:
        with self._lock:
            if (
                not force
                and self._cached is not None
                and (time.monotonic() - self._cached_monotonic) < self.cache_ttl_seconds
            ):
                return dict(self._cached)

        try:
            data = self._fetcher(self.api_url)
            tag = str(data.get("tag_name") or "").strip()
            latest_ver = tag.lstrip("vV") if tag else ""
            release_url = str(data.get("html_url") or GITHUB_RELEASES_PAGE).strip()
            if not is_allowed_release_url(release_url):
                release_url = GITHUB_RELEASES_PAGE
            asset = _pick_installer_asset(data.get("assets") or [])
            download_url = (
                str(asset.get("browser_download_url"))
                if asset is not None
                else release_url
            )
            notes = str(data.get("body") or "").strip()
            if len(notes) > 4000:
                notes = notes[:4000] + "\n…"
            result = {
                "ok": True,
                "current_version": self.current_version,
                "latest_version": latest_ver or self.current_version,
                "tag_name": tag or f"v{self.current_version}",
                "release_name": str(data.get("name") or tag or f"ZenCloak {latest_ver}").strip(),
                "has_update": is_newer_version(latest_ver, self.current_version),
                "published_at": data.get("published_at"),
                "release_url": release_url,
                "download_url": download_url,
                "asset_name": asset.get("name") if asset else None,
                "notes": notes,
                "checked_at": _utc_now(),
                "error": None,
            }
        except Exception as exc:  # noqa: BLE001 - never crash UI on offline check
            result = {
                "ok": False,
                "current_version": self.current_version,
                "latest_version": None,
                "tag_name": None,
                "release_name": None,
                "has_update": False,
                "published_at": None,
                "release_url": GITHUB_RELEASES_PAGE,
                "download_url": GITHUB_RELEASES_PAGE,
                "asset_name": None,
                "notes": "",
                "checked_at": _utc_now(),
                "error": str(exc)[:200],
            }

        if result["ok"]:
            with self._lock:
                self._cached = dict(result)
                self._cached_monotonic = time.monotonic()
        return result
