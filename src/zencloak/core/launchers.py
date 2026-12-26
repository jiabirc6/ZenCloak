"""Pluggable browser kernel adapters (R2).

CloakBrowser stays the default; two extra kernels hedge the single-upstream
risk:

- ``chrome``: official Google Chrome installed on the host OS. No hardware
  fingerprint spoofing, but genuine Google binary, full DRM/codecs, latest
  security updates, and free multi-profile isolation.
- ``camoufox``: Firefox-based stealth fork (MPL-2.0). Optional dependency
  (``pip install "zencloak[camoufox]"`` + ``python -m camoufox fetch``).
  Experimental: upstream had a year-long maintenance gap.

Each adapter returns ``(context, closer)``; the session loop treats the
context as a plain Playwright BrowserContext (open_url/probe/page ops all
work across kernels).
"""

import os
import shutil
import sys
from pathlib import Path
from typing import Any, Callable

from .chromium_hardening import (
    build_accept_lang_value,
    build_fail_closed_proxy_args,
    build_memory_saver_args,
    merge_enable_features,
)
from .identifiers import require_id, resolve_within

_CHROME_INSTALL_HINT = (
    "未检测到本机 Google Chrome，请先安装官方 Chrome（https://www.google.com/chrome/）"
)


def _profile_dir(data_root: Any, profile: dict) -> Path:
    """Resolve the profile's data dir, rejecting IDs that escape ``data_root``.

    Kernel adapters are a public entry point: ``SessionManager`` already
    validates the ID, but a second caller must not be able to bypass that by
    invoking an adapter directly with a traversal ID. Validating here keeps
    the guarantee with the code that actually builds the path.
    """
    return resolve_within(data_root, require_id(profile.get("id"), "档案 ID"))


KERNELS: list[dict[str, str]] = [
    {"id": "cloak", "label": "CloakBrowser（默认·Chromium stealth）", "stealth": "full"},
    {"id": "camoufox", "label": "Camoufox（实验性·Firefox stealth）", "stealth": "experimental"},
    {"id": "chrome", "label": "Google Chrome（官方正式版）", "stealth": "native"},
]


def _installed(module: str) -> bool:
    """Import metadata check only - never execute the package import.

    ``import camoufox`` has side effects (data cleanup) and costs ~0.7s;
    availability checks must stay cheap because they run on the API path.
    """
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def find_system_chrome() -> Path | None:
    """Locate an installed official Google Chrome executable on the host OS."""
    if "ZENCLOAK_CHROME_BINARY" in os.environ:
        override = os.environ["ZENCLOAK_CHROME_BINARY"].strip()
        if not override:
            return None
        candidate = Path(override)
        return candidate if candidate.is_file() else None

    candidates: list[Path] = []
    if sys.platform == "win32":
        candidates.extend(
            [
                Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
                Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            ]
        )
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(
                Path(local_app_data) / "Google" / "Chrome" / "Application" / "chrome.exe"
            )
        which_chrome = shutil.which("chrome")
        if which_chrome:
            candidates.append(Path(which_chrome))
    elif sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path.home()
                / "Applications"
                / "Google Chrome.app"
                / "Contents"
                / "MacOS"
                / "Google Chrome",
            ]
        )
    else:
        for name in ("google-chrome", "google-chrome-stable"):
            which_chrome = shutil.which(name)
            if which_chrome:
                candidates.append(Path(which_chrome))

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def kernel_availability() -> dict[str, tuple[bool, str | None]]:
    has_playwright = _installed("playwright")
    chrome_bin = find_system_chrome()
    if chrome_bin is None:
        chrome_avail = (False, _CHROME_INSTALL_HINT)
    elif not has_playwright:
        chrome_avail = (False, "未安装 playwright")
    else:
        chrome_avail = (True, None)

    return {
        "cloak": (_installed("cloakbrowser"), None if _installed("cloakbrowser") else "未安装 cloakbrowser"),
        "camoufox": (
            _installed("camoufox"),
            None
            if _installed("camoufox")
            else "未安装：pip install \"zencloak[camoufox]\" 后执行 python -m camoufox fetch",
        ),
        "chrome": chrome_avail,
    }


def _chrome_kwargs(
    profile: dict,
    user_data_dir: str,
    proxy_server: str | None,
    cdp_port: int | None,
    ext_dir: str | None,
    executable_path: str | None = None,
    app_url: str | None = None,
    initial_bounds: tuple[int, int, int, int] | None = None,
    headless: bool = False,
) -> dict:
    # Maximize into the real work area: the screen fingerprint (e.g. 1080)
    # disagrees with the actual desktop by the taskbar height, and the
    # persisted window placement then hides the page bottom behind it.
    args = [
        f"--lang={profile['locale']}",
        f"--accept-lang={build_accept_lang_value(profile.get('locale'))}",
        "--hide-crash-restore-bubble",
        "--test-type",
        "--disable-blink-features=AutomationControlled",
        merge_enable_features(["Translate"]),
        *build_memory_saver_args(),
    ]
    if app_url:
        args.append(f"--app={app_url}")
        if initial_bounds is not None:
            _, _, bw, bh = initial_bounds
            args.append("--window-position=-32000,-32000")
            args.append(f"--window-size={max(320, int(bw))},{max(240, int(bh))}")
    elif not headless:
        args.append("--start-maximized")
    if profile.get("user_agent"):
        args.append(f"--user-agent={profile['user_agent']}")
    if cdp_port:
        args.append(f"--remote-debugging-port={cdp_port}")
    if ext_dir:
        args.append(f"--load-extension={ext_dir}")
    proxy = profile.get("proxy")
    kwargs: dict[str, Any] = {
        "user_data_dir": user_data_dir,
        "headless": bool(headless),
        "args": args,
        "ignore_default_args": ["--enable-automation", "--disable-extensions"],
        "accept_downloads": True,
        "locale": profile["locale"],
        "timezone_id": profile["timezone"],
    }
    if headless:
        kwargs["viewport"] = {
            "width": int(profile.get("screen_width") or 1280),
            "height": int(profile.get("screen_height") or 800),
        }
    else:
        kwargs["no_viewport"] = True
    if executable_path:
        kwargs["executable_path"] = executable_path
    if proxy_server:
        kwargs["proxy"] = {"server": proxy_server}
        args.extend(build_fail_closed_proxy_args())
    elif proxy:
        server = f"{proxy['type']}://{proxy['host']}:{proxy['port']}"
        entry: dict[str, str] = {"server": server}
        if proxy.get("username"):
            entry["username"] = proxy["username"]
            entry["password"] = proxy.get("password", "")
        kwargs["proxy"] = entry
        args.extend(build_fail_closed_proxy_args(proxy.get("host")))
    else:
        args.append("--no-proxy-server")
    return kwargs


def launch_chrome(
    profile: dict,
    data_root: Any,
    proxy_server: str | None,
    cdp_port: int | None,
    ext_dir: str | None = None,
    app_url: str | None = None,
    initial_bounds: tuple[int, int, int, int] | None = None,
    headless: bool = False,
) -> tuple[Any, Callable[[], None]]:
    user_data_dir = str(_profile_dir(data_root, profile))
    chrome_bin = find_system_chrome()
    if chrome_bin is None:
        raise RuntimeError(_CHROME_INSTALL_HINT)

    from playwright.sync_api import sync_playwright

    kwargs = _chrome_kwargs(
        profile,
        user_data_dir,
        proxy_server,
        cdp_port,
        ext_dir,
        executable_path=str(chrome_bin),
        app_url=app_url,
        initial_bounds=initial_bounds,
        headless=headless,
    )
    pw = sync_playwright().start()
    try:
        context = pw.chromium.launch_persistent_context(**kwargs)
    except Exception:
        pw.stop()
        raise
    def _close_chrome() -> None:
        try:
            context.close()
        finally:
            pw.stop()

    return context, _close_chrome


def launch_camoufox(
    profile: dict,
    data_root: Any,
    proxy_server: str | None,
    cdp_port: int | None,
    ext_dir: str | None = None,
    app_url: str | None = None,
    initial_bounds: tuple[int, int, int, int] | None = None,
    headless: bool = False,
) -> tuple[Any, Callable[[], None]]:
    # Note: Camoufox (Firefox) does not support Chromium --app mode or
    # off-screen --window-position; app_url/initial_bounds are accepted for
    # adapter signature parity and ignored here.
    try:
        from camoufox.addons import DefaultAddons
        from camoufox.sync_api import Camoufox
    except Exception as exc:
        raise RuntimeError(
            "Camoufox 未安装：pip install \"zencloak[camoufox]\" 后执行 "
            "python -m camoufox fetch"
        ) from exc
    options: dict[str, Any] = {
        "headless": bool(headless),
        "persistent_context": True,
        "user_data_dir": str(_profile_dir(data_root, profile)),
        "os": "windows",
        "locale": profile["locale"],
        # Camoufox's fingerprint engine reads timezone from its config dict,
        # not as a top-level launch option.
        "config": {"timezone": profile["timezone"]},
        "humanize": bool(profile.get("humanize")),
        # Skip bundled default addons (uBlock Origin): they require a network
        # download at first launch and expose a detectable extension ID.
        "exclude_addons": list(DefaultAddons),
    }
    proxy = profile.get("proxy")
    if proxy_server:
        options["proxy"] = {"server": proxy_server}
    elif proxy:
        options["proxy"] = {
            "server": f"{proxy['type']}://{proxy['host']}:{proxy['port']}",
            "username": proxy.get("username", ""),
            "password": proxy.get("password", ""),
        }
    cam = Camoufox(**options)
    try:
        # Camoufox is a PlaywrightContextManager: __enter__ starts Playwright
        # AND launches the browser/context; the base start() alone would only
        # start Playwright. __exit__ closes the context and stops Playwright.
        context = cam.__enter__()
    except Exception:
        try:
            cam.__exit__(None, None, None)
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass
        raise
    return context, lambda: cam.__exit__(None, None, None)


ADAPTERS: dict[str, Callable[..., tuple[Any, Callable[[], None]]]] = {
    "camoufox": launch_camoufox,
    "chrome": launch_chrome,
    "chromium": launch_chrome,
}


def launch_extra_kernel(
    kernel: str,
    profile: dict,
    data_root: Any,
    proxy_server: str | None,
    cdp_port: int | None,
    ext_dir: str | None = None,
    app_url: str | None = None,
    initial_bounds: tuple[int, int, int, int] | None = None,
    headless: bool = False,
) -> tuple[Any, Callable[[], None]]:
    adapter = ADAPTERS.get(kernel)
    if adapter is None:
        raise RuntimeError(f"未知内核：{kernel}")
    if app_url is not None or initial_bounds is not None or headless:
        return adapter(
            profile,
            data_root,
            proxy_server,
            cdp_port,
            ext_dir,
            app_url=app_url,
            initial_bounds=initial_bounds,
            headless=headless,
        )
    return adapter(profile, data_root, proxy_server, cdp_port, ext_dir)