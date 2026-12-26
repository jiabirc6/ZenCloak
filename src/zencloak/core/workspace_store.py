"""JSON-backed persistence for workspace apps and split-screen layout."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .identifiers import is_valid_id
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
_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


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
                if not any(a["id"] == aid for a in state["apps"]):
                    raise ValueError(f"未知应用 ID: {aid}")
                state["active_app_id"] = aid
            if "active_subtab" in patch and patch["active_subtab"] is not None:
                subtab = str(patch["active_subtab"])
                if subtab not in {"single", "proxy", "grid"}:
                    raise ValueError(f"未知子页签: {subtab}")
                state["active_subtab"] = subtab
            if "single_profile_id" in patch:
                val = patch["single_profile_id"]
                if val is None or val == "":
                    state["single_profile_id"] = None
                else:
                    pid = str(val).strip()
                    if not is_valid_id(pid):
                        raise ValueError(f"非法档案 ID: {pid}")
                    state["single_profile_id"] = pid
            if "grid_mode" in patch:
                raw_gm = patch["grid_mode"]
                try:
                    gm = int(raw_gm)
                except (TypeError, ValueError) as exc:
                    raise ValueError("grid_mode 必须为 2 或 4") from exc
                state["grid_mode"] = 4 if gm == 4 else 2
            if "grid_slots" in patch and isinstance(patch["grid_slots"], list):
                slots: list[str | None] = []
                for x in patch["grid_slots"][:4]:
                    if not x:
                        slots.append(None)
                    else:
                        pid = str(x).strip()
                        if not is_valid_id(pid):
                            raise ValueError(f"非法格子档案 ID: {pid}")
                        slots.append(pid)
                while len(slots) < 4:
                    slots.append(None)
                state["grid_slots"] = slots
            if "tag_filter" in patch:
                state["tag_filter"] = str(patch["tag_filter"] or "")[:40]
            self._write_unlocked(state)
            return state

    def clear_profile_refs(self, profile_id: str) -> None:
        """Remove a deleted profile ID from persisted workspace slots."""
        pid = str(profile_id or "").strip()
        if not pid:
            return
        with self._lock:
            state = self._read_unlocked()
            changed = False
            if state.get("single_profile_id") == pid:
                state["single_profile_id"] = None
                changed = True
            slots = state.get("grid_slots") or [None, None, None, None]
            new_slots = [None if s == pid else s for s in slots]
            if new_slots != slots:
                state["grid_slots"] = new_slots
                changed = True
            if changed:
                self._write_unlocked(state)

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
            raw_icon = "" if icon is None else str(icon)
            raw_color = "#138271" if color is None else str(color)
            clean_color = raw_color.strip() or "#138271"
            if not _HEX_COLOR_RE.match(clean_color):
                raise ValueError("颜色格式无效，请使用 #RRGGBB")
            entry = {
                "id": app_id,
                "name": clean_name,
                "url": clean_url,
                "icon": (raw_icon.strip() or clean_name[0].upper())[:2],
                "color": clean_color,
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
