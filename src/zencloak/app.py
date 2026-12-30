import argparse
import ctypes
import json
import os
import secrets
import socket
import sys
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn
import webview

from zencloak.api import create_app
from zencloak.core.lock import InstanceLock
from zencloak.core.mihomo import ProxyManager
from zencloak.core.profiles import ProfileStore
from zencloak.core.sessions import SessionManager
from zencloak.core.shutdown import configure as configure_shutdown_log
from zencloak.core.shutdown import force_exit, hard_exit, stop_everything
from zencloak.core.workspace import WorkspaceManager


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _trace_shutdown(message: str) -> None:
    """Write one line to the shutdown trace (see core.shutdown)."""
    from zencloak.core.shutdown import _trace

    _trace(message)


def _bundled_engine_dir() -> Path | None:
    """Return the packaged engine dir when the installer bundled a kernel.

    The personal build ships ``<exe dir>/engine/chromium-<version>/``;
    pointing CLOAKBROWSER_CACHE_DIR there makes cloakbrowser use it instead
    of downloading to ~/.cloakbrowser.
    """
    if not getattr(sys, "frozen", False):
        return None
    engine = Path(sys.executable).resolve().parent / "engine"
    if engine.is_dir() and any(engine.glob("chromium-*")):
        return engine
    return None


def _install_engine() -> None:
    """Download the CloakBrowser kernel (public installer post-install step)."""
    from cloakbrowser.download import ensure_binary

    try:
        path = ensure_binary()
    except Exception as exc:  # noqa: BLE001 - surface failure to installer log
        raise SystemExit(f"内核下载失败: {exc}") from exc
    raise SystemExit(0)


def _wait_until_ready(url: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url + "/api/health", timeout=1) as response:
                if response.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("ZenCloak 本地服务启动超时")


def _runtime_info_path(data_dir: Path) -> Path:
    return data_dir / "runtime" / "api.json"


def write_runtime_info(data_dir: Path, url: str, api_token: str) -> Path:
    """Publish base URL + token so the MCP server process can discover them."""
    info_path = _runtime_info_path(data_dir)
    info_path.parent.mkdir(parents=True, exist_ok=True)
    info_path.write_text(
        json.dumps({"base_url": url, "token": api_token}),
        encoding="utf-8",
    )
    return info_path


def _wake_running_instance(data_dir: Path) -> bool:
    """Ask the already-running ZenCloak instance to show its window."""
    info_path = data_dir / "runtime" / "api.json"
    if not info_path.exists():
        return False
    try:
        import httpx

        data = json.loads(info_path.read_text(encoding="utf-8"))
        resp = httpx.post(
            f"{data['base_url']}/api/window/show",
            headers={"Authorization": f"Bearer {data['token']}"},
            timeout=2.0,
        )
        return resp.status_code == 200
    except Exception:
        return False


def _show_already_running() -> None:
    try:
        ctypes.windll.user32.MessageBoxW(
            None,
            "ZenCloak 已在运行，请先关闭旧窗口再启动。",
            "ZenCloak",
            0x40,
        )
    except Exception:
        pass


def _build_tray(
    window,
    sessions,
    server,
    proxy_manager=None,
    workspace_manager=None,
    on_quit=None,
    dismissed: threading.Event | None = None,
):
    """Create a system-tray icon whose Exit item fully terminates ZenCloak."""
    try:
        import pystray
        from PIL import Image
    except Exception:
        return None

    icon_holder: list = []

    def _dismiss_tray() -> None:
        if not icon_holder:
            return
        if dismissed is not None:
            if dismissed.is_set():
                return
            dismissed.set()
        ic = icon_holder[0]
        try:
            ic.visible = False
        except Exception:
            pass
        try:
            ic.stop()
        except Exception:
            pass

    def _quit() -> None:
        # Logs on entry so a stuck exit is distinguishable from a tray click
        # that never arrived: if shutdown.log has no "tray exit" line, the
        # callback was not called at all.
        _trace_shutdown("tray Exit menu clicked")
        if on_quit is not None:
            # Return immediately from pystray's ctypes WndProc callback so
            # TrackPopupMenuEx and the tray message loop unwind cleanly.
            # Calling os._exit() synchronously inside this callback deadlocks
            # ExitProcess on Windows.
            _dismiss_tray()
            on_quit("tray exit")
            return
        if workspace_manager is not None:
            try:
                workspace_manager.close()
            except Exception:
                pass
        _dismiss_tray()
        hard_exit(sessions, proxy_manager, server)

    def _show_window() -> None:
        try:
            window.restore()
        except Exception:
            pass
        try:
            window.show()
        except Exception:
            pass
        if workspace_manager is not None:
            try:
                workspace_manager.set_tray_hidden(False)
            except Exception:
                pass

    icon_path = Path(__file__).parent / "ui" / "assets" / "zencloak-icon.png"
    try:
        image = Image.open(icon_path)
    except Exception:
        image = Image.new("RGB", (64, 64), "#0f766e")
    menu = pystray.Menu(
        pystray.MenuItem("显示 ZenCloak", lambda: _show_window(), default=True),
        pystray.MenuItem("退出 ZenCloak", lambda: _quit()),
    )
    icon = pystray.Icon("zencloak", image, "ZenCloak", menu)
    icon_holder.append(icon)
    return icon


class ApiBridge:
    """Expose the local API token to the pywebview frontend only."""

    def __init__(self, api_token: str) -> None:
        self._api_token = api_token

    def get_api_token(self) -> str:
        return self._api_token

    def getApiToken(self) -> str:
        return self._api_token


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="zencloak", description="ZenCloak 专属指纹浏览器")
    parser.add_argument("--data-dir", type=Path, default=Path.home() / ".zencloak")
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument(
        "--api-token",
        type=str,
        default=None,
        help="本地 API 访问令牌，默认每次启动随机生成",
    )
    parser.add_argument(
        "--headless-ui",
        action="store_true",
        help="只启动本地服务，不打开桌面窗口",
    )
    parser.add_argument(
        "--install-engine",
        action="store_true",
        help="下载 CloakBrowser 内核后退出（安装程序后置步骤）",
    )
    args = parser.parse_args(argv)

    if args.install_engine:
        _install_engine()

    engine_dir = _bundled_engine_dir()
    if engine_dir:
        os.environ.setdefault("CLOAKBROWSER_CACHE_DIR", str(engine_dir))

    instance_lock = InstanceLock(args.data_dir / "zencloak.lock")
    if not instance_lock.acquire():
        if _wake_running_instance(args.data_dir):
            raise SystemExit(0)
        _show_already_running()
        raise SystemExit("ZenCloak 已在运行")

    # Exit tracing starts here, before anything that can hang on shutdown.
    configure_shutdown_log(args.data_dir)
    _trace_shutdown(f"started pid={os.getpid()}")

    from zencloak.core.global_library import GlobalLibraryStore

    store = ProfileStore(args.data_dir, auto_init=True)
    global_library = GlobalLibraryStore(store.root)
    proxy_manager = ProxyManager(data_root=store.data_dir / "proxy")
    try:
        proxy_manager.sweep_orphans()
    except Exception:
        pass
    sessions = SessionManager(
        data_root=store.data_dir,
        proxy_manager=proxy_manager,
        global_library=global_library,
    )
    workspace_manager = WorkspaceManager(
        data_root=store.data_dir,
        start_watcher=not args.headless_ui,
    )
    api_token = args.api_token or secrets.token_urlsafe(32)
    app = create_app(
        store,
        sessions,
        api_token=api_token,
        proxy_manager=proxy_manager,
        workspace_manager=workspace_manager,
        manage_remote_listener=True,
    )
    port = args.port or _free_port()
    url = f"http://127.0.0.1:{port}"

    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _wait_until_ready(url)
    try:
        app.state.remote_mcp.reconcile_listener()
        app.state.remote_mcp.start_tunnel_monitor()
    except Exception:
        pass
    try:
        app.state.task_scheduler.start()
    except Exception:
        pass
    runtime_info = write_runtime_info(args.data_dir, url, api_token)

    quitting = threading.Event()
    finally_done = threading.Event()
    watchdog_cancel = threading.Event()
    tray_dismissed = threading.Event()
    quit_lock = threading.Lock()
    quit_started = False
    window_ref: list = []

    def _request_quit(source: str = "tray exit", delay: float = 0.0) -> None:
        """Initiate graceful shutdown off the caller/WndProc thread.

        Destroying the pywebview window lets ``webview.start()`` return and
        run ``main()``'s ``finally`` cleanup normally without calling
        ``os._exit(0)`` inside a Win32 callback. A watchdog using
        ``TerminateProcess`` guarantees the process still exits if WebView2 or
        COM teardown ever hangs.
        """
        nonlocal quit_started
        with quit_lock:
            if quit_started or finally_done.is_set():
                return
            quit_started = True
        _trace_shutdown(f"request_quit scheduled (source={source}, delay={delay}s)")
        quitting.set()

        def _run() -> None:
            if delay > 0:
                if finally_done.wait(timeout=delay):
                    return
            with quit_lock:
                if finally_done.is_set():
                    return
                # Start watchdog using the pre-created Event so main()'s
                # finally block can always cancel it without a race.
                cancel = watchdog_cancel

                def _watch() -> None:
                    if not cancel.wait(10.0):
                        _trace_shutdown("exit watchdog expired after 10.0s")
                        force_exit(0)

                threading.Thread(
                    target=_watch,
                    name="zencloak-exit-watchdog",
                    daemon=True,
                ).start()
            remove_tray = getattr(app.state, "remove_tray", None)
            if remove_tray is not None:
                try:
                    remove_tray()
                except Exception:
                    pass
            # Signal sessions/proxies/server to stop before detaching clip hosts.
            stop_everything(sessions, proxy_manager, server, wait=False)
            try:
                workspace_manager.close()
            except Exception:
                pass
            if window_ref:
                _trace_shutdown("calling window.destroy()")
                try:
                    window_ref[0].destroy()
                except Exception as exc:  # noqa: BLE001
                    _trace_shutdown(
                        f"window.destroy() raised {type(exc).__name__}: {exc}"
                    )

        threading.Thread(
            target=_run,
            name="zencloak-shutdown",
            daemon=True,
        ).start()

    app.state.request_quit = _request_quit

    try:
        if args.headless_ui:
            print(f"ZenCloak UI: {url}")
            print(f"API token: {api_token}")
            while thread.is_alive() and not quitting.is_set():
                time.sleep(1)
        else:
            window = webview.create_window(
                "ZenCloak",
                url,
                width=1280,
                height=860,
                min_size=(980, 640),
                background_color="#eef4f7",
                js_api=ApiBridge(api_token),
            )
            window_ref.append(window)

            def _tint_titlebar() -> None:
                if sys.platform != "win32":
                    return
                try:
                    from ctypes import wintypes

                    u32 = ctypes.WinDLL("user32", use_last_error=True)
                    u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
                    u32.FindWindowW.restype = wintypes.HWND
                    u32.GetWindowThreadProcessId.argtypes = [
                        wintypes.HWND,
                        ctypes.POINTER(wintypes.DWORD),
                    ]
                    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
                    dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
                    dwm.DwmSetWindowAttribute.argtypes = [
                        wintypes.HWND,
                        wintypes.DWORD,
                        wintypes.LPCVOID,
                        wintypes.DWORD,
                    ]
                    dwm.DwmSetWindowAttribute.restype = ctypes.c_long
                    hwnd = u32.FindWindowW(None, "ZenCloak")
                    if hwnd:
                        pid = wintypes.DWORD(0)
                        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                        if pid.value == os.getpid():
                            workspace_manager.set_host_hwnd(int(hwnd))
                            # COLORREF is 0x00BBGGRR; #eaf4f6 -> 0x00f6f4ea
                            color = ctypes.c_int(0x00F6F4EA)
                            dwm.DwmSetWindowAttribute(
                                hwnd, 35, ctypes.byref(color), ctypes.sizeof(color)
                            )
                except Exception:
                    pass

            window.events.shown += _tint_titlebar

            def _show_main_window() -> None:
                try:
                    window.restore()
                except Exception:
                    pass
                try:
                    window.show()
                except Exception:
                    pass
                try:
                    workspace_manager.set_tray_hidden(False)
                except Exception:
                    pass

            app.state.show_window = _show_main_window

            tray = _build_tray(
                window,
                sessions,
                server,
                proxy_manager,
                workspace_manager,
                on_quit=_request_quit,
                dismissed=tray_dismissed,
            )
            if tray is not None:
                def _remove_tray_icon() -> None:
                    if tray_dismissed.is_set():
                        return
                    tray_dismissed.set()
                    try:
                        tray.visible = False
                    except Exception:
                        pass
                    try:
                        tray.stop()
                    except Exception:
                        pass

                app.state.remove_tray = _remove_tray_icon
                tray.run_detached()

            def _hide_to_tray() -> bool:
                if quitting.is_set():
                    return True
                try:
                    workspace_manager.set_tray_hidden(True)
                except Exception:
                    pass
                try:
                    window.hide()
                except Exception:
                    pass
                return False

            # Closing the window hides it to the tray; use the tray Exit item
            # to fully stop ZenCloak and release the instance lock.
            window.events.closing += _hide_to_tray
            webview.start()
    finally:
        # wait=True here: this is the normal exit path, not a hard os._exit,
        # so session threads get a chance to close their browsers.
        _trace_shutdown("main finally enter")
        with quit_lock:
            finally_done.set()
        remove_tray = getattr(app.state, "remove_tray", None)
        if remove_tray is not None:
            try:
                remove_tray()
            except Exception:
                pass
        stop_everything(sessions, proxy_manager, server, wait=True)
        try:
            app.state.remote_mcp.stop_listener()
        except Exception:
            pass
        try:
            app.state.task_scheduler.stop()
        except Exception:
            pass
        try:
            app.state.synchronizer.stop()
        except Exception:
            pass
        try:
            workspace_manager.close()
        except Exception:
            pass
        thread.join(timeout=5)
        try:
            runtime_info.unlink(missing_ok=True)
        except Exception:
            pass
        instance_lock.release()
        _trace_shutdown("main finally done")
        watchdog_cancel.set()


if __name__ == "__main__":
    main()
