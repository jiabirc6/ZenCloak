"""CDP window & tab helper primitives extracted from sessions.py."""

from __future__ import annotations

from typing import Any


def maximize_via_cdp(context: Any, page: Any) -> bool:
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
