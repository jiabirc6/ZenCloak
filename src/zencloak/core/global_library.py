"""Global Chromium extension library & bookmark templates shared across profiles."""

from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .extensions import (
    USER_EXTENSION_PREFIX,
    _pinned_key_from_crx,
    _resolve_display_name,
    _safe_dir_name,
    _safe_extract_crx_zip,
    parse_store_extension_id,
)
from .identifiers import resolve_within


def _chrome_timestamp_us() -> str:
    """Chromium bookmark timestamp: microseconds since 1601-01-01 UTC."""
    return str(int((time.time() + 11644473600) * 1_000_000))


def _normalize_tags(raw: list[str] | str | None) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = raw.replace("，", ",").split(",")
    elif isinstance(raw, list):
        items = [str(x) for x in raw]
    else:
        raise ValueError("tags 必须是数组或逗号分隔字符串")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        clean = item.strip()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


class GlobalLibraryStore:
    """Manages globally shared Chromium extensions and default bookmark templates."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.ext_root = self.root / "global_extensions"
        self.config_path = self.root / "data" / "global_library.json"
        self._lock = threading.RLock()

    def _read_unlocked(self) -> dict[str, Any]:
        if not self.config_path.exists():
            return {"extensions": {}, "bookmarks": []}
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"extensions": {}, "bookmarks": []}
        if not isinstance(raw, dict):
            return {"extensions": {}, "bookmarks": []}
        exts = raw.get("extensions")
        bms = raw.get("bookmarks")
        return {
            "extensions": exts if isinstance(exts, dict) else {},
            "bookmarks": bms if isinstance(bms, list) else [],
        }

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.config_path)

    def list_extensions(self) -> list[dict[str, Any]]:
        with self._lock:
            cfg = self._read_unlocked()
            meta_map = cfg["extensions"]
            if not self.ext_root.exists():
                return []
            items: list[dict[str, Any]] = []
            for child in sorted(self.ext_root.iterdir()):
                if not (child.is_dir() and child.name.startswith(USER_EXTENSION_PREFIX)):
                    continue
                manifest_path = child / "manifest.json"
                if not manifest_path.exists():
                    continue
                try:
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    continue
                if not isinstance(manifest, dict):
                    continue
                meta = meta_map.get(child.name) or {}
                scope = meta.get("scope") if meta.get("scope") in {"all", "tags", "none"} else "all"
                items.append(
                    {
                        "id": child.name,
                        "name": _resolve_display_name(manifest, child),
                        "version": str(manifest.get("version", "")),
                        "dir": str(child),
                        "enabled": bool(meta.get("enabled", True)),
                        "scope": scope,
                        "tags": list(meta.get("tags") or []),
                    }
                )
            return items

    def import_extension(
        self,
        source: str | Path,
        *,
        scope: str = "all",
        tags: list[str] | str | None = None,
        store_id: str | None = None,
    ) -> dict[str, Any]:
        if scope not in {"all", "tags", "none"}:
            raise ValueError("scope 仅支持 all / tags / none")
        clean_tags = _normalize_tags(tags)
        src = Path(source).expanduser()
        if not src.exists():
            raise ValueError("路径不存在")

        with self._lock:
            self.ext_root.mkdir(parents=True, exist_ok=True)
            crx_bytes: bytes | None = None
            if src.is_dir():
                if not (src / "manifest.json").exists():
                    raise ValueError("所选目录没有 manifest.json，不是有效的未打包扩展")
                dest = self.ext_root / _safe_dir_name(src.name)
                if dest.exists():
                    raise ValueError(f"全局扩展 {dest.name} 已存在，请先删除旧版本再导入")
                shutil.copytree(src, dest)
            elif src.suffix.lower() == ".crx":
                crx_bytes = src.read_bytes()
                if not crx_bytes.startswith(b"Cr24"):
                    raise ValueError("不是有效的 .crx 文件（缺少 Cr24 头）")
                zip_start = crx_bytes.find(b"PK\x03\x04")
                if zip_start < 0:
                    raise ValueError(".crx 内没有找到安装包数据")
                dest = self.ext_root / _safe_dir_name(src.stem)
                if dest.exists():
                    raise ValueError(f"全局扩展 {dest.name} 已存在，请先删除旧版本再导入")
                _safe_extract_crx_zip(crx_bytes[zip_start:], dest)
                if not (dest / "manifest.json").exists():
                    shutil.rmtree(dest, ignore_errors=True)
                    raise ValueError(".crx 解压后没有 manifest.json，无法导入")
            else:
                raise ValueError("请选择未打包扩展目录或 .crx 文件")

            try:
                manifest = json.loads((dest / "manifest.json").read_text(encoding="utf-8-sig"))
            except ValueError:
                manifest = None
            if not isinstance(manifest, dict):
                shutil.rmtree(dest, ignore_errors=True)
                raise ValueError("manifest.json 内容无效")

            if "key" not in manifest and crx_bytes is not None:
                expected = parse_store_extension_id(store_id)
                if expected:
                    pinned = _pinned_key_from_crx(crx_bytes, expected)
                    if pinned:
                        manifest["key"] = pinned
                        (dest / "manifest.json").write_text(
                            json.dumps(manifest, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )

            cfg = self._read_unlocked()
            cfg["extensions"][dest.name] = {
                "enabled": True,
                "scope": scope,
                "tags": clean_tags,
            }
            self._write_unlocked(cfg)
            return {
                "id": dest.name,
                "name": _resolve_display_name(manifest, dest),
                "version": str(manifest.get("version", "")),
                "dir": str(dest),
                "enabled": True,
                "scope": scope,
                "tags": clean_tags,
            }

    def update_extension(
        self,
        ext_id: str,
        *,
        enabled: bool | None = None,
        scope: str | None = None,
        tags: list[str] | str | None = None,
    ) -> dict[str, Any]:
        if not ext_id.startswith(USER_EXTENSION_PREFIX) or "/" in ext_id or "\\" in ext_id:
            raise ValueError("无效的扩展 ID")
        with self._lock:
            dest = resolve_within(self.ext_root, ext_id)
            if not dest.is_dir():
                raise KeyError("全局扩展不存在")
            cfg = self._read_unlocked()
            meta = dict(cfg["extensions"].get(ext_id) or {"enabled": True, "scope": "all", "tags": []})
            if enabled is not None:
                meta["enabled"] = bool(enabled)
            if scope is not None:
                if scope not in {"all", "tags", "none"}:
                    raise ValueError("scope 仅支持 all / tags / none")
                meta["scope"] = scope
            if tags is not None:
                meta["tags"] = _normalize_tags(tags)
            cfg["extensions"][ext_id] = meta
            self._write_unlocked(cfg)
            for item in self.list_extensions():
                if item["id"] == ext_id:
                    return item
            raise KeyError("全局扩展不存在")

    def remove_extension(self, ext_id: str) -> None:
        if not ext_id.startswith(USER_EXTENSION_PREFIX) or "/" in ext_id or "\\" in ext_id:
            raise ValueError("无效的扩展 ID")
        with self._lock:
            dest = resolve_within(self.ext_root, ext_id)
            if not dest.is_dir():
                raise KeyError("全局扩展不存在")
            shutil.rmtree(dest)
            cfg = self._read_unlocked()
            cfg["extensions"].pop(ext_id, None)
            self._write_unlocked(cfg)

    def matching_extension_dirs(self, profile: dict[str, Any]) -> list[str]:
        profile_tags = {str(t).strip() for t in (profile.get("tags") or []) if str(t).strip()}
        dirs: list[str] = []
        for ext in self.list_extensions():
            if not ext.get("enabled"):
                continue
            scope = ext.get("scope", "all")
            if scope == "all":
                dirs.append(ext["dir"])
            elif scope == "tags":
                ext_tags = set(ext.get("tags") or [])
                if ext_tags and (profile_tags & ext_tags):
                    dirs.append(ext["dir"])
        return dirs

    def get_bookmarks(self) -> list[dict[str, str]]:
        with self._lock:
            cfg = self._read_unlocked()
            out: list[dict[str, str]] = []
            for item in cfg["bookmarks"]:
                if isinstance(item, dict) and item.get("url"):
                    out.append(
                        {
                            "title": str(item.get("title") or item["url"])[:80],
                            "url": str(item["url"]),
                        }
                    )
            return out

    def set_bookmarks(self, items: list[dict[str, Any]]) -> list[dict[str, str]]:
        if not isinstance(items, list):
            raise ValueError("bookmarks 必须是数组")
        cleaned: list[dict[str, str]] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise ValueError(f"书签 URL 非法（仅支持 http/https）: {url}")
            if url in seen:
                continue
            seen.add(url)
            title = " ".join(str(item.get("title") or parsed.netloc).split()).strip()[:80]
            cleaned.append({"title": title or parsed.netloc, "url": url})
        with self._lock:
            cfg = self._read_unlocked()
            cfg["bookmarks"] = cleaned
            self._write_unlocked(cfg)
        return cleaned

    def sync_bookmarks_to_profile(self, profile_dir: Path) -> int:
        """Merge missing template bookmarks into Chromium's Default/Bookmarks file."""
        templates = self.get_bookmarks()
        if not templates:
            return 0
        bm_path = Path(profile_dir) / "Default" / "Bookmarks"
        bm_path.parent.mkdir(parents=True, exist_ok=True)
        now_us = _chrome_timestamp_us()
        if bm_path.exists():
            try:
                data = json.loads(bm_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return 0
        else:
            data = {
                "checksum": "",
                "roots": {
                    "bookmark_bar": {
                        "children": [],
                        "date_added": now_us,
                        "date_last_used": "0",
                        "date_modified": now_us,
                        "guid": str(uuid.uuid4()),
                        "id": "1",
                        "name": "Bookmarks bar",
                        "type": "folder",
                    },
                    "other": {
                        "children": [],
                        "date_added": now_us,
                        "date_last_used": "0",
                        "date_modified": "0",
                        "guid": str(uuid.uuid4()),
                        "id": "2",
                        "name": "Other bookmarks",
                        "type": "folder",
                    },
                    "synced": {
                        "children": [],
                        "date_added": now_us,
                        "date_last_used": "0",
                        "date_modified": "0",
                        "guid": str(uuid.uuid4()),
                        "id": "3",
                        "name": "Mobile bookmarks",
                        "type": "folder",
                    },
                },
                "version": 1,
            }

        bar = ((data.get("roots") or {}).get("bookmark_bar")) if isinstance(data, dict) else None
        if not isinstance(bar, dict) or not isinstance(bar.get("children"), list):
            return 0

        existing_urls: set[str] = set()
        max_id = 3

        def _walk(nodes: list[dict[str, Any]]) -> None:
            nonlocal max_id
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                try:
                    max_id = max(max_id, int(node.get("id") or 0))
                except (TypeError, ValueError):
                    pass
                if node.get("type") == "url" and node.get("url"):
                    existing_urls.add(str(node["url"]))
                elif isinstance(node.get("children"), list):
                    _walk(node["children"])

        for root_node in (data.get("roots") or {}).values():
            if isinstance(root_node, dict) and isinstance(root_node.get("children"), list):
                _walk(root_node["children"])

        added = 0
        for tpl in templates:
            if tpl["url"] in existing_urls:
                continue
            max_id += 1
            bar["children"].append(
                {
                    "date_added": now_us,
                    "date_last_used": "0",
                    "guid": str(uuid.uuid4()),
                    "id": str(max_id),
                    "name": tpl["title"],
                    "type": "url",
                    "url": tpl["url"],
                }
            )
            existing_urls.add(tpl["url"])
            added += 1

        if added:
            bar["date_modified"] = now_us
            data["checksum"] = ""
            tmp = bm_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(bm_path)
        return added
