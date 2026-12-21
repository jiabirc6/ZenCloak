"""Shared Chromium fail-closed, native preferences, memory, and cache helpers.

Used by both ``CloakBrowser`` (sessions.py) and Official ``Google Chrome``
(launchers.py) so anti-leakage flags, native ``Preferences`` / ``Local State``
writes, memory-saver args, and cache cleanup stay consistent without duplicating
logic across kernels.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path
from typing import Iterable

_WINDOWS_TO_UNIX_EPOCH_MICROS = 11_644_473_600_000_000
_PASSWORD_CHECK_SKEW_MICROS = 5_000_000

_MEMORY_SAVER_FEATURES = (
    "HighEfficiencyModeAvailable",
    "MemorySaverModeAvailable",
)

_CACHE_RELATIVE_PATHS = (
    Path("Default") / "Cache",
    Path("Default") / "Code Cache",
    Path("Default") / "GPUCache",
    Path("Default") / "DawnGraphiteCache",
    Path("Default") / "DawnWebGPUCache",
    Path("GraphiteDawnCache"),
    Path("GrShaderCache"),
    Path("ShaderCache"),
)


def build_accept_lang_value(locale: str | None) -> str:
    """Build a Chromium ``--accept-lang`` list without ``;q=`` weights."""
    primary = locale.strip() if isinstance(locale, str) and locale.strip() else "en-US"
    base = primary.split("-", 1)[0].split("_", 1)[0] or "en"
    if primary.casefold() == base.casefold():
        return primary
    return f"{primary},{base}"


def build_fail_closed_proxy_args(proxy_host: str | None = None) -> list[str]:
    """Return Chromium args blocking QUIC, non-proxied WebRTC UDP, and local DNS."""
    excludes = ["127.0.0.1", "localhost"]
    if isinstance(proxy_host, str):
        cleaned = proxy_host.strip().strip("[]")
        if cleaned and not any(ch.isspace() or ch in ",;" for ch in cleaned):
            if cleaned not in excludes:
                excludes.append(cleaned)
    exclude_rules = ", ".join(f"EXCLUDE {host}" for host in excludes)
    return [
        "--proxy-bypass-list=<-loopback>",
        "--disable-quic",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        f"--host-resolver-rules=MAP * ~NOTFOUND, {exclude_rules}",
    ]


def build_memory_saver_args() -> list[str]:
    """Return safe memory/cache cap args that do not alter JS fingerprint APIs."""
    return [
        "--renderer-process-limit=4",
        "--disk-cache-size=104857600",
        "--media-cache-size=52428800",
    ]


def merge_enable_features(base_features: Iterable[str]) -> str:
    """Merge feature names with Chromium Memory Saver features into one flag value."""
    merged: list[str] = []
    for item in [*base_features, *_MEMORY_SAVER_FEATURES]:
        name = item.strip()
        if name and name not in merged:
            merged.append(name)
    return f"--enable-features={','.join(merged)}"


def _ensure_fresh_local_state(profile_dir: Path, now_ms: int | None = None) -> bool:
    """Atomically seed ``Local State`` on fresh profiles to skip blank-password probes."""
    local_state_path = profile_dir / "Local State"
    if local_state_path.exists():
        return False
    ts_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    micros = ts_ms * 1000 + _WINDOWS_TO_UNIX_EPOCH_MICROS + _PASSWORD_CHECK_SKEW_MICROS
    payload = {
        "password_manager": {
            "os_password_blank": False,
            "os_password_last_changed": str(micros),
        }
    }
    try:
        with local_state_path.open("x", encoding="utf-8") as handle:
            json.dump(payload, handle)
        return True
    except FileExistsError:
        return False


def write_native_preferences(
    profile_dir: Path,
    *,
    enforce_webrtc_fail_closed: bool = False,
    locale: str | None = None,
    profile_name: str | None = None,
    window_bounds: tuple[int, int, int, int] | None = None,
) -> None:
    """Persist fail-closed WebRTC, language, and avatar name in Chromium Preferences."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    _ensure_fresh_local_state(profile_dir)

    pref_dir = profile_dir / "Default"
    pref_dir.mkdir(parents=True, exist_ok=True)
    pref_path = pref_dir / "Preferences"

    prefs: dict = {}
    if pref_path.exists():
        try:
            loaded = json.loads(pref_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                prefs = loaded
        except (OSError, ValueError):
            prefs = {}

    if enforce_webrtc_fail_closed:
        webrtc = prefs.get("webrtc")
        if not isinstance(webrtc, dict):
            webrtc = {}
            prefs["webrtc"] = webrtc
        webrtc["ip_handling_policy"] = "disable_non_proxied_udp"
        webrtc["multiple_routes_enabled"] = False
        webrtc["nonproxied_udp_enabled"] = False

    if isinstance(locale, str) and locale.strip():
        accept_lang = build_accept_lang_value(locale)
        intl = prefs.get("intl")
        if not isinstance(intl, dict):
            intl = {}
            prefs["intl"] = intl
        intl["accept_languages"] = accept_lang
        intl["selected_languages"] = accept_lang

    if isinstance(profile_name, str) and profile_name.strip():
        prof = prefs.get("profile")
        if not isinstance(prof, dict):
            prof = {}
            prefs["profile"] = prof
        prof["name"] = profile_name.strip()[:64]

    if window_bounds is not None:
        left, top, width, height = window_bounds
        browser = prefs.get("browser")
        if not isinstance(browser, dict):
            browser = {}
            prefs["browser"] = browser
        placement = browser.get("window_placement")
        if not isinstance(placement, dict):
            placement = {}
            browser["window_placement"] = placement
        placement["maximized"] = False
        placement["left"] = int(left)
        placement["top"] = int(top)
        placement["right"] = int(left + max(200, width))
        placement["bottom"] = int(top + max(200, height))

    pref_path.write_text(json.dumps(prefs, ensure_ascii=False), encoding="utf-8")


def clear_profile_caches(profile_dir: Path) -> int:
    """Remove disposable HTTP/code/GPU caches while keeping Cookies and logins intact."""
    removed = 0
    for rel in _CACHE_RELATIVE_PATHS:
        target = profile_dir / rel
        if not target.exists():
            continue
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            removed += 1
        except OSError:
            pass
    return removed
