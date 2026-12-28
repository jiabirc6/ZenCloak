"""Multi-device end-to-end encrypted sync via local/NAS folder or WebDAV."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import socket
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .backup import BackupError, MIN_PASSPHRASE, create_backup, restore_backup
from .secrets import decrypt_text, encrypt_text

SYNC_ARCHIVE_NAME = "zencloak-sync.zip"
SYNC_META_NAME = "zencloak-sync-meta.json"


class SyncError(RuntimeError):
    """Raised when sync configuration or remote transfer fails."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _validate_webdav_url(raw: str) -> str:
    url = str(raw or "").strip().rstrip("/")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise SyncError("WebDAV 地址必须是有效的 http:// 或 https:// URL")
    return url


def _basic_auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


class SyncManager:
    """Manages encrypted push/pull sync between ZenCloak installations."""

    def __init__(self, store_root: str | Path) -> None:
        self.store_root = Path(store_root)
        self.config_path = self.store_root / "data" / "sync_config.json"
        self._lock = threading.RLock()
        self._op_lock = threading.Lock()

    def _read_raw_unlocked(self) -> dict[str, Any]:
        default = {
            "mode": "folder",
            "folder_path": "",
            "webdav_url": "",
            "webdav_username": "",
            "webdav_password_enc": "",
            "passphrase_enc": "",
            "include_data": True,
            "last_push_at": None,
            "last_pull_at": None,
        }
        if not self.config_path.exists():
            return default
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return default
        if not isinstance(raw, dict):
            return default
        return {**default, **raw}

    def _write_raw_unlocked(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.config_path)

    @staticmethod
    def _decrypt_optional(encoded: str) -> str:
        if not encoded:
            return ""
        try:
            return decrypt_text(encoded)
        except Exception:  # noqa: BLE001
            return ""

    def get_public_config(self) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
            return {
                "mode": raw["mode"],
                "folder_path": raw["folder_path"],
                "webdav_url": raw["webdav_url"],
                "webdav_username": raw["webdav_username"],
                "has_webdav_password": bool(raw.get("webdav_password_enc")),
                "has_saved_passphrase": bool(raw.get("passphrase_enc")),
                "include_data": bool(raw.get("include_data", True)),
                "last_push_at": raw.get("last_push_at"),
                "last_pull_at": raw.get("last_pull_at"),
                "hostname": socket.gethostname(),
            }

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
            if "mode" in payload:
                mode = str(payload["mode"] or "folder").strip().lower()
                if mode not in {"folder", "webdav"}:
                    raise SyncError("同步模式仅支持 folder 或 webdav")
                raw["mode"] = mode
            if "folder_path" in payload:
                raw["folder_path"] = str(payload["folder_path"] or "").strip()
            if "webdav_url" in payload:
                val = str(payload["webdav_url"] or "").strip()
                raw["webdav_url"] = _validate_webdav_url(val) if val else ""
            if "webdav_username" in payload:
                raw["webdav_username"] = str(payload["webdav_username"] or "").strip()
            if "webdav_password" in payload and payload["webdav_password"] is not None:
                pw = str(payload["webdav_password"])
                raw["webdav_password_enc"] = encrypt_text(pw) if pw else ""
            if "passphrase" in payload and payload["passphrase"] is not None:
                pp = str(payload["passphrase"])
                if pp and len(pp) < MIN_PASSPHRASE:
                    raise SyncError(f"同步加密口令至少 {MIN_PASSPHRASE} 位")
                raw["passphrase_enc"] = encrypt_text(pp) if pp else ""
            if "include_data" in payload:
                raw["include_data"] = bool(payload["include_data"])
            self._write_raw_unlocked(raw)
            return self.get_public_config()

    def _resolve_passphrase(self, raw: dict[str, Any], supplied: str | None) -> str:
        pp = str(supplied or "").strip() or self._decrypt_optional(raw.get("passphrase_enc") or "")
        if len(pp) < MIN_PASSPHRASE:
            raise SyncError(f"请提供至少 {MIN_PASSPHRASE} 位的同步加密口令")
        return pp

    def _webdav_request(
        self,
        raw: dict[str, Any],
        filename: str,
        *,
        method: str = "GET",
        data: bytes | None = None,
        content_type: str = "application/octet-stream",
    ) -> bytes:
        base = _validate_webdav_url(raw.get("webdav_url") or "")
        target = f"{base}/{filename}"
        headers = {"User-Agent": "ZenCloak-Sync/1.0"}
        if data is not None:
            headers["Content-Type"] = content_type
        user = raw.get("webdav_username") or ""
        pw = self._decrypt_optional(raw.get("webdav_password_enc") or "")
        if user:
            headers["Authorization"] = _basic_auth_header(user, pw)
        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        # Bypass local Clash proxy for direct LAN NAS / WebDAV endpoints
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=60) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise SyncError(f"WebDAV {method} 失败 (HTTP {exc.code}): {exc.reason}") from exc
        except Exception as exc:  # noqa: BLE001
            raise SyncError(f"WebDAV 连接失败: {exc}") from exc

    def remote_status(self) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
        mode = raw["mode"]
        if mode == "folder":
            folder = Path(raw.get("folder_path") or "")
            if not raw.get("folder_path"):
                return {"configured": False, "has_remote": False, "meta": None}
            meta_file = folder / SYNC_META_NAME
            if not meta_file.exists():
                return {"configured": True, "has_remote": False, "meta": None}
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise SyncError(f"读取同步清单失败: {exc}") from exc
            return {"configured": True, "has_remote": True, "meta": meta}

        if not raw.get("webdav_url"):
            return {"configured": False, "has_remote": False, "meta": None}
        try:
            body = self._webdav_request(raw, SYNC_META_NAME, method="GET")
            meta = json.loads(body.decode("utf-8"))
            return {"configured": True, "has_remote": True, "meta": meta}
        except SyncError as exc:
            if "HTTP 404" in str(exc):
                return {"configured": True, "has_remote": False, "meta": None}
            raise

    def push(
        self,
        *,
        passphrase: str | None = None,
        include_data: bool | None = None,
        running_ids: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            raise SyncError("已有同步任务正在进行中，请稍候")
        try:
            return self._push_locked(
                passphrase=passphrase,
                include_data=include_data,
                running_ids=running_ids,
            )
        finally:
            self._op_lock.release()

    def _push_locked(
        self,
        *,
        passphrase: str | None = None,
        include_data: bool | None = None,
        running_ids: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
        pp = self._resolve_passphrase(raw, passphrase)
        inc_data = bool(raw.get("include_data", True) if include_data is None else include_data)
        mode = raw["mode"]

        with tempfile.TemporaryDirectory(prefix="zc-sync-push-") as tmpdir:
            try:
                summary = create_backup(
                    self.store_root,
                    pp,
                    include_data=inc_data,
                    running_ids=running_ids,
                    dest_dir=tmpdir,
                )
            except BackupError as exc:
                raise SyncError(str(exc)) from exc
            archive_path = Path(summary["path"])
            digest = _sha256_file(archive_path)
            meta = {
                "hostname": socket.gethostname(),
                "updated_at": _utc_now(),
                "profile_count": len(summary.get("profiles") or []),
                "skipped_running": summary.get("skipped_running") or [],
                "include_data": inc_data,
                "size_bytes": archive_path.stat().st_size,
                "sha256": digest,
            }
            meta_bytes = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")

            if mode == "folder":
                folder_str = raw.get("folder_path") or ""
                if not folder_str:
                    raise SyncError("请先配置同步目录路径")
                folder = Path(folder_str)
                folder.mkdir(parents=True, exist_ok=True)
                tmp_zip = folder / (SYNC_ARCHIVE_NAME + ".tmp")
                shutil.copy2(archive_path, tmp_zip)
                tmp_zip.replace(folder / SYNC_ARCHIVE_NAME)
                tmp_meta = folder / (SYNC_META_NAME + ".tmp")
                tmp_meta.write_bytes(meta_bytes)
                tmp_meta.replace(folder / SYNC_META_NAME)
            else:
                self._webdav_request(
                    raw,
                    SYNC_ARCHIVE_NAME,
                    method="PUT",
                    data=archive_path.read_bytes(),
                    content_type="application/zip",
                )
                self._webdav_request(
                    raw,
                    SYNC_META_NAME,
                    method="PUT",
                    data=meta_bytes,
                    content_type="application/json",
                )

        with self._lock:
            latest = self._read_raw_unlocked()
            latest["last_push_at"] = meta["updated_at"]
            self._write_raw_unlocked(latest)
        return {"ok": True, "meta": meta}

    def pull(
        self,
        *,
        passphrase: str | None = None,
        overwrite: bool = False,
        running_ids: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            raise SyncError("已有同步任务正在进行中，请稍候")
        try:
            return self._pull_locked(
                passphrase=passphrase,
                overwrite=overwrite,
                running_ids=running_ids,
            )
        finally:
            self._op_lock.release()

    def _pull_locked(
        self,
        *,
        passphrase: str | None = None,
        overwrite: bool = False,
        running_ids: list[str] | tuple[str, ...] = (),
    ) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
        pp = self._resolve_passphrase(raw, passphrase)
        mode = raw["mode"]

        with tempfile.TemporaryDirectory(prefix="zc-sync-pull-") as tmpdir:
            local_zip = Path(tmpdir) / SYNC_ARCHIVE_NAME
            meta: dict[str, Any] | None = None
            if mode == "folder":
                folder_str = raw.get("folder_path") or ""
                if not folder_str:
                    raise SyncError("请先配置同步目录路径")
                folder = Path(folder_str)
                src_zip = folder / SYNC_ARCHIVE_NAME
                if not src_zip.exists():
                    raise SyncError("同步目录中尚无同步归档，请先在另一台设备执行推送")
                shutil.copy2(src_zip, local_zip)
                meta_file = folder / SYNC_META_NAME
                if meta_file.exists():
                    try:
                        meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        meta = None
            else:
                data = self._webdav_request(raw, SYNC_ARCHIVE_NAME, method="GET")
                local_zip.write_bytes(data)
                try:
                    meta_raw = self._webdav_request(raw, SYNC_META_NAME, method="GET")
                    meta = json.loads(meta_raw.decode("utf-8"))
                except Exception:  # noqa: BLE001
                    meta = None

            if meta and meta.get("sha256"):
                actual = _sha256_file(local_zip)
                if actual != meta["sha256"]:
                    raise SyncError("远端同步文件校验失败（SHA-256 不一致），已中止恢复")

            try:
                result = restore_backup(
                    local_zip,
                    pp,
                    self.store_root,
                    running_ids=running_ids,
                    overwrite=overwrite,
                )
            except BackupError as exc:
                raise SyncError(str(exc)) from exc

        now = _utc_now()
        with self._lock:
            latest = self._read_raw_unlocked()
            latest["last_pull_at"] = now
            self._write_raw_unlocked(latest)
        return {"ok": True, "meta": meta, "restore": result}
