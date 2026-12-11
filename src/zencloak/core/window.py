"""Post-launch window normalization.

Chromium only honours --start-maximized on a profile's first run; after
that the persisted window placement wins. A placement saved against a
stale work area (taskbar height, monitor change) then resurfaces on every
launch with the page bottom behind the Windows taskbar. After each launch
the profile window is re-maximized so Windows recomputes the bounds from
the *current* work area.

The fixup runs entirely inside a PowerShell child process on purpose: an
in-process ctypes EnumWindows callback needs the GIL, and a leaked session
thread spinning pure-Python loops can starve it indefinitely. A child
process touches the window without ever taking the GIL.
"""

import ctypes
import math
import re
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import psutil

_PROFILE_ID_RE = re.compile(r"(?:^|[/\\])([0-9a-f]{12})(?:$|[/\\])", re.IGNORECASE)

_PS_SHOW = r"""
$ps = Get-CimInstance Win32_Process | Where-Object {
  $_.Name -eq 'chrome.exe' -and
  $_.CommandLine -match 'fingerprint=%(seed)d' -and
  $_.CommandLine -notmatch '--type='
}
foreach ($p in $ps) {
  $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue
  if ($proc -and $proc.MainWindowHandle -ne 0) {
    Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class ZW { [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd); }'
    [ZW]::ShowWindow($proc.MainWindowHandle, 3) | Out-Null
    Write-Output $proc.MainWindowHandle
  }
}
"""


def _show_window_via_powershell(seed: int) -> str:
    """Spawn the PowerShell fixup; returns the window handle text or ''."""
    script = _PS_SHOW.replace("%(seed)d", str(seed))
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:  # noqa: BLE001 - window fixup must never break launch
        return ""
    return (out.stdout or "").strip()


def maximize_profile_window(seed: int, timeout: float = 8.0) -> bool:
    """Maximize the profile browser's main window into the work area.

    The window handle appears a moment after launch, so poll until the
    deadline. Returns True once a window was found and maximized.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _show_window_via_powershell(seed):
            return True
        time.sleep(0.5)
    return False


def fixup_script_path() -> Path:
    """Location of the embedded PowerShell snippet (for diagnostics)."""
    return Path(__file__)


def get_work_area() -> tuple[int, int, int, int]:
    """Return the primary monitor work area ``(x, y, width, height)``."""
    if sys.platform == "win32":
        try:
            rect = wintypes.RECT()
            if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w > 0 and h > 0:
                    return (int(rect.left), int(rect.top), int(w), int(h))
        except Exception:  # noqa: BLE001 - fall back to 1080p work area
            pass
    return (0, 0, 1920, 1032)


def compute_tile_bounds(
    count: int,
    work_area: tuple[int, int, int, int],
    mode: str = "grid",
    win32_frame_comp: bool | None = None,
) -> list[dict[str, int]]:
    """Compute window bounds for ``count`` running browsers across ``work_area``."""
    if count < 1:
        return []
    origin_x, origin_y, area_w, area_h = work_area
    if mode == "split-grid" and area_w >= 1040:
        console_w = min(520, max(420, round(area_w * 0.28)), area_w - 520)
        origin_x += console_w
        area_w -= console_w

    cols = math.ceil(math.sqrt(count))
    rows = math.ceil(count / cols)
    cell_w = area_w // cols
    cell_h = area_h // rows

    use_comp = (sys.platform == "win32") if win32_frame_comp is None else win32_frame_comp
    pad_lr = 7 if use_comp else 0
    pad_bottom = 7 if use_comp else 0

    bounds: list[dict[str, int]] = []
    for idx in range(count):
        col = idx % cols
        row = idx // cols
        x = origin_x + col * cell_w
        y = origin_y + row * cell_h
        w = (origin_x + area_w - x) if col == cols - 1 else cell_w
        h = (origin_y + area_h - y) if row == rows - 1 else cell_h
        bounds.append(
            {
                "left": x - pad_lr,
                "top": y,
                "width": max(320, w + pad_lr * 2),
                "height": max(240, h + pad_bottom),
            }
        )
    return bounds


def _extract_profile_id_from_cmdline(cmdline: list[str] | None, data_root_name: str) -> str | None:
    if not cmdline:
        return None
    for arg in cmdline:
        if "--user-data-dir=" in arg:
            value = arg.split("=", 1)[1]
            match = _PROFILE_ID_RE.search(value)
            if match:
                return match.group(1).lower()
        elif data_root_name and data_root_name in arg:
            match = _PROFILE_ID_RE.search(arg)
            if match:
                return match.group(1).lower()
    return None


def collect_profile_memory(data_root: Path) -> dict[str, dict[str, float | int]]:
    """Aggregate RSS memory (MB) and process count per profile ID via psutil."""
    root_name = data_root.name
    totals: dict[str, list[int]] = {}
    for proc in psutil.process_iter(["name", "cmdline", "memory_info"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if "chrome" not in name and "chromium" not in name and "firefox" not in name:
                continue
            pid_hex = _extract_profile_id_from_cmdline(proc.info.get("cmdline"), root_name)
            if not pid_hex:
                continue
            mem = proc.info.get("memory_info")
            rss = int(mem.rss) if mem is not None else 0
            entry = totals.setdefault(pid_hex, [0, 0])
            entry[0] += rss
            entry[1] += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            continue
    return {
        pid_hex: {
            "memory_mb": round(rss_bytes / (1024 * 1024), 1),
            "processes": proc_count,
        }
        for pid_hex, (rss_bytes, proc_count) in totals.items()
    }
