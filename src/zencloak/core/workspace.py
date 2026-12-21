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
_WS_VISIBLE = 0x10000000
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
)

_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_APPWINDOW = 0x00040000

_SW_HIDE = 0
_SW_SHOW = 5
_SW_SHOWNA = 8
_SW_RESTORE = 9

_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_SHOWWINDOW = 0x0040
_HWND_TOP = 0
_GW_HWNDNEXT = 2

_BROWSER_CLASSES = {"Chrome_WidgetWin_1", "MozillaWindowClass"}


class Win32WindowBackend:
    """Direct ctypes Win32 window operations without cross-process SetParent.

    Keeps each docked browser as a top-level borderless popup owned by the
    ZenCloak main window (``GWLP_HWNDPARENT``):
      - Native TSF / IME input (Doubao IME, Microsoft Pinyin, WeChat IME, etc.)
        continues working 100% natively inside Chromium because the foreground
        window stays owned by Chromium's own process.
      - Calling ``ShowWindow(SW_HIDE)`` before applying ``WS_EX_TOOLWINDOW``
        forces Windows Explorer to drop the standalone taskbar icon immediately.
      - Strictly positions the window inside the slot bounds so Chromium's D3D
        DirectComposition surface never overlaps the workspace toolbar above.
    """

    def __init__(self) -> None:
        self._saved: dict[int, _SavedWindowStyle] = {}
        self._applied_rgn: dict[int, tuple[int, int, int, int]] = {}
        self._applied_d3d_rgn: dict[int, tuple[int, int, int, int]] = {}
        self._is_win32 = sys.platform == "win32"
        if self._is_win32:
            self._user32 = ctypes.windll.user32
            self._gdi32 = ctypes.windll.gdi32
            self._setup_signatures()
        else:
            self._user32 = None
            self._gdi32 = None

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
        u32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        u32.SetWindowRgn.restype = ctypes.c_int
        self._gdi32.CreateRectRgn.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        self._gdi32.CreateRectRgn.restype = wintypes.HRGN
        if hasattr(u32, "GetDpiForWindow"):
            u32.GetDpiForWindow.argtypes = [wintypes.HWND]
            u32.GetDpiForWindow.restype = wintypes.UINT

    def close(self) -> None:
        pass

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
        if 0 <= il <= 24 and 0 <= ir <= 24 and 0 <= ib <= 24 and 16 <= it <= 68:
            return (il, it, ir, ib)
        return (0, 0, 0, 0)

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
        if self._user32.IsZoomed(hwnd) or self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, _SW_RESTORE)

        first_dock = hwnd not in self._saved
        if first_dock:
            rect = wintypes.RECT()
            self._user32.GetWindowRect(hwnd, ctypes.byref(rect))
            self._saved[hwnd] = _SavedWindowStyle(
                style=int(self._get_long(hwnd, _GWL_STYLE)),
                exstyle=int(self._get_long(hwnd, _GWL_EXSTYLE)),
                owner=int(self._get_long(hwnd, _GWLP_HWNDPARENT)),
                rect=(int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)),
            )

        saved = self._saved[hwnd]
        target_style = (saved.style & ~_WS_FRAME_BITS) | _WS_POPUP | _WS_VISIBLE
        target_exstyle = (saved.exstyle & ~_WS_EX_APPWINDOW) | _WS_EX_TOOLWINDOW

        cur_style = int(self._get_long(hwnd, _GWL_STYLE))
        cur_exstyle = int(self._get_long(hwnd, _GWL_EXSTYLE))
        cur_owner = int(self._get_long(hwnd, _GWLP_HWNDPARENT))

        need_style = (cur_style & 0xFFFFFFFF) != (target_style & 0xFFFFFFFF)
        need_exstyle = (cur_exstyle & 0xFFFFFFFF) != (target_exstyle & 0xFFFFFFFF)
        need_owner = bool(host_hwnd and cur_owner != host_hwnd)

        if first_dock or need_exstyle or need_owner:
            # Hide before switching to WS_EX_TOOLWINDOW + Owner so Windows
            # Explorer immediately removes the standalone taskbar button.
            self._user32.ShowWindow(hwnd, _SW_HIDE)

        style_changed = False
        if need_style:
            self._set_long(hwnd, _GWL_STYLE, target_style)
            style_changed = True
        if need_exstyle:
            self._set_long(hwnd, _GWL_EXSTYLE, target_exstyle)
            style_changed = True
        if need_owner:
            self._set_long(hwnd, _GWLP_HWNDPARENT, host_hwnd)
            style_changed = True

        slot_w = max(120, int(width))
        slot_h = max(80, int(height))
        il, it, ir, ib = self._measure_app_chrome_insets(hwnd)
        win_left = int(left) - il
        win_top = int(top) - it
        win_w = slot_w + il + ir
        win_h = slot_h + it + ib

        flags = _SWP_NOACTIVATE | _SWP_SHOWWINDOW
        if style_changed or first_dock:
            flags |= _SWP_FRAMECHANGED
        self._user32.SetWindowPos(
            hwnd,
            _HWND_TOP,
            win_left,
            win_top,
            win_w,
            win_h,
            flags,
        )

        # Clip BOTH the outer Chrome_WidgetWin_1 AND its child Intermediate D3D
        # Window so Chromium's 30px --app titlebar and DirectComposition strip
        # are cleanly hidden without cross-process SetParent (keeping native
        # TSF / Doubao IME input 100% intact).
        if il or it or ir or ib:
            rgn_box = (il, it, il + slot_w, it + slot_h)
            if self._applied_rgn.get(hwnd) != rgn_box:
                rgn = self._gdi32.CreateRectRgn(*rgn_box)
                if rgn and self._user32.SetWindowRgn(hwnd, rgn, True):
                    self._applied_rgn[hwnd] = rgn_box
            d3d_hwnd = self._user32.FindWindowExW(
                hwnd, 0, "Intermediate D3D Window", None
            )
            if d3d_hwnd:
                d3d_box = (0, it, slot_w, it + slot_h)
                if self._applied_d3d_rgn.get(d3d_hwnd) != d3d_box:
                    d3d_rgn = self._gdi32.CreateRectRgn(*d3d_box)
                    if d3d_rgn and self._user32.SetWindowRgn(d3d_hwnd, d3d_rgn, True):
                        self._applied_d3d_rgn[d3d_hwnd] = d3d_box
        return True

    def hide_window(self, hwnd: int) -> None:
        if self._is_win32 and self.is_window(hwnd):
            self._user32.ShowWindow(hwnd, _SW_HIDE)

    def detach_window(self, hwnd: int) -> bool:
        if not self._is_win32 or not self.is_window(hwnd):
            self._saved.pop(hwnd, None)
            self._applied_rgn.pop(hwnd, None)
            return False
        if self._applied_rgn.pop(hwnd, None) is not None:
            self._user32.SetWindowRgn(hwnd, 0, True)
        d3d_hwnd = self._user32.FindWindowExW(
            hwnd, 0, "Intermediate D3D Window", None
        )
        if d3d_hwnd and self._applied_d3d_rgn.pop(d3d_hwnd, None) is not None:
            self._user32.SetWindowRgn(d3d_hwnd, 0, True)
        saved = self._saved.pop(hwnd, None)
        self._user32.ShowWindow(hwnd, _SW_HIDE)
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
