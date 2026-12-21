"""Workspace manager: app multi-instance & split-screen window docking.

Docks real ZenCloak browser windows (CloakBrowser / official Chrome / Camoufox)
into the right-hand workspace area of the ZenCloak desktop shell without
breaking hardware fingerprint spoofing, extensions, cookies, or per-profile
Mihomo proxies.

Instead of cross-process Win32 ``SetParent`` (which causes Chromium Aura focus
locks and Chinese IME candidate-box drift), docked windows are converted to
borderless tool-style popups owned by the ZenCloak main window
(``GWLP_HWNDPARENT``). This keeps them:
  - Always above the ZenCloak window and neatly aligned to the workspace slots
  - Hidden from the Windows taskbar (single-app feel)
  - Running with their own native input queue (100% intact IME & extensions)
  - Instantly detachable back into normal standalone windows on demand.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil

from .models import normalize_start_url

DEFAULT_WORKSPACE_APPS: list[dict[str, Any]] = [
    {
        "id": "muse",
        "name": "Muse",
        "url": "https://muse.ai/",
        "icon": "M",
        "color": "#2563eb",
        "builtin": True,
    },
    {
        "id": "chatgpt",
        "name": "ChatGPT",
        "url": "https://chatgpt.com/",
        "icon": "G",
        "color": "#10a37f",
        "builtin": True,
    },
    {
        "id": "claude",
        "name": "Claude",
        "url": "https://claude.ai/",
        "icon": "C",
        "color": "#d97706",
        "builtin": True,
    },
    {
        "id": "gemini",
        "name": "Gemini",
        "url": "https://gemini.google.com/app",
        "icon": "✦",
        "color": "#4f46e5",
        "builtin": True,
    },
    {
        "id": "grok",
        "name": "X / Grok",
        "url": "https://x.com/i/grok",
        "icon": "X",
        "color": "#111827",
        "builtin": True,
    },
]

_APP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_PROFILE_ID_RE = re.compile(r"(?:^|[/\\])([0-9a-f]{12})(?:$|[/\\])", re.IGNORECASE)


def _default_workspace_state() -> dict[str, Any]:
    return {
        "apps": [dict(item) for item in DEFAULT_WORKSPACE_APPS],
        "active_app_id": "muse",
        "active_subtab": "single",  # single | proxy | grid
        "single_profile_id": None,
        "grid_mode": 2,  # 2 | 4
        "grid_slots": [None, None, None, None],
        "tag_filter": "",
    }


class WorkspaceStore:
    """JSON-backed persistence for workspace apps and split-screen layout."""

    def __init__(self, data_dir: str | Path) -> None:
        self.path = Path(data_dir) / "workspace.json"
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        with self._lock:
            return self._read_unlocked()

    def _read_unlocked(self) -> dict[str, Any]:
        base = _default_workspace_state()
        if not self.path.exists():
            return base
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - fall back to defaults on corrupt JSON
            return base
        if not isinstance(raw, dict):
            return base

        merged = dict(base)
        raw_apps = raw.get("apps")
        if isinstance(raw_apps, list) and raw_apps:
            seen: set[str] = set()
            apps: list[dict[str, Any]] = []
            for item in raw_apps:
                if not isinstance(item, dict):
                    continue
                app_id = str(item.get("id") or "").strip().lower()
                if not app_id or app_id in seen:
                    continue
                seen.add(app_id)
                apps.append(
                    {
                        "id": app_id,
                        "name": str(item.get("name") or app_id)[:32],
                        "url": str(item.get("url") or "https://muse.ai/"),
                        "icon": str(item.get("icon") or app_id[0].upper())[:2],
                        "color": str(item.get("color") or "#2563eb"),
                        "builtin": bool(item.get("builtin", False)),
                    }
                )
            if apps:
                merged["apps"] = apps

        active_app = str(raw.get("active_app_id") or "muse")
        if any(a["id"] == active_app for a in merged["apps"]):
            merged["active_app_id"] = active_app
        else:
            merged["active_app_id"] = merged["apps"][0]["id"]

        subtab = raw.get("active_subtab")
        if subtab in {"single", "proxy", "grid"}:
            merged["active_subtab"] = subtab

        single_pid = raw.get("single_profile_id")
        merged["single_profile_id"] = str(single_pid) if single_pid else None

        grid_mode = raw.get("grid_mode")
        merged["grid_mode"] = 4 if grid_mode == 4 else 2

        slots = raw.get("grid_slots")
        if isinstance(slots, list):
            normalized = [str(x) if x else None for x in slots[:4]]
            while len(normalized) < 4:
                normalized.append(None)
            merged["grid_slots"] = normalized

        merged["tag_filter"] = str(raw.get("tag_filter") or "")
        return merged

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def update_state(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self._read_unlocked()
            if "active_app_id" in patch and patch["active_app_id"]:
                aid = str(patch["active_app_id"]).strip().lower()
                if any(a["id"] == aid for a in state["apps"]):
                    state["active_app_id"] = aid
            if "active_subtab" in patch and patch["active_subtab"] in {
                "single",
                "proxy",
                "grid",
            }:
                state["active_subtab"] = patch["active_subtab"]
            if "single_profile_id" in patch:
                val = patch["single_profile_id"]
                state["single_profile_id"] = str(val) if val else None
            if "grid_mode" in patch:
                state["grid_mode"] = 4 if int(patch["grid_mode"]) == 4 else 2
            if "grid_slots" in patch and isinstance(patch["grid_slots"], list):
                slots = [str(x) if x else None for x in patch["grid_slots"][:4]]
                while len(slots) < 4:
                    slots.append(None)
                state["grid_slots"] = slots
            if "tag_filter" in patch:
                state["tag_filter"] = str(patch["tag_filter"] or "")[:40]
            self._write_unlocked(state)
            return state

    def add_app(
        self,
        name: str,
        url: str,
        icon: str | None = None,
        color: str | None = None,
    ) -> dict[str, Any]:
        clean_name = (name or "").strip()[:32]
        if not clean_name:
            raise ValueError("应用名称不能为空")
        clean_url = normalize_start_url(url)
        if not clean_url:
            raise ValueError("应用网址不能为空")
        parsed = urlsplit(clean_url)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            raise ValueError("仅支持 http/https 网址")

        with self._lock:
            state = self._read_unlocked()
            slug = re.sub(r"[^a-z0-9]+", "-", clean_name.lower()).strip("-") or "app"
            slug = slug[:24]
            existing = {a["id"] for a in state["apps"]}
            app_id = slug
            suffix = 2
            while app_id in existing or not _APP_ID_RE.match(app_id):
                app_id = f"{slug[:20]}-{suffix}"
                suffix += 1
            entry = {
                "id": app_id,
                "name": clean_name,
                "url": clean_url,
                "icon": ((icon or "").strip() or clean_name[0].upper())[:2],
                "color": (color or "#138271").strip() or "#138271",
                "builtin": False,
            }
            state["apps"].append(entry)
            self._write_unlocked(state)
            return entry

    def delete_app(self, app_id: str) -> dict[str, Any]:
        clean_id = (app_id or "").strip().lower()
        with self._lock:
            state = self._read_unlocked()
            target = next((a for a in state["apps"] if a["id"] == clean_id), None)
            if target is None:
                raise ValueError("应用不存在")
            if target.get("builtin"):
                raise ValueError("内置应用不可删除")
            state["apps"] = [a for a in state["apps"] if a["id"] != clean_id]
            if state["active_app_id"] == clean_id:
                state["active_app_id"] = state["apps"][0]["id"]
            self._write_unlocked(state)
            return state


@dataclass(frozen=True)
class SlotSpec:
    profile_id: str
    x: float
    y: float
    width: float
    height: float
    dpr: float = 1.0


@dataclass(frozen=True)
class HostGeometry:
    client_x: int
    client_y: int
    client_w: int
    client_h: int
    dpi_scale: float
    visible: bool
    iconic: bool


@dataclass
class _SavedWindowStyle:
    style: int
    exstyle: int
    owner: int
    rect: tuple[int, int, int, int]


# Win32 constants
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_GWLP_HWNDPARENT = -8

_WS_POPUP = 0x80000000
_WS_CHILD = 0x40000000
_WS_VISIBLE = 0x10000000
_WS_CLIPCHILDREN = 0x02000000
_WS_CLIPSIBLINGS = 0x04000000
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000
_WS_FRAME_BITS = (
    _WS_CAPTION
    | _WS_THICKFRAME
    | _WS_MINIMIZEBOX
    | _WS_MAXIMIZEBOX
    | _WS_SYSMENU
    | _WS_POPUP
)

_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000
_WS_EX_NOACTIVATE = 0x08000000

_WM_ACTIVATE = 0x0006
_WM_SETFOCUS = 0x0007
_WM_ERASEBKGND = 0x0014
_WM_MOUSEACTIVATE = 0x0021
_MA_ACTIVATE = 1
_WA_ACTIVE = 1
_WS_TABSTOP = 0x00010000

_SW_HIDE = 0
_SW_SHOW = 5
_SW_SHOWNA = 8
_SW_RESTORE = 9

_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040
_SWP_ASYNCWINDOWPOS = 0x4000
_HWND_TOP = 0
_GW_HWNDNEXT = 2
_PM_REMOVE = 0x0001

_BROWSER_CLASSES = {"Chrome_WidgetWin_1", "MozillaWindowClass"}


_WNDPROC_TYPE = (
    ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t,
        wintypes.HWND,
        wintypes.UINT,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    )
    if sys.platform == "win32"
    else None
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


_CLIP_HOST_CLASS = "ZenCloakClipHost"


class Win32WindowBackend:
    """Direct ctypes Win32 window operations with hardware-clipped DWM host shells.

    Each docked browser window is reparented as a ``WS_CHILD`` inside its own
    dedicated borderless ``ZenCloakClipHost`` (``WS_POPUP | WS_CLIPCHILDREN |
    WS_EX_TOOLWINDOW``) owned by the ZenCloak main window:
      - DWM hardware-clips Chromium's DirectComposition surface (``Intermediate
        D3D Window``) strictly to the slot rectangle, so the 30px ``--app``
        titlebar and 7px frame margins vanish completely and NEVER overlap the
        workspace toolbar above.
      - Hiding the browser before reparenting into a ``WS_EX_TOOLWINDOW`` clip
        host forces Windows Explorer to immediately drop the stray Chromium
        taskbar icon.
      - ``ZenCloakClipHost`` forwards ``WM_ACTIVATE`` / ``WM_SETFOCUS`` and
        attaches its thread input queue (``AttachThreadInput``) to Chromium's
        UI thread so Windows 11 TSF IMEs (Doubao IME, Microsoft Pinyin, etc.)
        commit text directly into Chromium's focused input field.
    """

    def __init__(self) -> None:
        self._saved: dict[int, _SavedWindowStyle] = {}
        self._clip_hosts: dict[int, int] = {}  # chrome_hwnd -> clip_host_hwnd
        self._clip_to_chrome: dict[int, int] = {}  # clip_host_hwnd -> chrome_hwnd
        self._attached_tids: dict[int, int] = {}  # chrome_hwnd -> chrome_tid
        self._ui_tid: int = 0
        self._class_registered: bool = False
        self._wndproc_ref: Any = None
        self._is_win32 = sys.platform == "win32"
        self._ui_queue: list[tuple[Any, threading.Event, list[Any]]] = []
        self._ui_lock = threading.Lock()
        self._ui_stop = threading.Event()
        self._ui_thread: threading.Thread | None = None
        if self._is_win32:
            self._user32 = ctypes.windll.user32
            self._kernel32 = ctypes.windll.kernel32
            self._setup_signatures()
            self._ui_thread = threading.Thread(
                target=self._ui_pump_loop,
                name="workspace-clip-ui",
                daemon=True,
            )
            self._ui_thread.start()
        else:
            self._user32 = None
            self._kernel32 = None

    def _setup_signatures(self) -> None:
        u32 = self._user32
        ptr_t = ctypes.c_ssize_t
        if hasattr(u32, "GetWindowLongPtrW"):
            self._get_long = u32.GetWindowLongPtrW
            self._set_long = u32.SetWindowLongPtrW
        else:
            self._get_long = u32.GetWindowLongW
            self._set_long = u32.SetWindowLongW
        self._get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        self._get_long.restype = ptr_t
        self._set_long.argtypes = [wintypes.HWND, ctypes.c_int, ptr_t]
        self._set_long.restype = ptr_t

        u32.IsWindow.argtypes = [wintypes.HWND]
        u32.IsWindow.restype = wintypes.BOOL
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        u32.IsIconic.argtypes = [wintypes.HWND]
        u32.IsIconic.restype = wintypes.BOOL
        u32.IsZoomed.argtypes = [wintypes.HWND]
        u32.IsZoomed.restype = wintypes.BOOL
        u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindow.restype = wintypes.BOOL
        u32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
        u32.ShowWindowAsync.restype = wintypes.BOOL
        u32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
        u32.SetParent.restype = wintypes.HWND
        u32.GetParent.argtypes = [wintypes.HWND]
        u32.GetParent.restype = wintypes.HWND
        u32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        u32.CreateWindowExW.restype = wintypes.HWND
        u32.DestroyWindow.argtypes = [wintypes.HWND]
        u32.DestroyWindow.restype = wintypes.BOOL
        u32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
            wintypes.UINT,
        ]
        u32.PeekMessageW.restype = wintypes.BOOL
        u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.TranslateMessage.restype = wintypes.BOOL
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u32.DispatchMessageW.restype = ctypes.c_ssize_t
        u32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        u32.DefWindowProcW.restype = ctypes.c_ssize_t
        u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        u32.RegisterClassExW.restype = wintypes.ATOM
        u32.SetFocus.argtypes = [wintypes.HWND]
        u32.SetFocus.restype = wintypes.HWND
        u32.PostMessageW.argtypes = [
            wintypes.HWND,
            wintypes.UINT,
            ctypes.c_size_t,
            ctypes.c_ssize_t,
        ]
        u32.PostMessageW.restype = wintypes.BOOL
        u32.AttachThreadInput.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.BOOL,
        ]
        u32.AttachThreadInput.restype = wintypes.BOOL
        self._kernel32.GetCurrentThreadId.argtypes = []
        self._kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        self._kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        self._kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
        u32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        u32.SetWindowPos.restype = wintypes.BOOL
        u32.GetTopWindow.argtypes = [wintypes.HWND]
        u32.GetTopWindow.restype = wintypes.HWND
        u32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
        u32.GetWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetClassNameW.restype = ctypes.c_int
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetWindowRect.restype = wintypes.BOOL
        u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u32.GetClientRect.restype = wintypes.BOOL
        u32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        u32.ClientToScreen.restype = wintypes.BOOL
        u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u32.FindWindowW.restype = wintypes.HWND
        u32.FindWindowExW.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
        ]
        u32.FindWindowExW.restype = wintypes.HWND
        if hasattr(u32, "GetDpiForWindow"):
            u32.GetDpiForWindow.argtypes = [wintypes.HWND]
            u32.GetDpiForWindow.restype = wintypes.UINT

    def _focus_embedded_chrome(self, clip_hwnd: int) -> None:
        chrome_hwnd = self._clip_to_chrome.get(int(clip_hwnd))
        if not chrome_hwnd or not self._user32.IsWindow(chrome_hwnd):
            return
        self._attach_chrome_input(chrome_hwnd)
        render_hwnd = self._user32.FindWindowExW(
            chrome_hwnd, 0, "Chrome_RenderWidgetHostHWND", None
        )
        target = int(render_hwnd) if render_hwnd else chrome_hwnd
        self._user32.SetFocus(target)
        self._user32.PostMessageW(chrome_hwnd, _WM_ACTIVATE, _WA_ACTIVE, 0)

    def _attach_chrome_input(self, chrome_hwnd: int) -> None:
        if not self._ui_tid or not chrome_hwnd:
            return
        if chrome_hwnd in self._attached_tids:
            return
        chrome_tid = int(
            self._user32.GetWindowThreadProcessId(chrome_hwnd, None) or 0
        )
        if chrome_tid and chrome_tid != self._ui_tid:
            if self._user32.AttachThreadInput(self._ui_tid, chrome_tid, True):
                self._attached_tids[chrome_hwnd] = chrome_tid

    def _detach_chrome_input(self, chrome_hwnd: int) -> None:
        chrome_tid = self._attached_tids.pop(chrome_hwnd, None)
        if chrome_tid and self._ui_tid and chrome_tid != self._ui_tid:
            try:
                self._user32.AttachThreadInput(self._ui_tid, chrome_tid, False)
            except Exception:  # noqa: BLE001
                pass

    def _register_clip_class(self) -> None:
        if self._class_registered or _WNDPROC_TYPE is None:
            return

        def _wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_ERASEBKGND:
                return 1
            if msg == _WM_MOUSEACTIVATE:
                self._focus_embedded_chrome(hwnd)
                return _MA_ACTIVATE
            if msg == _WM_ACTIVATE:
                if (wparam & 0xFFFF) != 0:
                    self._focus_embedded_chrome(hwnd)
                return 0
            if msg == _WM_SETFOCUS:
                self._focus_embedded_chrome(hwnd)
                return 0
            return self._user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        self._wndproc_ref = _WNDPROC_TYPE(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p)
        wc.hInstance = self._kernel32.GetModuleHandleW(None)
        wc.lpszClassName = _CLIP_HOST_CLASS
        self._user32.RegisterClassExW(ctypes.byref(wc))
        self._class_registered = True

    def _ui_pump_loop(self) -> None:
        self._ui_tid = int(self._kernel32.GetCurrentThreadId())
        self._register_clip_class()
        msg = wintypes.MSG()
        while not self._ui_stop.is_set():
            # Drain pending Win32 messages for clip-host windows
            while self._user32.PeekMessageW(ctypes.byref(msg), 0, 0, 0, _PM_REMOVE):
                self._user32.TranslateMessage(ctypes.byref(msg))
                self._user32.DispatchMessageW(ctypes.byref(msg))
            # Execute any queued host-creation / destruction callbacks
            batch: list[tuple[Any, threading.Event, list[Any]]] = []
            with self._ui_lock:
                if self._ui_queue:
                    batch = self._ui_queue
                    self._ui_queue = []
            for fn, ev, out in batch:
                try:
                    out.append(fn())
                except Exception:  # noqa: BLE001
                    out.append(None)
                finally:
                    ev.set()
            time.sleep(0.015)

        # Tear down remaining clip hosts and thread input links on shutdown
        for chrome_hwnd in list(self._attached_tids):
            self._detach_chrome_input(chrome_hwnd)
        for clip_hwnd in list(self._clip_hosts.values()):
            try:
                if self._user32.IsWindow(clip_hwnd):
                    self._user32.DestroyWindow(clip_hwnd)
            except Exception:  # noqa: BLE001
                pass
        self._clip_hosts.clear()
        self._clip_to_chrome.clear()

    def _run_on_ui_thread(self, fn: Any, timeout: float = 2.0) -> Any:
        if not self._is_win32 or self._ui_stop.is_set():
            return None
        ev = threading.Event()
        out: list[Any] = []
        with self._ui_lock:
            self._ui_queue.append((fn, ev, out))
        ev.wait(timeout=timeout)
        return out[0] if out else None

    def close(self) -> None:
        self._ui_stop.set()
        if self._ui_thread is not None:
            self._ui_thread.join(timeout=1.5)

    def is_window(self, hwnd: int | None) -> bool:
        if not self._is_win32 or not hwnd:
            return False
        return bool(self._user32.IsWindow(hwnd))

    def find_host_hwnd(self, title: str = "ZenCloak") -> int | None:
        if not self._is_win32:
            return None
        my_pid = os.getpid()
        hwnd = self._user32.GetTopWindow(0)
        fallback = None
        while hwnd:
            pid = wintypes.DWORD(0)
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == my_pid:
                length = self._user32.GetWindowTextLengthW(hwnd)
                if length > 0:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    self._user32.GetWindowTextW(hwnd, buf, length + 1)
                    if buf.value == title:
                        return int(hwnd)
                    if title in buf.value and fallback is None:
                        fallback = int(hwnd)
            hwnd = self._user32.GetWindow(hwnd, _GW_HWNDNEXT)
        if fallback:
            return fallback
        found = self._user32.FindWindowW(None, title)
        return int(found) if found else None

    def get_host_geometry(self, host_hwnd: int) -> HostGeometry | None:
        if not self._is_win32 or not host_hwnd or not self.is_window(host_hwnd):
            return None
        visible = bool(self._user32.IsWindowVisible(host_hwnd))
        iconic = bool(self._user32.IsIconic(host_hwnd))
        pt = wintypes.POINT(0, 0)
        self._user32.ClientToScreen(host_hwnd, ctypes.byref(pt))
        crect = wintypes.RECT()
        self._user32.GetClientRect(host_hwnd, ctypes.byref(crect))
        scale = 1.0
        if hasattr(self._user32, "GetDpiForWindow"):
            dpi = int(self._user32.GetDpiForWindow(host_hwnd) or 0)
            if dpi > 0:
                scale = dpi / 96.0
        return HostGeometry(
            client_x=int(pt.x),
            client_y=int(pt.y),
            client_w=max(0, int(crect.right - crect.left)),
            client_h=max(0, int(crect.bottom - crect.top)),
            dpi_scale=scale,
            visible=visible,
            iconic=iconic,
        )

    def find_profile_hwnd(
        self,
        profile_id: str,
        data_root: Path,
        known_hwnd: int | None = None,
    ) -> int | None:
        if not self._is_win32:
            return None
        if known_hwnd and self.is_window(known_hwnd):
            return known_hwnd
        pids = self._profile_browser_pids(profile_id, data_root)
        if not pids:
            return None

        hwnd = self._user32.GetTopWindow(0)
        best: tuple[int, int] | None = None
        while hwnd:
            pid = wintypes.DWORD(0)
            self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids:
                cls_buf = ctypes.create_unicode_buffer(64)
                self._user32.GetClassNameW(hwnd, cls_buf, 64)
                cls_name = cls_buf.value
                if cls_name in _BROWSER_CLASSES:
                    rect = wintypes.RECT()
                    self._user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    w = rect.right - rect.left
                    h = rect.bottom - rect.top
                    title_len = self._user32.GetWindowTextLengthW(hwnd)
                    visible = bool(self._user32.IsWindowVisible(hwnd))
                    # Ignore Chromium's 0x0 hidden message windows and tiny popups
                    if (w >= 120 and h >= 80) or (title_len > 0 and (visible or hwnd in self._saved)):
                        score = (1000 if visible else 0) + (500 if title_len > 0 else 0) + w * h
                        if best is None or score > best[0]:
                            best = (score, int(hwnd))
            hwnd = self._user32.GetWindow(hwnd, _GW_HWNDNEXT)
        return best[1] if best else None

    @staticmethod
    def _profile_browser_pids(profile_id: str, data_root: Path) -> set[int]:
        pid_target = profile_id.lower()
        root_name = data_root.name.lower()
        matched: set[int] = set()
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if "chrome" not in name and "chromium" not in name and "firefox" not in name:
                    continue
                cmdline = proc.info.get("cmdline") or []
                if any(str(arg).startswith("--type=") for arg in cmdline):
                    continue
                for arg in cmdline:
                    text = str(arg)
                    lower = text.lower()
                    if "--user-data-dir=" in lower and pid_target in lower:
                        matched.add(int(proc.info["pid"]))
                        break
                    if root_name and root_name in lower and pid_target in lower:
                        m = _PROFILE_ID_RE.search(text)
                        if m and m.group(1).lower() == pid_target:
                            matched.add(int(proc.info["pid"]))
                            break
            except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
                continue
        return matched

    def _measure_app_chrome_insets(self, hwnd: int) -> tuple[int, int, int, int]:
        """Measure Chromium's --app titlebar and side/bottom frame margins."""
        if not self._is_win32 or not self.is_window(hwnd):
            return (0, 0, 0, 0)
        render_hwnd = self._user32.FindWindowExW(
            hwnd, 0, "Chrome_RenderWidgetHostHWND", None
        )
        if not render_hwnd:
            return (0, 0, 0, 0)
        wr = wintypes.RECT()
        rr = wintypes.RECT()
        if not self._user32.GetWindowRect(hwnd, ctypes.byref(wr)):
            return (0, 0, 0, 0)
        if not self._user32.GetWindowRect(render_hwnd, ctypes.byref(rr)):
            return (0, 0, 0, 0)
        il = int(rr.left - wr.left)
        it = int(rr.top - wr.top)
        ir = int(wr.right - rr.right)
        ib = int(wr.bottom - rr.bottom)
        if 0 <= il <= 24 and 0 <= ir <= 24 and 0 <= ib <= 24 and 0 <= it <= 96:
            return (il, it, ir, ib)
        return (0, 0, 0, 0)

    def _ensure_clip_host(
        self,
        chrome_hwnd: int,
        host_hwnd: int,
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> int | None:
        existing = self._clip_hosts.get(chrome_hwnd)
        if existing and self.is_window(existing):
            return existing

        def _create() -> int | None:
            ex_style = _WS_EX_TOOLWINDOW
            style = _WS_POPUP | _WS_CLIPCHILDREN | _WS_CLIPSIBLINGS | _WS_VISIBLE
            hinst = self._kernel32.GetModuleHandleW(None)
            clip = self._user32.CreateWindowExW(
                ex_style,
                _CLIP_HOST_CLASS if self._class_registered else "Static",
                "",
                style,
                int(left),
                int(top),
                max(120, int(width)),
                max(80, int(height)),
                int(host_hwnd) if host_hwnd else 0,
                0,
                hinst,
                None,
            )
            return int(clip) if clip else None

        clip_hwnd = self._run_on_ui_thread(_create)
        if clip_hwnd:
            self._clip_hosts[chrome_hwnd] = clip_hwnd
            self._clip_to_chrome[clip_hwnd] = chrome_hwnd
        return clip_hwnd

    def _destroy_clip_host(self, chrome_hwnd: int) -> None:
        clip_hwnd = self._clip_hosts.pop(chrome_hwnd, None)
        if clip_hwnd:
            self._clip_to_chrome.pop(clip_hwnd, None)

        def _destroy() -> None:
            self._detach_chrome_input(chrome_hwnd)
            if clip_hwnd and self._user32.IsWindow(clip_hwnd):
                self._user32.DestroyWindow(clip_hwnd)

        self._run_on_ui_thread(_destroy)

    def dock_window(
        self,
        hwnd: int,
        host_hwnd: int,
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> bool:
        if not self._is_win32 or not self.is_window(hwnd):
            return False

        slot_w = max(120, int(width))
        slot_h = max(80, int(height))

        clip_hwnd = self._ensure_clip_host(
            hwnd, host_hwnd, left, top, slot_w, slot_h
        )
        if not clip_hwnd:
            return False

        # Ensure clip_host is owned by ZenCloak main window and positioned
        # strictly on the slot rectangle.
        if host_hwnd:
            cur_clip_owner = int(self._get_long(clip_hwnd, _GWLP_HWNDPARENT))
            if cur_clip_owner != host_hwnd:
                self._set_long(clip_hwnd, _GWLP_HWNDPARENT, host_hwnd)

        first_dock = hwnd not in self._saved
        if first_dock:
            if self._user32.IsZoomed(hwnd) or self._user32.IsIconic(hwnd):
                self._user32.ShowWindow(hwnd, _SW_RESTORE)
            rect = wintypes.RECT()
            self._user32.GetWindowRect(hwnd, ctypes.byref(rect))
            self._saved[hwnd] = _SavedWindowStyle(
                style=int(self._get_long(hwnd, _GWL_STYLE)),
                exstyle=int(self._get_long(hwnd, _GWL_EXSTYLE)),
                owner=int(self._get_long(hwnd, _GWLP_HWNDPARENT)),
                rect=(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
            )

        already_child = int(self._user32.GetParent(hwnd) or 0) == clip_hwnd
        if not already_child:
            # Hide before switching style + SetParent so Windows Explorer
            # immediately removes the standalone Chromium taskbar button.
            self._user32.ShowWindow(hwnd, _SW_HIDE)
            saved = self._saved[hwnd]
            child_style = (
                (saved.style & ~_WS_FRAME_BITS)
                | _WS_CHILD
                | _WS_VISIBLE
                | _WS_TABSTOP
                | _WS_CLIPSIBLINGS
            )
            child_exstyle = (saved.exstyle & ~_WS_EX_APPWINDOW) | _WS_EX_TOOLWINDOW
            self._set_long(hwnd, _GWL_STYLE, child_style)
            self._set_long(hwnd, _GWL_EXSTYLE, child_exstyle)
            self._user32.SetParent(hwnd, clip_hwnd)
            # Attach clip_host UI thread input queue to Chromium's UI thread so
            # Windows 11 TSF IMEs (Doubao / MS Pinyin) commit text properly.
            self._run_on_ui_thread(lambda: self._attach_chrome_input(hwnd))

        # Position and show the hardware-clipping container asynchronously so
        # cross-thread child windows never deadlock on SendMessage.
        self._user32.SetWindowPos(
            clip_hwnd,
            _HWND_TOP,
            int(left),
            int(top),
            slot_w,
            slot_h,
            _SWP_NOACTIVATE | _SWP_SHOWWINDOW | _SWP_ASYNCWINDOWPOS,
        )
        if not self._user32.IsWindowVisible(clip_hwnd):
            self._user32.ShowWindowAsync(clip_hwnd, _SW_SHOWNA)

        # Position Chromium inside clip_host offset negatively by its --app
        # titlebar/frame insets so DWM clips them cleanly to 0px outside slot.
        il, it, ir, ib = self._measure_app_chrome_insets(hwnd)
        flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW
        if not already_child:
            flags |= _SWP_FRAMECHANGED
        self._user32.SetWindowPos(
            hwnd,
            _HWND_TOP,
            -il,
            -it,
            slot_w + il + ir,
            slot_h + it + ib,
            flags,
        )

        # On first reparent Chromium may recompute its non-client insets after
        # receiving WM_STYLECHANGED; re-measure once and snap immediately.
        if not already_child:
            il2, it2, ir2, ib2 = self._measure_app_chrome_insets(hwnd)
            if (il2, it2, ir2, ib2) != (il, it, ir, ib):
                self._user32.SetWindowPos(
                    hwnd,
                    _HWND_TOP,
                    -il2,
                    -it2,
                    slot_w + il2 + ir2,
                    slot_h + it2 + ib2,
                    _SWP_NOACTIVATE | _SWP_SHOWWINDOW,
                )
        return True

    def hide_window(self, hwnd: int) -> None:
        if not self._is_win32:
            return
        clip_hwnd = self._clip_hosts.get(hwnd)
        if clip_hwnd and self.is_window(clip_hwnd):
            self._user32.ShowWindowAsync(clip_hwnd, _SW_HIDE)
        elif self.is_window(hwnd):
            self._user32.ShowWindowAsync(hwnd, _SW_HIDE)

    def detach_window(self, hwnd: int) -> bool:
        if not self._is_win32 or not self.is_window(hwnd):
            self._saved.pop(hwnd, None)
            self._destroy_clip_host(hwnd)
            return False
        saved = self._saved.pop(hwnd, None)
        self._user32.ShowWindow(hwnd, _SW_HIDE)
        self._user32.SetParent(hwnd, 0)
        self._destroy_clip_host(hwnd)
        if saved is not None:
            self._set_long(hwnd, _GWL_STYLE, saved.style | _WS_VISIBLE)
            self._set_long(hwnd, _GWL_EXSTYLE, saved.exstyle)
            self._set_long(hwnd, _GWLP_HWNDPARENT, saved.owner)
            l, t, r, b = saved.rect
            w = max(900, r - l)
            h = max(650, b - t)
            self._user32.SetWindowPos(
                hwnd,
                _HWND_TOP,
                max(40, l),
                max(40, t),
                w,
                h,
                _SWP_FRAMECHANGED | _SWP_SHOWWINDOW,
            )
            self._user32.ShowWindow(hwnd, _SW_SHOW)
        else:
            self._user32.ShowWindow(hwnd, _SW_SHOW)
        return True


def compute_physical_rect(
    slot: SlotSpec, geom: HostGeometry
) -> tuple[int, int, int, int]:
    """Translate a frontend CSS rect into Win32 physical screen pixels."""
    scale = geom.dpi_scale if geom.dpi_scale > 0 else (slot.dpr if slot.dpr > 0 else 1.0)
    left = geom.client_x + round(slot.x * scale)
    top = geom.client_y + round(slot.y * scale)
    width = max(120, round(slot.width * scale))
    height = max(80, round(slot.height * scale))
    return (left, top, width, height)


class WorkspaceManager:
    """Coordinates docked browser windows with the ZenCloak host window."""

    def __init__(
        self,
        data_root: str | Path,
        backend: Win32WindowBackend | None = None,
        start_watcher: bool = True,
    ) -> None:
        self.data_root = Path(data_root)
        self._backend = backend or Win32WindowBackend()
        self._lock = threading.Lock()
        self._host_hwnd: int | None = None
        self._slots: dict[str, SlotSpec] = {}
        self._docked_hwnds: dict[str, int] = {}
        self._dock_settle_until: dict[str, float] = {}
        self._hidden: bool = True
        self._tray_hidden: bool = False
        self._last_geom: HostGeometry | None = None
        self._stop_event = threading.Event()
        self._watcher: threading.Thread | None = None
        if start_watcher:
            self._watcher = threading.Thread(
                target=self._watch_loop,
                name="workspace-sync",
                daemon=True,
            )
            self._watcher.start()

    def set_host_hwnd(self, hwnd: int | None) -> None:
        with self._lock:
            self._host_hwnd = int(hwnd) if hwnd else None

    def _resolve_host_hwnd_unlocked(self) -> int | None:
        if self._host_hwnd and self._backend.is_window(self._host_hwnd):
            return self._host_hwnd
        found = self._backend.find_host_hwnd("ZenCloak")
        self._host_hwnd = found
        return found

    def resolve_launch_bounds(
        self,
        slot: dict[str, Any] | None,
    ) -> tuple[int, int, int, int] | None:
        """Compute physical screen bounds for an incoming slot and pre-register it."""
        if not isinstance(slot, dict):
            return None
        pid = str(slot.get("profile_id") or "").strip()
        w = float(slot.get("width") or 0)
        h = float(slot.get("height") or 0)
        if not pid or w < 40 or h < 40:
            return None
        spec = SlotSpec(
            profile_id=pid,
            x=float(slot.get("x") or 0),
            y=float(slot.get("y") or 0),
            width=w,
            height=h,
            dpr=float(slot.get("dpr") or 1.0),
        )
        with self._lock:
            self._slots[pid] = spec
            self._hidden = False
            host_hwnd = self._resolve_host_hwnd_unlocked()
            geom = self._backend.get_host_geometry(host_hwnd) if host_hwnd else None
            if geom is None:
                scale = spec.dpr if spec.dpr > 0 else 1.0
                return (
                    round(spec.x * scale),
                    round(spec.y * scale),
                    max(320, round(spec.width * scale)),
                    max(240, round(spec.height * scale)),
                )
            return compute_physical_rect(spec, geom)

    def sync_layout(
        self,
        slots: list[dict[str, Any]],
        hidden: bool = False,
    ) -> dict[str, Any]:
        parsed: dict[str, SlotSpec] = {}
        for item in slots or []:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("profile_id") or "").strip()
            if not pid:
                continue
            w = float(item.get("width") or 0)
            h = float(item.get("height") or 0)
            if w < 40 or h < 40:
                continue
            parsed[pid] = SlotSpec(
                profile_id=pid,
                x=float(item.get("x") or 0),
                y=float(item.get("y") or 0),
                width=w,
                height=h,
                dpr=float(item.get("dpr") or 1.0),
            )

        with self._lock:
            self._slots = parsed
            self._hidden = bool(hidden) or not parsed
            return self._apply_unlocked()

    def hide_all(self) -> dict[str, Any]:
        with self._lock:
            self._hidden = True
            return self._apply_unlocked()

    def set_tray_hidden(self, hidden: bool) -> dict[str, Any]:
        """Hide/restore docked windows when the host hides to or returns from tray."""
        with self._lock:
            self._tray_hidden = bool(hidden)
            return self._apply_unlocked()

    def detach(self, profile_id: str) -> dict[str, Any]:
        pid = str(profile_id or "").strip()
        with self._lock:
            self._slots.pop(pid, None)
            hwnd = self._docked_hwnds.pop(pid, None)
            if hwnd is None:
                hwnd = self._backend.find_profile_hwnd(pid, self.data_root)
            detached = self._backend.detach_window(hwnd) if hwnd else False
            return {"ok": True, "profile_id": pid, "detached": detached}

    def forget_profile(self, profile_id: str) -> None:
        pid = str(profile_id or "").strip()
        with self._lock:
            self._slots.pop(pid, None)
            hwnd = self._docked_hwnds.pop(pid, None)
            if hwnd is not None:
                cleanup = getattr(self._backend, "_destroy_clip_host", None)
                if callable(cleanup):
                    cleanup(hwnd)

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "hidden": self._hidden,
                "active_slots": list(self._slots.keys()),
                "docked": [
                    pid
                    for pid, hwnd in self._docked_hwnds.items()
                    if self._backend.is_window(hwnd)
                ],
                "host_ready": bool(self._resolve_host_hwnd_unlocked()),
            }

    def close(self) -> None:
        self._stop_event.set()
        if self._watcher is not None:
            self._watcher.join(timeout=1.5)
        with self._lock:
            for hwnd in list(self._docked_hwnds.values()):
                try:
                    self._backend.hide_window(hwnd)
                except Exception:  # noqa: BLE001
                    pass
            self._docked_hwnds.clear()
            self._slots.clear()
        close_backend = getattr(self._backend, "close", None)
        if callable(close_backend):
            try:
                close_backend()
            except Exception:  # noqa: BLE001
                pass

    def _apply_unlocked(self) -> dict[str, Any]:
        # Clean dead HWNDs first
        dead = [
            (pid, hwnd)
            for pid, hwnd in self._docked_hwnds.items()
            if not self._backend.is_window(hwnd)
        ]
        cleanup = getattr(self._backend, "_destroy_clip_host", None)
        for pid, hwnd in dead:
            self._docked_hwnds.pop(pid, None)
            if callable(cleanup):
                cleanup(hwnd)

        host_hwnd = self._resolve_host_hwnd_unlocked()
        geom = self._backend.get_host_geometry(host_hwnd) if host_hwnd else None
        self._last_geom = geom

        should_hide = (
            self._hidden
            or self._tray_hidden
            or not self._slots
            or geom is None
            or not geom.visible
            or geom.iconic
        )
        if should_hide:
            for hwnd in self._docked_hwnds.values():
                self._backend.hide_window(hwnd)
            return {
                "ok": True,
                "hidden": True,
                "docked": [],
                "pending": list(self._slots.keys()) if not self._hidden else [],
            }

        # Hide docked profiles that are not currently visible in any slot
        for pid, hwnd in self._docked_hwnds.items():
            if pid not in self._slots:
                self._backend.hide_window(hwnd)

        docked_now: list[str] = []
        pending: list[str] = []
        for pid, slot in self._slots.items():
            hwnd = self._backend.find_profile_hwnd(
                pid, self.data_root, known_hwnd=self._docked_hwnds.get(pid)
            )
            if not hwnd:
                pending.append(pid)
                continue
            is_new = self._docked_hwnds.get(pid) != hwnd
            self._docked_hwnds[pid] = hwnd
            if is_new:
                self._dock_settle_until[pid] = time.monotonic() + 2.0
            left, top, width, height = compute_physical_rect(slot, geom)
            if self._backend.dock_window(hwnd, host_hwnd, left, top, width, height):
                docked_now.append(pid)
            else:
                pending.append(pid)

        return {
            "ok": True,
            "hidden": False,
            "docked": docked_now,
            "pending": pending,
        }

    def _watch_loop(self) -> None:
        while not self._stop_event.is_set():
            interval = 0.15
            try:
                with self._lock:
                    if not self._hidden and not self._tray_hidden and self._slots:
                        interval = 0.03
                        host_hwnd = self._resolve_host_hwnd_unlocked()
                        geom = (
                            self._backend.get_host_geometry(host_hwnd)
                            if host_hwnd
                            else None
                        )
                        missing_any = any(
                            pid not in self._docked_hwnds
                            or not self._backend.is_window(self._docked_hwnds[pid])
                            for pid in self._slots
                        )
                        now = time.monotonic()
                        settling = any(
                            self._dock_settle_until.get(pid, 0.0) > now
                            for pid in self._slots
                        )
                        if geom != self._last_geom or missing_any or settling:
                            self._apply_unlocked()
            except Exception:  # noqa: BLE001 - watcher must never die
                pass
            self._stop_event.wait(interval)
