import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Callable
from urllib.parse import urlsplit

import cloakbrowser.browser as _cloakbrowser_browser
from cloakbrowser import launch_persistent_context

from .chromium_hardening import (
    build_accept_lang_value,
    build_fail_closed_proxy_args,
    build_memory_saver_args,
    clear_profile_caches,
    merge_enable_features,
    write_native_preferences,
)
from .consistency import lookup_ip_geo
from .downloads import attach_download_handler
from .extensions import (
    build_newtab_extension,
    cleanup_stale_newtab_extensions,
    user_extension_dirs,
)
from .health import PROBE_JS
from .launchers import launch_extra_kernel
from .models import normalize_start_url
from .proxy_runtime import allocate_ports
from .voices import build_voices_init_script
from .window import compute_tile_bounds, get_work_area, maximize_profile_window


class SessionError(RuntimeError):
    """Raised when a session cannot be started or controlled."""


_BLANK_URLS = ("about:blank", "chrome://newtab", "chrome://newtab/")
_NEWTAB_EXTENSION_DIR = "newtab-v3"

# Playwright injects Translate into its default --disable-features list,
# which overrides --enable-features=Translate. Ignore that default arg and
# re-supply the same list without Translate so browser translation works.
# Keep this list in sync with the installed Playwright version if it changes.
_PLAYWRIGHT_DEFAULT_DISABLE_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync,"
    "BoundaryEventDispatchTracksNodeRemoval,"
    "DestroyProfileOnBrowserClose,"
    "DialMediaRouteProvider,"
    "GlobalMediaControls,"
    "HttpsUpgrades,"
    "LensOverlay,"
    "MediaRouter,"
    "PaintHolding,"
    "ThirdPartyStoragePartitioning,"
    "Translate,"
    "AutoDeElevate,"
    "RenderDocument,"
    "OptimizationHints,"
    "msForceBrowserSignIn,"
    "msEdgeUpdateLaunchServicesPreferredVersion"
)
_DISABLE_FEATURES_WITHOUT_TRANSLATE = _PLAYWRIGHT_DEFAULT_DISABLE_FEATURES.replace(
    ",Translate", ""
)
# ZenCloak extras: native window-occlusion detection flips page visibility
# to hidden when another window covers CloakBrowser, throttling rAF to
# non-refresh-rate intervals (67ms etc.) that fingerprint checkers flag as
# a synthetic compositor. Disabling it keeps frames ticking while covered.
_DISABLE_FEATURES = _DISABLE_FEATURES_WITHOUT_TRANSLATE + ",CalculateNativeWinOcclusion"

if (
    f"--disable-features={_PLAYWRIGHT_DEFAULT_DISABLE_FEATURES}"
    not in _cloakbrowser_browser.IGNORE_DEFAULT_ARGS
):
    _cloakbrowser_browser.IGNORE_DEFAULT_ARGS = [
        *_cloakbrowser_browser.IGNORE_DEFAULT_ARGS,
        f"--disable-features={_PLAYWRIGHT_DEFAULT_DISABLE_FEATURES}",
    ]

# Playwright disables all extensions by default (a test-determinism
# convenience). ZenCloak users may load extensions (developer-mode unpacked
# or imported), so the default must be ignored. The ZenCloak Helper rides
# --load-extension, which Chromium loads regardless, but extensions
# registered in the profile do not survive this flag.
if "--disable-extensions" not in _cloakbrowser_browser.IGNORE_DEFAULT_ARGS:
    _cloakbrowser_browser.IGNORE_DEFAULT_ARGS = [
        *_cloakbrowser_browser.IGNORE_DEFAULT_ARGS,
        "--disable-extensions",
    ]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SessionManager:
    """Owns CloakBrowser sessions, one persistent context per profile."""

    def __init__(
        self,
        data_root: str | Path,
        launcher: Callable[..., Any] = launch_persistent_context,
        proxy_manager: Any = None,
        window_fixup: Callable[[int], bool] | None = None,
    ) -> None:
        self.data_root = Path(data_root)
        self._launcher = launcher
        self._proxy_manager = proxy_manager
        self._window_fixup = window_fixup or maximize_profile_window
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def launch(
        self,
        profile: dict,
        app_url: str | None = None,
        skip_maximize: bool = False,
        initial_bounds: tuple[int, int, int, int] | None = None,
        headless: bool = False,
    ) -> dict:
        profile_id = profile["id"]
        with self._lock:
            existing = self._sessions.get(profile_id)
            if existing and existing["status"] in {"launching", "running", "stopping"}:
                raise SessionError(f"档案 {profile['name']} 已在运行")
            session = {
                "profile_id": profile_id,
                "status": "launching",
                "started_at": _now_iso(),
                "stopped_at": None,
                "error": None,
                "stop_event": threading.Event(),
                "urls": Queue(),
                "context": None,
                "thread": None,
                "cdp_port": None,
                "closer": None,
                "app_url": app_url,
                "skip_maximize": bool(skip_maximize or app_url or headless),
                "initial_bounds": initial_bounds,
                "headless": bool(headless),
                "_suppress_new_page_hook": False,
            }
            self._sessions[profile_id] = session
        thread = threading.Thread(
            target=self._run_session, args=(profile, session), daemon=True
        )
        session["thread"] = thread
        thread.start()
        return {
            "profile_id": profile_id,
            "status": "launching",
            "started_at": session["started_at"],
            "stopped_at": None,
            "error": None,
        }

    def open_url(self, profile_id: str, url: str, background: bool = False) -> dict:
        parsed = urlsplit(url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise SessionError("仅支持 http/https URL")
        with self._lock:
            session = self._sessions.get(profile_id)
            if not session or session["status"] not in {"launching", "running"}:
                raise SessionError("档案未运行")
            item = {
                "url": url,
                "background": background,
                "event": threading.Event(),
                "opened": False,
                "page_index": None,
            }
            session["urls"].put(item)
        item["event"].wait(timeout=15)
        result = self.status(profile_id)
        if isinstance(result, dict):
            result = {
                **result,
                "opened": item["opened"],
                "page_index": item["page_index"],
            }
        return result

    @staticmethod
    def _maximize_via_cdp(context: Any, page: Any) -> bool:
        """Instant window maximization via CDP without spawning PowerShell."""
        if not hasattr(context, "new_cdp_session"):
            return False
        try:
            cdp = context.new_cdp_session(page)
            try:
                info = cdp.send("Browser.getWindowForTarget")
                window_id = info.get("windowId") if isinstance(info, dict) else None
                if window_id is not None:
                    cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": {"windowState": "maximized"}},
                    )
                    return True
            finally:
                cdp.detach()
        except Exception:  # noqa: BLE001 - fall back to PowerShell fixup
            pass
        return False

    def run_probe(self, profile_id: str, timeout: float = 30.0) -> dict:
        """Run the fingerprint probe inside the profile's browser.

        Playwright sync objects must be used from the thread that created
        them, so the probe is queued and executed by the session loop.
        """
        with self._lock:
            session = self._sessions.get(profile_id)
            if not session or session["status"] not in {"launching", "running"}:
                raise SessionError("档案未运行")
            item = {"kind": "probe", "event": threading.Event(), "result": None}
            session["urls"].put(item)
        if not item["event"].wait(timeout):
            raise SessionError("指纹探测超时")
        result = item["result"]
        if isinstance(result, Exception):
            raise SessionError(f"指纹探测失败: {result}")
        return result

    @staticmethod
    def _maximize_via_cdp(context: Any, page: Any) -> bool:
        """Instant window maximization via CDP without spawning PowerShell."""
        if not hasattr(context, "new_cdp_session"):
            return False
        try:
            cdp = context.new_cdp_session(page)
            try:
                info = cdp.send("Browser.getWindowForTarget")
                window_id = info.get("windowId") if isinstance(info, dict) else None
                if window_id is not None:
                    cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": {"windowState": "maximized"}},
                    )
                    return True
            finally:
                cdp.detach()
        except Exception:  # noqa: BLE001 - fall back to PowerShell fixup
            pass
        return False

    def run_page_op(
        self,
        profile_id: str,
        op: str,
        index: int | None = None,
        max_chars: int | None = None,
        path: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        return_snapshot: bool = True,
        bounds: dict[str, Any] | None = None,
        url: str | None = None,
        timeout: float = 30.0,
    ) -> dict:
        """Run a page operation (list/read/screenshot/snapshot/act/locate/set_bounds/reload/navigate/clear_viewport) in the session thread.

        Same threading constraint as run_probe: the session loop owns the
        Playwright context, so operations go through the work queue.
        """
        if op not in {
            "list",
            "read",
            "screenshot",
            "snapshot",
            "act",
            "locate",
            "set_bounds",
            "reload",
            "navigate",
            "clear_viewport",
        }:
            raise SessionError(f"未知页面操作: {op}")
        with self._lock:
            session = self._sessions.get(profile_id)
            if not session or session["status"] not in {"launching", "running"}:
                raise SessionError("档案未运行")
            item = {
                "kind": "page_op",
                "op": op,
                "index": index,
                "max_chars": max_chars,
                "path": path,
                "steps": steps,
                "return_snapshot": return_snapshot,
                "bounds": bounds,
                "url": url,
                "event": threading.Event(),
                "result": None,
            }
            session["urls"].put(item)
        if not item["event"].wait(timeout):
            raise SessionError("页面操作超时")
        result = item["result"]
        if isinstance(result, Exception):
            raise SessionError(f"页面操作失败: {result}")
        return result

    @staticmethod
    def _maximize_via_cdp(context: Any, page: Any) -> bool:
        """Instant window maximization via CDP without spawning PowerShell."""
        if not hasattr(context, "new_cdp_session"):
            return False
        try:
            cdp = context.new_cdp_session(page)
            try:
                info = cdp.send("Browser.getWindowForTarget")
                window_id = info.get("windowId") if isinstance(info, dict) else None
                if window_id is not None:
                    cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": {"windowState": "maximized"}},
                    )
                    return True
            finally:
                cdp.detach()
        except Exception:  # noqa: BLE001 - fall back to PowerShell fixup
            pass
        return False

    def _run_session(self, profile: dict, session: dict[str, Any]) -> None:
        try:
            proxy_server = self._start_proxy(profile)
            # Resolved after the proxy exists so the lookup exits the same way
            # the browser will, and before the launch kwargs are built so the
            # session picks up the timezone rather than the stored one.
            profile = self._resolve_auto_timezone(profile, proxy_server)
            cdp_port = allocate_ports(1)[0] if profile.get("cdp_attach") else None
            with self._lock:
                session["cdp_port"] = cdp_port
            kernel = profile.get("kernel", "cloak")
            app_url = session.get("app_url")
            initial_bounds = session.get("initial_bounds")
            if kernel in {"cloak", "chrome", "chromium"}:
                pref_kwargs: dict[str, Any] = {
                    "enforce_webrtc_fail_closed": bool(proxy_server or profile.get("proxy")),
                    "locale": profile.get("locale"),
                    "profile_name": profile.get("name"),
                }
                if app_url and initial_bounds is not None:
                    pref_kwargs["window_bounds"] = initial_bounds
                write_native_preferences(self._profile_dir(profile), **pref_kwargs)
            closer = None
            skip_maximize = bool(session.get("skip_maximize"))
            headless = bool(session.get("headless"))
            if kernel == "cloak":
                if app_url or headless:
                    launch_kwargs = self._build_launch_kwargs(
                        profile,
                        proxy_server,
                        cdp_port,
                        app_url=app_url,
                        initial_bounds=initial_bounds,
                        headless=headless,
                    )
                else:
                    launch_kwargs = self._build_launch_kwargs(
                        profile, proxy_server, cdp_port
                    )
                context = self._launcher(**launch_kwargs)
            else:
                # Camoufox is Firefox: MV3 Chromium extensions do not apply.
                if kernel in {"chrome", "chromium"}:
                    ext_dir = ",".join(
                        [self._extension_dir(profile)]
                        + user_extension_dirs(self.data_root, profile["id"])
                    )
                else:
                    ext_dir = None
                if app_url or headless:
                    context, closer = launch_extra_kernel(
                        kernel,
                        profile,
                        self.data_root,
                        proxy_server,
                        cdp_port,
                        ext_dir,
                        app_url=app_url,
                        initial_bounds=initial_bounds,
                        headless=headless,
                    )
                else:
                    context, closer = launch_extra_kernel(
                        kernel, profile, self.data_root, proxy_server, cdp_port, ext_dir
                    )
            if profile.get("spoof_voices", True):
                # The kernel does not patch speechSynthesis; rewrite the OS
                # SAPI voice list to match the profile locale.
                context.add_init_script(build_voices_init_script(profile.get("locale")))
            # Chromium names downloads with an internal UUID and drops the
            # site's filename, which leaves the file with no extension and
            # therefore unopenable. This restores it.
            attach_download_handler(context, self._downloads_dir(profile))
            with self._lock:
                session["context"] = context
                session["closer"] = closer
                session["status"] = "running"
                session["error"] = None
            if app_url:
                self._prepare_app_page(context, app_url)
            else:
                self._prepare_start_page(context, profile)
            self._open_urls_from_queue(context, session)
            # Chromium honours --start-maximized only on first run; afterwards
            # the persisted placement wins, and a placement saved against a
            # stale work area hides the page bottom behind the taskbar on
            # every launch. Re-maximize so Windows recomputes from the
            # current work area. Daemon thread: stop() joins this thread with
            # a 5s timeout and the window fixup must never delay it.
            if not skip_maximize:
                pages = list(getattr(context, "pages", []) or [])
                if not (pages and self._maximize_via_cdp(context, pages[0])) and kernel == "cloak":
                    threading.Thread(
                        target=self._window_fixup,
                        args=(profile["seed"],),
                        name=f"maximize-{profile['id']}",
                        daemon=True,
                    ).start()
            if hasattr(context, "on"):
                new_tab_url = app_url or profile.get("start_url") or "https://www.google.com"

                def _on_new_page(new_page: Any) -> None:
                    if session.get("_suppress_new_page_hook"):
                        return
                    if not skip_maximize:
                        if not self._maximize_via_cdp(context, new_page) and kernel == "cloak":
                            threading.Thread(
                                target=self._window_fixup,
                                args=(profile["seed"],),
                                name=f"maximize-page-{profile['id']}",
                                daemon=True,
                            ).start()
                    try:
                        if getattr(new_page, "url", "") in _BLANK_URLS:
                            new_page.goto(new_tab_url, wait_until="domcontentloaded")
                    except Exception:  # noqa: BLE001
                        pass

                context.on("page", _on_new_page)
            cdp = None
            while not session["stop_event"].is_set():
                if not context.browser.is_connected():
                    break
                if cdp is None:
                    try:
                        cdp = context.browser.new_browser_cdp_session()
                    except Exception:  # noqa: BLE001 - retry next tick
                        cdp = None
                if cdp is not None:
                    try:
                        self._sweep_new_tabs(cdp)
                    except Exception:  # noqa: BLE001 - session died, recreate
                        cdp = None
                self._open_urls_from_queue(context, session)
                time.sleep(0.3)
            self._close_safely(context, session.get("closer"))
            with self._lock:
                session["status"] = "stopped"
                session["stopped_at"] = _now_iso()
        except Exception as exc:  # noqa: BLE001 - surface any launcher failure to UI
            with self._lock:
                session["status"] = "error"
                session["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            self._stop_proxy(profile["id"])
            if session.get("clear_cache") and profile.get("kernel", "cloak") in {
                "cloak",
                "chrome",
                "chromium",
            }:
                clear_profile_caches(self._profile_dir(profile))

    def _open_urls_from_queue(self, context: Any, session: dict[str, Any]) -> None:
        while True:
            try:
                item = session["urls"].get_nowait()
            except Empty:
                return
            if item.get("kind") == "probe":
                item["result"] = self._execute_probe(context, session)
            elif item.get("kind") == "page_op":
                item["result"] = self._execute_page_op(context, item)
            else:
                opened, page_index = self._open_page(
                    context, item["url"], background=bool(item.get("background"))
                )
                item["opened"] = opened
                item["page_index"] = page_index
            item["event"].set()

    def _prepare_app_page(self, context: Any, app_url: str) -> None:
        """Ensure a workspace app session has at least one page on ``app_url``."""
        try:
            pages = list(context.pages)
            target_host = urlsplit(app_url).netloc.lower()
            if any(
                urlsplit(getattr(p, "url", "") or "").netloc.lower() == target_host
                for p in pages
            ):
                return
            blank_pages = [p for p in pages if getattr(p, "url", "") in _BLANK_URLS]
            if blank_pages:
                blank_pages[0].goto(app_url, wait_until="domcontentloaded", timeout=60000)
            elif pages:
                pages[0].goto(app_url, wait_until="domcontentloaded", timeout=60000)
            else:
                self._open_page(context, app_url)
        except Exception:  # noqa: BLE001 - never let app page setup kill session
            pass

    def _prepare_start_page(self, context: Any, profile: dict) -> None:
        start_url = profile.get("start_url")
        try:
            pages = list(context.pages)
            blank_pages = [p for p in pages if p.url in _BLANK_URLS]
            if start_url:
                if len(pages) == 1 and blank_pages:
                    blank_pages[0].goto(start_url, timeout=60000)
                else:
                    self._open_page(context, start_url)
                    for blank in blank_pages:
                        if len(context.pages) > 1:
                            blank.close()
            else:
                for blank in blank_pages[1:]:
                    if len(context.pages) > 1:
                        blank.close()
        except Exception:  # noqa: BLE001 - never let page setup kill the session
            if start_url:
                try:
                    if not any(p.url == start_url for p in context.pages):
                        self._open_page(context, start_url)
                except Exception:  # noqa: BLE001 - best effort fallback
                    pass

    def stop(self, profile_id: str, clear_cache: bool = False) -> dict:
        # ``status()`` acquires ``self._lock`` as well, and ``threading.Lock``
        # is not reentrant, so it must never be called while this block holds
        # the lock. Doing that deadlocked the caller outright: stop_all() walks
        # every session, reaches the first one that is not running, and hangs
        # with the lock held. That is what wedged the tray Exit and the
        # /api/shutdown route together, since neither could finish its teardown.
        should_clear_now = False
        with self._lock:
            session = self._sessions.get(profile_id)
            if session and session["status"] in {"launching", "running"}:
                if clear_cache:
                    session["clear_cache"] = True
                session["stop_event"].set()
                session["status"] = "stopping"
            elif clear_cache and (
                not session or session["status"] not in {"launching", "running", "stopping"}
            ):
                should_clear_now = True
        if should_clear_now:
            clear_profile_caches(self.profile_dir(profile_id))
        return self.status(profile_id)

    def stop_all(self, wait: bool = True) -> None:
        with self._lock:
            profile_ids = list(self._sessions)
        for profile_id in profile_ids:
            self.stop(profile_id)
        if wait:
            with self._lock:
                threads = [
                    s["thread"]
                    for s in self._sessions.values()
                    if s.get("thread") is not None
                ]
            for thread in threads:
                thread.join(timeout=5)

    def status(self, profile_id: str | None = None) -> dict | list[dict]:
        with self._lock:
            if profile_id is not None:
                session = self._sessions.get(profile_id)
                return self._snapshot(session, profile_id)
            return [self._snapshot(s, s["profile_id"]) for s in self._sessions.values()]

    def locate(self, profile_id: str) -> dict:
        """Bring the running profile browser window to the foreground."""
        return self.run_page_op(profile_id, "locate", index=0, timeout=10.0)

    def arrange_windows(self, mode: str = "grid") -> dict:
        """Tile or maximize all currently running profile browser windows."""
        if mode not in {"grid", "split-grid", "maximize"}:
            raise SessionError(f"不支持的排布模式: {mode}")
        with self._lock:
            running_ids = [
                pid
                for pid, sess in self._sessions.items()
                if sess.get("status") == "running"
            ]
        if not running_ids:
            return {"arranged": 0, "mode": mode}

        if mode == "maximize":
            arranged = 0
            for pid in running_ids:
                try:
                    res = self.run_page_op(
                        pid,
                        "set_bounds",
                        index=0,
                        bounds={"windowState": "maximized"},
                        timeout=10.0,
                    )
                    if res.get("ok"):
                        arranged += 1
                except SessionError:
                    continue
            return {"arranged": arranged, "mode": mode}

        bounds_list = compute_tile_bounds(len(running_ids), get_work_area(), mode=mode)
        arranged = 0
        for pid, bounds in zip(running_ids, bounds_list):
            try:
                res = self.run_page_op(
                    pid,
                    "set_bounds",
                    index=0,
                    bounds={"windowState": "normal", **bounds},
                    timeout=10.0,
                )
                if res.get("ok"):
                    arranged += 1
            except SessionError:
                continue
        return {"arranged": arranged, "mode": mode}

    def _snapshot(self, session: dict[str, Any] | None, profile_id: str) -> dict:
        if session is None:
            return {
                "profile_id": profile_id,
                "status": "stopped",
                "started_at": None,
                "stopped_at": None,
                "error": None,
                "cdp_endpoint": None,
            }
        port = session.get("cdp_port")
        return {
            "profile_id": profile_id,
            "status": session["status"],
            "started_at": session["started_at"],
            "stopped_at": session["stopped_at"],
            "error": session["error"],
            "cdp_endpoint": f"http://127.0.0.1:{port}" if port else None,
        }

    def profile_dir(self, profile_id: str) -> Path:
        """Resolve a profile's data directory by ID, rejecting traversal.

        The public counterpart to :meth:`_profile_dir`, for callers outside the
        session manager that need to read per-profile browser files - the
        cookie importer, for one. Going through ``_profile_dir`` from the API
        would have worked but reached past the ID validation this class exists
        to enforce, which is precisely the gap that was closed when paths
        started being built from user-supplied IDs.
        """
        return self._resolve_profile_path(profile_id)

    def _profile_dir(self, profile: dict) -> Path:
        """Resolve a profile's data directory, rejecting traversal IDs.

        Session code receives the profile dict from the API, but the ID still
        originates from a URL path parameter, so it is re-validated here rather
        than trusted. Any path built from ``profile["id"]`` must go through
        this helper.
        """
        return self._resolve_profile_path(profile["id"])

    def _downloads_dir(self, profile: dict) -> Path:
        """Where this profile's downloads go.

        A user-chosen folder wins; otherwise it falls back to the per-profile
        directory under the data root. The custom path is intentionally not
        confined to the data root - the whole point is to let people put
        downloads somewhere they can actually find, such as ``D:\\Downloads``.
        """
        custom = profile.get("download_dir")
        if custom:
            candidate = Path(custom)
            if candidate.is_absolute():
                return candidate
        return self._resolve_profile_path(profile["id"], "Downloads")

    def _resolve_profile_path(self, profile_id: str, *parts: str) -> Path:
        root = self.data_root.resolve()
        candidate = (root / profile_id).joinpath(*parts).resolve()
        if not candidate.is_relative_to(root):
            raise SessionError(f"非法档案 ID: {profile_id!r}")
        return candidate

    def _build_launch_kwargs(
        self,
        profile: dict,
        proxy_server: str | None = None,
        cdp_port: int | None = None,
        app_url: str | None = None,
        initial_bounds: tuple[int, int, int, int] | None = None,
        headless: bool = False,
    ) -> dict:
        args = [
            f"--fingerprint={profile['seed']}",
            f"--fingerprint-screen-width={profile['screen_width']}",
            f"--fingerprint-screen-height={profile['screen_height']}",
            f"--lang={profile['locale']}",
            f"--accept-lang={build_accept_lang_value(profile.get('locale'))}",
            "--hide-crash-restore-bubble",
            "--test-type",
            f"--fingerprint-locale={profile['locale']}",
            f"--disable-features={_DISABLE_FEATURES}",
            merge_enable_features(["Translate"]),
            *build_memory_saver_args(),
        ]
        if app_url:
            clean_app_url = normalize_start_url(app_url)
            parsed = urlsplit(clean_app_url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise SessionError(f"非法应用网址: {app_url!r}")
            args.append(f"--app={clean_app_url}")
            if initial_bounds is not None:
                _, _, bw, bh = initial_bounds
                # Spawn off-screen so the user never sees a full-screen flash
                # before the 30ms workspace watcher docks it borderless into
                # the target slot.
                args.append("--window-position=-32000,-32000")
                args.append(f"--window-size={max(320, int(bw))},{max(240, int(bh))}")
        elif not headless:
            args.append("--start-maximized")
        if cdp_port:
            args.append(f"--remote-debugging-port={cdp_port}")
        if profile.get("user_agent"):
            args.append(f"--user-agent={profile['user_agent']}")
        kwargs: dict[str, Any] = {
            "user_data_dir": str(self._profile_dir(profile)),
            "headless": bool(headless),
            "args": args,
            "timezone": profile["timezone"],
            "humanize": profile["humanize"],
            "human_preset": profile["human_preset"],
            "accept_downloads": True,
        }
        if headless:
            kwargs["viewport"] = {
                "width": int(profile.get("screen_width") or 1280),
                "height": int(profile.get("screen_height") or 800),
            }
        elif app_url:
            # CloakBrowser defaults to a fixed viewport when viewport is unset,
            # which clips half the page inside narrower workspace/split slots.
            # Passing None enables no_viewport=True so pages reflow cleanly.
            kwargs["viewport"] = None
        downloads_dir = self._downloads_dir(profile)
        downloads_dir.mkdir(parents=True, exist_ok=True)
        kwargs["downloads_path"] = str(downloads_dir)
        # Load the helper plus any user-imported extensions via a plain
        # --load-extension flag instead of cloakbrowser's extension_paths
        # kwarg: that kwarg also emits --disable-extensions-except, which
        # silently disables any extension the user loads afterwards
        # (developer-mode unpacked or imported). The except flag must never
        # be present or user extensions die.
        ext_dirs = [self._extension_dir(profile)]
        ext_dirs += user_extension_dirs(self.data_root, profile["id"])
        args.append(f"--load-extension={','.join(ext_dirs)}")
        proxy = profile.get("proxy")
        if proxy_server:
            kwargs["proxy"] = {"server": proxy_server}
            args.extend(build_fail_closed_proxy_args())
        elif proxy:
            proxy_dict = {
                "server": f"{proxy['type']}://{proxy['host']}:{proxy['port']}"
            }
            if proxy.get("username"):
                proxy_dict["username"] = proxy["username"]
                proxy_dict["password"] = proxy.get("password", "")
            kwargs["proxy"] = proxy_dict
            args.extend(build_fail_closed_proxy_args(proxy.get("host")))
        else:
            # Without this Chromium would silently inherit the Windows
            # system proxy; profiles with no built-in proxy must go direct.
            args.append("--no-proxy-server")
        return kwargs

    def _resolve_auto_timezone(self, profile: dict, proxy_server: str | None) -> dict:
        """Adopt the egress timezone for this session when the profile asks.

        The consistency check already told users their profile timezone did not
        match the IP they were exiting from; this is the same lookup applied
        automatically so the fix does not have to be clicked through on every
        launch.

        Deliberately best-effort. A failed lookup - no network, a proxy that
        refuses the request - must not stop a profile from launching, so the
        stored timezone is kept and the session starts anyway. The mismatch is
        left for the health report to flag, which is where it was visible
        before this option existed.
        """
        if not profile.get("auto_timezone"):
            return profile
        proxy_url = proxy_server or self._manual_proxy_url(profile)
        try:
            geo = lookup_ip_geo(proxy_url)
        except Exception:  # noqa: BLE001 - never block a launch on a geo lookup
            return profile
        egress_timezone = (geo or {}).get("timezone")
        if not egress_timezone or egress_timezone == profile.get("timezone"):
            return profile
        # Copy rather than mutate: the stored profile keeps what the user set,
        # and only this session runs on the resolved value.
        resolved = dict(profile)
        resolved["timezone"] = egress_timezone
        return resolved

    @staticmethod
    def _manual_proxy_url(profile: dict) -> str | None:
        """Build the proxy URL for a manually configured profile, if any.

        Mirrors what ``_build_launch_kwargs`` hands Playwright, so the geo
        lookup goes out over the same route the browser will use. Credentials
        are skipped: the geo providers are queried for a location, and they do
        not need to authenticate to the proxy for that, while a failure to
        authenticate would abort the lookup unnecessarily.
        """
        proxy = profile.get("proxy")
        if not profile.get("proxy_enabled") or not proxy:
            return None
        return f"{proxy['type']}://{proxy['host']}:{proxy['port']}"

    def _start_proxy(self, profile: dict) -> str | None:
        if not profile.get("proxy_enabled") or profile.get("proxy_mode") != "mihomo":
            return None
        if self._proxy_manager is None:
            raise SessionError("内置代理未启用")
        sub_id = profile.get("proxy_subscription_id")
        if not sub_id:
            raise SessionError("请先为档案选择代理订阅")
        nodes = self._proxy_manager.load_nodes(sub_id)
        handle = self._proxy_manager.start(
            profile["id"],
            nodes,
            profile.get("proxy_node"),
            cn_direct=profile.get("cn_direct", True),
        )
        return f"socks5://127.0.0.1:{handle.mixed_port}"

    def _stop_proxy(self, profile_id: str) -> None:
        if self._proxy_manager is None:
            return
        try:
            self._proxy_manager.stop(profile_id)
        except Exception:  # noqa: BLE001 - cleanup must never break session stop
            pass

    @staticmethod
    def _is_broken_new_tab(url: str) -> bool:
        """NTP host pages that spin instead of rendering.

        Only the built-in new-tab-page hosts count. The extension's own
        chrome-extension://*/newtab.html is the intended blank new tab and
        must never be swept — closing it (plus the brief window where the
        NTP host and the extension page coexist during the override) is
        what produced two tabs per + click.
        """
        return url.startswith("chrome://new-tab-page") or url.startswith(
            "chrome://newtab"
        )

    def _sweep_new_tabs(self, cdp: Any) -> None:
        """Replace spinning new-tab pages with a usable blank tab.

        Uses browser-level CDP because Playwright's ``context.pages`` does
        not include the NTP host pages — the very tabs that need fixing are
        invisible to a page-based sweep. Raises if the CDP session is dead
        so the caller can recreate it.

        Guard against runaway tab creation: only add replacement tabs when
        the closes actually took effect (e.g. under crash-restore they may
        silently fail, and blind createTarget would multiply tabs).
        """
        targets = cdp.send("Target.getTargets")["targetInfos"]
        pages = [t for t in targets if t.get("type") == "page"]
        broken = [t for t in pages if self._is_broken_new_tab(t.get("url", ""))]
        if not broken:
            return
        closed_ids: list[str] = []
        for target in broken:
            try:
                cdp.send("Target.closeTarget", {"targetId": target["targetId"]})
                closed_ids.append(target["targetId"])
            except Exception:  # noqa: BLE001 - keep closing the rest
                pass
        if not closed_ids:
            return
        time.sleep(0.15)
        after = cdp.send("Target.getTargets")["targetInfos"]
        if len([t for t in after if t.get("type") == "page"]) >= len(pages):
            return
        for _ in closed_ids:
            try:
                cdp.send("Target.createTarget", {"url": "about:blank"})
            except Exception:  # noqa: BLE001 - skip if creation fails
                pass

    def _open_page(
        self, context: Any, url: str, background: bool = False
    ) -> tuple[bool, int | None]:
        prev_page = None
        if background:
            existing = list(getattr(context, "pages", []) or [])
            for candidate in existing:
                try:
                    if candidate.evaluate("document.visibilityState === 'visible'"):
                        prev_page = candidate
                        break
                except Exception:  # noqa: BLE001
                    pass
            if prev_page is None and existing:
                prev_page = existing[0]
        try:
            page = context.new_page()
            page.goto(url, timeout=60000)
            if background and prev_page is not None:
                try:
                    prev_page.bring_to_front()
                except Exception:  # noqa: BLE001
                    pass
            pages = list(getattr(context, "pages", []) or [])
            page_index = pages.index(page) if page in pages else None
            return True, page_index
        except Exception:  # noqa: BLE001 - a dead page should not kill session
            return False, None

    def _execute_probe(
        self, context: Any, session: dict[str, Any] | None = None
    ) -> Any:
        if session is not None:
            session["_suppress_new_page_hook"] = True
        try:
            page = context.new_page()
        except Exception as exc:  # noqa: BLE001 - surfaced to run_probe caller
            if session is not None:
                session["_suppress_new_page_hook"] = False
            return exc
        try:
            last_exc: Exception | None = None
            for attempt in range(3):
                try:
                    url = getattr(page, "url", "") or ""
                    if url and url != "about:blank" and hasattr(page, "goto"):
                        page.goto("about:blank", wait_until="domcontentloaded")
                    return page.evaluate(PROBE_JS)
                except Exception as exc:  # noqa: BLE001 - retry transient nav races
                    last_exc = exc
                    msg = str(exc).lower()
                    is_nav_race = (
                        "execution context was destroyed" in msg
                        or "most likely because of a navigation" in msg
                    )
                    if not is_nav_race or attempt == 2:
                        return exc
                    time.sleep(1.0)
                    if hasattr(page, "goto"):
                        try:
                            page.goto("about:blank", wait_until="domcontentloaded")
                        except Exception:  # noqa: BLE001
                            pass
            return last_exc
        finally:
            if session is not None:
                session["_suppress_new_page_hook"] = False
            try:
                page.close()
            except Exception:  # noqa: BLE001 - page may already be gone
                pass

    def _execute_page_op(self, context: Any, item: dict[str, Any]) -> Any:
        op = item["op"]
        try:
            pages = list(context.pages)
            if op == "list":
                return [
                    {"index": position, "url": page.url, "title": page.title()}
                    for position, page in enumerate(pages)
                ]
            index = item["index"]
            if index is None or index < 0 or index >= len(pages):
                raise SessionError(f"页面不存在（共 {len(pages)} 个，索引 {index}）")
            page = pages[index]
            if op == "read":
                text = page.inner_text("body", timeout=10000)
                limit = item["max_chars"] or 12000
                return {
                    "url": page.url,
                    "title": page.title(),
                    "text": text[:limit],
                }
            if op == "snapshot":
                snap = page.locator("body").aria_snapshot()
                limit = item["max_chars"] or 12000
                return {
                    "url": page.url,
                    "title": page.title(),
                    "snapshot": snap[:limit],
                }
            if op == "act":
                return self._run_page_steps(
                    page,
                    item.get("steps") or [],
                    return_snapshot=bool(item.get("return_snapshot", True)),
                    max_chars=item["max_chars"] or 12000,
                )
            if op == "locate":
                page.bring_to_front()
                return {"ok": True}
            if op == "reload":
                page.reload(wait_until="domcontentloaded", timeout=30000)
                return {"ok": True, "url": page.url}
            if op == "navigate":
                target_url = str(item.get("url") or "").strip()
                parsed = urlsplit(target_url)
                if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                    raise SessionError("仅支持 http/https URL")
                page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                return {"ok": True, "url": page.url}
            if op == "clear_viewport":
                if hasattr(context, "new_cdp_session"):
                    cdp = context.new_cdp_session(page)
                    try:
                        cdp.send("Emulation.clearDeviceMetricsOverride")
                        return {"ok": True}
                    finally:
                        cdp.detach()
                return {"ok": False}
            if op == "set_bounds":
                bounds = item.get("bounds") or {}
                if not hasattr(context, "new_cdp_session"):
                    return {"ok": False}
                cdp = context.new_cdp_session(page)
                try:
                    info = cdp.send("Browser.getWindowForTarget")
                    window_id = info.get("windowId") if isinstance(info, dict) else None
                    if window_id is not None:
                        cdp.send(
                            "Browser.setWindowBounds",
                            {"windowId": window_id, "bounds": bounds},
                        )
                        return {"ok": True}
                finally:
                    cdp.detach()
                return {"ok": False}
            # op == "screenshot"
            if not item["path"]:
                raise SessionError("缺少截图保存路径")
            page.screenshot(path=item["path"], full_page=False)
            return {"path": item["path"]}
        except Exception as exc:  # noqa: BLE001 - surfaced to run_page_op caller
            return exc

    @staticmethod
    def _run_page_steps(
        page: Any,
        steps: list[dict[str, Any]],
        return_snapshot: bool = True,
        max_chars: int = 12000,
    ) -> dict[str, Any]:
        """Execute a sequence of page actions in a single round-trip."""
        if not steps:
            raise SessionError("steps 不能为空")
        snapshot_text: str | None = None
        for step in steps:
            if not isinstance(step, dict):
                raise SessionError("每个步骤必须是对象")
            action = str(step.get("action") or "").strip().lower()
            if action == "goto":
                url = str(step.get("url") or "").strip()
                parsed = urlsplit(url)
                if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                    raise SessionError("仅支持 http/https URL")
                page.goto(url, wait_until="domcontentloaded", timeout=15000)
            elif action == "click":
                selector = str(step.get("selector") or "").strip()
                if not selector:
                    raise SessionError("click 缺少 selector")
                page.locator(selector).first.click(timeout=10000)
            elif action == "fill":
                selector = str(step.get("selector") or "").strip()
                if not selector:
                    raise SessionError("fill 缺少 selector")
                value = "" if step.get("value") is None else str(step.get("value"))
                page.locator(selector).first.fill(value, timeout=10000)
            elif action == "press":
                key = str(step.get("key") or "").strip()
                if not key:
                    raise SessionError("press 缺少 key")
                selector = str(step.get("selector") or "").strip()
                if selector:
                    page.locator(selector).first.press(key, timeout=10000)
                else:
                    page.keyboard.press(key)
            elif action == "wait":
                selector = str(step.get("selector") or "").strip()
                ms = int(step.get("ms") or 0)
                if selector:
                    timeout_ms = min(ms if ms > 0 else 10000, 30000)
                    page.locator(selector).first.wait_for(
                        state="visible", timeout=timeout_ms
                    )
                else:
                    page.wait_for_timeout(min(max(ms, 100), 10000))
            elif action == "snapshot":
                snapshot_text = page.locator("body").aria_snapshot()[:max_chars]
            else:
                raise SessionError(f"未知页面动作: {action}")
        if return_snapshot and snapshot_text is None:
            snapshot_text = page.locator("body").aria_snapshot()[:max_chars]
        result: dict[str, Any] = {
            "url": page.url,
            "title": page.title(),
            "completed": len(steps),
        }
        if snapshot_text is not None:
            result["snapshot"] = snapshot_text
        return result

    @staticmethod
    def _maximize_via_cdp(context: Any, page: Any) -> bool:
        """Instant window maximization via CDP without spawning PowerShell."""
        if not hasattr(context, "new_cdp_session"):
            return False
        try:
            cdp = context.new_cdp_session(page)
            try:
                info = cdp.send("Browser.getWindowForTarget")
                window_id = info.get("windowId") if isinstance(info, dict) else None
                if window_id is not None:
                    cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": {"windowState": "maximized"}},
                    )
                    return True
            finally:
                cdp.detach()
        except Exception:  # noqa: BLE001 - fall back to PowerShell fixup
            pass
        return False

    def _extension_dir(self, profile: dict) -> str:
        cleanup_stale_newtab_extensions(
            profile, self.data_root, keep_dir=_NEWTAB_EXTENSION_DIR
        )
        ext_dir = build_newtab_extension(
            profile, self.data_root, dir_name=_NEWTAB_EXTENSION_DIR
        )
        return str(ext_dir)

    def _close_safely(self, context: Any, closer: Any = None) -> None:
        try:
            if closer is not None:
                closer()
            else:
                context.close()
        except Exception:  # noqa: BLE001 - already closed by user or crash
            pass
