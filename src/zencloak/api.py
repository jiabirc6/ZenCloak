import hmac
import json
import os
import subprocess
import tempfile
import time
import urllib.request
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from cloakbrowser.config import get_binary_path, get_effective_version
from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from zencloak import __version__
from zencloak.core.backup import BackupError, create_backup, restore_backup
from zencloak.core.consistency import ConsistencyError, check_consistency, lookup_ip_geo
from zencloak.core.cookie_robot import COOKIE_ROBOT_PRESETS, CookieRobotRunner
from zencloak.core.cookies import (
    CookieError,
    cookies_to_json,
    cookies_to_netscape,
    parse_cookies,
    read_cookies,
    write_cookies,
)
from zencloak.core.downloads_dir import ask_directory, ask_open_file, download_dir_for
from zencloak.core.exports import ExportError, export_dir, write_export
from zencloak.core.extensions import (
    import_user_extension,
    list_user_extensions,
    remove_user_extension,
)
from zencloak.core.fingerprint import clone_local_profile_draft, default_profile_draft
from zencloak.core.global_library import GlobalLibraryStore
from zencloak.core.health import build_report
from zencloak.core.launchers import KERNELS, kernel_availability
from zencloak.core.mihomo import MihomoError, ProxyManager
from zencloak.core.models import normalize_start_url
from zencloak.core.profiles import ProfileStore
from zencloak.core.proxy_uri import validate_public_http_url, validate_rotation_url
from zencloak.core.remote_mcp import RemoteMcpRuntime
from zencloak.core.scheduler import TaskScheduler
from zencloak.core.sessions import SessionError, SessionManager
from zencloak.core.shutdown import spawn_hard_exit
from zencloak.core.sync import SyncError, SyncManager
from zencloak.core.synchronizer import WindowSynchronizer
from zencloak.core.totp import generate_totp
from zencloak.core.updater import GITHUB_RELEASES_PAGE, UpdateChecker, is_allowed_release_url
from zencloak.core.window import collect_profile_memory
from zencloak.core.workspace import WorkspaceManager, WorkspaceStore
from zencloak.core.subscriptions import (
    delete_subscription,
    get_subscription,
    import_subscription,
    list_subscriptions,
    load_nodes,
    refresh_subscription,
    rename_subscription,
)

UI_DIR = Path(__file__).parent / "ui"


def create_app(
    store: ProfileStore,
    sessions: SessionManager,
    api_token: str | None = None,
    proxy_manager: ProxyManager | None = None,
    workspace_manager: WorkspaceManager | None = None,
    manage_remote_listener: bool = False,
    update_checker: UpdateChecker | None = None,
) -> FastAPI:
    remote_mcp_holder: list[RemoteMcpRuntime] = []

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        if remote_mcp_holder:
            async with remote_mcp_holder[0].lifespan():
                try:
                    yield
                finally:
                    remote_mcp_holder[0].stop_listener()
        else:
            yield

    app = FastAPI(title="ZenCloak", version=__version__, lifespan=_lifespan)
    workspace_store = WorkspaceStore(store.data_dir)
    ws_manager = workspace_manager or WorkspaceManager(
        data_root=store.data_dir,
        start_watcher=False,
    )
    app.state.store = store
    app.state.sessions = sessions
    app.state.proxy_manager = proxy_manager
    app.state.workspace_manager = ws_manager
    app.state.show_window = None
    checker = update_checker or UpdateChecker()
    app.state.update_checker = checker
    global_library = getattr(sessions, "_global_library", None) or GlobalLibraryStore(store.root)
    if getattr(sessions, "_global_library", None) is None and hasattr(sessions, "_global_library"):
        sessions._global_library = global_library
    app.state.global_library = global_library
    sync_manager = SyncManager(store.root)
    app.state.sync_manager = sync_manager

    def proxy_root() -> Path:
        return store.data_dir / "proxy"

    def require_proxy_manager() -> ProxyManager:
        if proxy_manager is None:
            raise HTTPException(status_code=503, detail="内置代理未启用")
        return proxy_manager

    @app.middleware("http")
    async def require_api_token(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            raw_host = (request.headers.get("host") or "").split(":", 1)[0].strip("[]").lower()
            if raw_host and raw_host not in {"127.0.0.1", "localhost", "::1", "testserver"}:
                return JSONResponse(status_code=421, content={"detail": "本地 API 仅允许本机访问"})
        if (
            api_token is not None
            and request.url.path.startswith("/api/")
            and request.method != "OPTIONS"
            and request.url.path != "/api/health"
        ):
            auth = request.headers.get("authorization") or ""
            if not hmac.compare_digest(auth, f"Bearer {api_token}"):
                return JSONResponse(status_code=401, content={"detail": "未授权"})
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        return response

    def profile_or_404(profile_id: str) -> dict:
        try:
            profile = store.get_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if profile is None:
            raise HTTPException(status_code=404, detail="档案不存在")
        return profile

    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(status_code=204)

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/api/update/check")
    def check_update(force: bool = False) -> dict:
        return checker.check(force=force)

    @app.post("/api/update/open")
    def open_update_url(payload: dict[str, Any] | None = None) -> dict:
        url = str((payload or {}).get("url") or GITHUB_RELEASES_PAGE).strip()
        if not is_allowed_release_url(url):
            raise HTTPException(status_code=400, detail="仅允许打开 ZenCloak 官方 GitHub 发布链接")
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"无法打开浏览器: {exc}") from exc
        return {"ok": True, "url": url}

    def _public_profile(profile: dict) -> dict:
        """Expose profile to UI with TOTP key redacted while keeping ``has_totp``."""
        has_totp = bool(profile.get("totp_key") or profile.get("has_totp"))
        return {**profile, "totp_key": None, "has_totp": has_totp}

    def _normalize_totp_input(payload: dict[str, Any]) -> dict[str, Any]:
        clean = dict(payload)
        if "totp_secret" in clean:
            val = clean.pop("totp_secret")
            if "totp_key" not in clean:
                clean["totp_key"] = val
        return clean

    @app.get("/api/profiles")
    def list_profiles() -> list[dict]:
        return [_public_profile(p) for p in store.list_profiles()]

    @app.post("/api/profiles")
    def create_profile(payload: dict[str, Any]) -> dict:
        try:
            return _public_profile(
                store.create_profile({**default_profile_draft(), **_normalize_totp_input(payload)})
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/profiles/import")
    def import_profile(payload: dict[str, Any]) -> dict:
        try:
            return _public_profile(store.create_profile(_normalize_totp_input(payload)))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/profiles/clone-local")
    def clone_local_profile(payload: dict[str, Any] | None = None) -> dict:
        """Create a profile draft cloned from the host machine's hardware & screen (R6)."""
        name = str((payload or {}).get("name") or "本机克隆档案")
        create = bool((payload or {}).get("create", False))
        draft = clone_local_profile_draft(name=name)
        if create:
            try:
                return _public_profile(store.create_profile(draft))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        return draft

    @app.get("/api/profiles/{profile_id}")
    def get_profile(profile_id: str) -> dict:
        return _public_profile(profile_or_404(profile_id))

    @app.get("/api/profiles/{profile_id}/totp")
    def get_profile_totp(profile_id: str) -> dict:
        profile = profile_or_404(profile_id)
        secret = profile.get("totp_key")
        if not secret:
            raise HTTPException(status_code=404, detail="该档案尚未配置 2FA 密钥")
        try:
            return generate_totp(secret)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _sanitize_profile_for_export(profile: dict) -> dict:
        """Strip plaintext proxy password and 2FA key before exporting a profile JSON."""
        copy = dict(profile)
        proxy = copy.get("proxy")
        if isinstance(proxy, dict) and proxy.get("password"):
            copy["proxy"] = {**proxy, "password": ""}
        copy["totp_key"] = None
        copy["has_totp"] = False
        return copy

    @app.get("/api/profiles/{profile_id}/export")
    def export_profile(profile_id: str) -> dict:
        return _sanitize_profile_for_export(profile_or_404(profile_id))

    @app.post("/api/profiles/{profile_id}/export")
    def save_profile(profile_id: str, payload: dict[str, Any]) -> dict:
        """Write one profile as JSON to the export directory.

        Same reason as the cookie export: this used to be a Blob the browser
        was asked to save, and pywebview cancels those by default, so 导出档案
        had never actually produced a file.
        """
        profile = _sanitize_profile_for_export(profile_or_404(profile_id))
        name = str(payload.get("name") or "").strip() or profile["name"]
        content = json.dumps(profile, ensure_ascii=False, indent=2)
        try:
            written = write_export(
                store.root, name, content, ".json", profile.get("export_dir")
            )
        except ExportError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"files": [written], "directory": written["directory"]}

    @app.post("/api/profiles/{profile_id}/duplicate")
    def duplicate_profile(profile_id: str) -> dict:
        profile_or_404(profile_id)
        try:
            duplicated = store.duplicate_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if duplicated is None:
            raise HTTPException(status_code=404, detail="档案不存在")
        return _public_profile(duplicated)

    @app.post("/api/profiles/{profile_id}/open-downloads")
    def open_profile_downloads(profile_id: str) -> dict:
        profile = profile_or_404(profile_id)
        # Must match where the browser actually saves: the profile's custom
        # folder when set, otherwise the per-profile default.
        downloads_dir = download_dir_for(store, profile)
        downloads_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(downloads_dir))
        except Exception as exc:  # noqa: BLE001 - surface OS errors to the UI
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"opened": True, "path": str(downloads_dir)}

    @app.get("/api/profiles/{profile_id}/cookies")
    def export_profile_cookies(profile_id: str, fmt: str = "json") -> dict:
        """Return this profile's cookie jar for saving elsewhere.

        Only the plaintext of each cookie is returned; the description says so
        in ``encrypted`` terms because a value that could not be unwrapped is
        reported rather than silently exported as blank.
        """
        profile = profile_or_404(profile_id)
        user_data_dir = sessions.profile_dir(profile_id)
        try:
            cookies = read_cookies(user_data_dir)
        except CookieError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if fmt not in {"json", "netscape"}:
            raise HTTPException(status_code=400, detail="格式只能是 json 或 netscape")
        return {
            "profile_id": profile_id,
            "format": fmt,
            "count": len(cookies),
            "undecrypted": sum(1 for item in cookies if not item.get("decrypted", True)),
            "content": (
                cookies_to_netscape(cookies) if fmt == "netscape"
                else cookies_to_json(cookies)
            ),
        }

    @app.post("/api/profiles/{profile_id}/cookies/export")
    def save_profile_cookies(profile_id: str, payload: dict[str, Any]) -> dict:
        """Write this profile's cookies to a file and report where it went.

        The file is written here rather than handed to the browser: pywebview
        cancels downloads by default, so a Blob-based export produced nothing
        at all. Two files are written, cookies.txt and cookies.json, because
        which one is useful depends on the tool receiving it and guessing on
        the user's behalf would be wrong half the time.
        """
        profile = profile_or_404(profile_id)
        user_data_dir = sessions.profile_dir(profile_id)
        try:
            cookies = read_cookies(user_data_dir)
        except CookieError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not cookies:
            raise HTTPException(status_code=404, detail="该档案还没有 Cookie")

        undecrypted = sum(1 for item in cookies if not item.get("decrypted", True))
        name = str(payload.get("name") or "").strip() or profile["name"]
        dest = profile.get("export_dir")
        written = []
        for stem_suffix, content in (
            ("-cookies.txt", cookies_to_netscape(cookies)),
            ("-cookies.json", cookies_to_json(cookies)),
        ):
            try:
                written.append(
                    write_export(store.root, f"{name}{stem_suffix}", content, "", dest)
                )
            except ExportError as exc:
                raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {
            "count": len(cookies),
            "undecrypted": undecrypted,
            "files": written,
            "directory": written[0]["directory"],
        }

    @app.post("/api/profiles/{profile_id}/cookies")
    def import_profile_cookies(profile_id: str, payload: dict[str, Any]) -> dict:
        """Merge cookies from a file into this profile's jar.

        Refuses while the profile is running: Chromium holds the jar open and
        the write would either fail or be overwritten on exit.
        """
        profile_or_404(profile_id)
        content = payload.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HTTPException(status_code=400, detail="Cookie 内容不能为空")
        state = sessions.status(profile_id)
        if state.get("status") in {"launching", "running", "stopping"}:
            raise HTTPException(
                status_code=409, detail="档案正在运行，请先停止再导入 Cookie"
            )
        try:
            cookies = parse_cookies(content, str(payload.get("format") or "auto"))
        except CookieError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        user_data_dir = sessions.profile_dir(profile_id)
        try:
            written = write_cookies(user_data_dir, cookies)
        except CookieError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"imported": written, "parsed": len(cookies)}

    @app.post("/api/exports/open")
    def open_exports_folder(payload: dict | None = None) -> dict:
        """Reveal the exports folder, or one file inside it.

        Opening the folder is what makes a written export findable: before
        this, the export produced nothing and the user had no way to tell.
        """
        raw = str((payload or {}).get("path") or "").strip()
        if raw:
            target = Path(raw)
            # Only reveal files this endpoint could have written, so a path
            # from a request cannot be used to launch an arbitrary file.
            root = export_dir(store.root).resolve()
            try:
                resolved = target.resolve()
            except OSError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            if not resolved.is_relative_to(root):
                raise HTTPException(status_code=400, detail="只能打开导出目录内的文件")
            if resolved.is_file():
                # explorer /select, highlights the file in its folder.
                subprocess.Popen(["explorer", "/select,", str(resolved)])
                return {"opened": True, "path": str(resolved.parent)}
            target = resolved
        else:
            target = export_dir(store.root)
        target.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(target))
        except Exception as exc:  # noqa: BLE001 - surface OS errors to the UI
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"opened": True, "path": str(target)}

    @app.post("/api/profiles/{profile_id}/pick-download-dir")
    def pick_profile_download_dir(profile_id: str) -> dict:
        """Open the native folder picker and return the chosen path.

        The dialog runs on a worker thread because tkinter needs its own main
        loop; blocking the request thread would freeze the UI until the user
        answers. Returns ``cancelled`` when the dialog is dismissed.
        """
        profile = profile_or_404(profile_id)
        try:
            chosen = ask_directory(initial=download_dir_for(store, profile))
        except Exception as exc:  # noqa: BLE001 - surface picker problems to the UI
            raise HTTPException(
                status_code=500, detail=f"无法打开目录选择框: {exc}"
            ) from exc
        if not chosen:
            return {"cancelled": True, "path": None}
        return {"cancelled": False, "path": chosen}

    @app.post("/api/profiles/{profile_id}/pick-export-dir")
    def pick_profile_export_dir(profile_id: str) -> dict:
        """Choose a folder for this profile's exports.

        Mirrors the download-folder picker, including starting the dialog at
        whatever is currently set.
        """
        profile = profile_or_404(profile_id)
        initial = profile.get("export_dir") or export_dir(store.root)
        try:
            chosen = ask_directory(initial=initial, title="选择导出目录")
        except Exception as exc:  # noqa: BLE001 - surface picker problems to the UI
            raise HTTPException(
                status_code=500, detail=f"无法打开目录选择框: {exc}"
            ) from exc
        if not chosen:
            return {"cancelled": True, "path": None}
        return {"cancelled": False, "path": chosen}

    @app.post("/api/profiles/{profile_id}/open-export-dir")
    def open_profile_export_dir(profile_id: str, payload: dict) -> dict:
        """Open a folder in Explorer to confirm a chosen export path."""
        profile = profile_or_404(profile_id)
        raw = str((payload or {}).get("path") or "").strip()
        target = Path(raw) if raw else export_dir(store.root, profile.get("export_dir"))
        if raw and not target.is_absolute():
            raise HTTPException(status_code=400, detail="必须是绝对路径")
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))
        except Exception as exc:  # noqa: BLE001 - surface OS errors to the UI
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"opened": True, "path": str(target)}

    @app.post("/api/profiles/{profile_id}/open-download-dir")
    def open_profile_download_dir(profile_id: str, payload: dict) -> dict:
        """Open a folder in Explorer to confirm a chosen download path."""
        profile_or_404(profile_id)
        raw = str((payload or {}).get("path") or "").strip()
        if not raw:
            raise HTTPException(status_code=400, detail="路径不能为空")
        target = Path(raw)
        if not target.is_absolute():
            raise HTTPException(status_code=400, detail="必须是绝对路径")
        try:
            target.mkdir(parents=True, exist_ok=True)
            os.startfile(str(target))
        except Exception as exc:  # noqa: BLE001 - surface OS errors to the UI
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"opened": True, "path": str(target)}

    @app.get("/api/profiles/{profile_id}/extensions")
    def list_profile_extensions(profile_id: str) -> dict:
        """Extensions imported into this profile (ZenCloak-managed)."""
        profile_or_404(profile_id)
        return {"extensions": list_user_extensions(sessions.data_root, profile_id)}

    @app.post("/api/profiles/{profile_id}/extensions/pick-dir")
    def pick_extension_dir(profile_id: str) -> dict:
        """Open the native folder picker for an unpacked extension folder."""
        profile_or_404(profile_id)
        try:
            chosen = ask_directory(title="选择未打包扩展目录")
        except Exception as exc:  # noqa: BLE001 - surface picker problems to the UI
            raise HTTPException(
                status_code=500, detail=f"无法打开目录选择框: {exc}"
            ) from exc
        if not chosen:
            return {"cancelled": True, "path": None}
        return {"cancelled": False, "path": chosen}

    @app.post("/api/profiles/{profile_id}/extensions/pick-file")
    def pick_extension_file(profile_id: str) -> dict:
        """Open the native file picker for a .crx installer."""
        profile_or_404(profile_id)
        try:
            chosen = ask_open_file(
                title="选择 .crx 安装包",
                filetypes=[("Chrome 扩展安装包", "*.crx"), ("所有文件", "*.*")],
            )
        except Exception as exc:  # noqa: BLE001 - surface picker problems to the UI
            raise HTTPException(
                status_code=500, detail=f"无法打开文件选择框: {exc}"
            ) from exc
        if not chosen:
            return {"cancelled": True, "path": None}
        return {"cancelled": False, "path": chosen}

    @app.post("/api/profiles/{profile_id}/extensions/import")
    def import_profile_extension(profile_id: str, payload: dict) -> dict:
        """Import an unpacked extension folder or .crx into this profile.

        Takes effect on the next launch; ``restart_required`` tells the UI
        whether the profile is currently running and needs a restart.
        """
        profile_or_404(profile_id)
        raw = str((payload or {}).get("path") or "").strip()
        if not raw:
            raise HTTPException(status_code=400, detail="缺少导入路径")
        store_id = str((payload or {}).get("store_id") or "").strip() or None
        try:
            extension = import_user_extension(
                sessions.data_root, profile_id, raw, store_id=store_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        restart_required = (
            sessions.status(profile_id).get("status") in {"launching", "running"}
        )
        return {"extension": extension, "restart_required": restart_required}

    @app.delete("/api/profiles/{profile_id}/extensions/{ext_id}")
    def delete_profile_extension(profile_id: str, ext_id: str) -> dict:
        profile_or_404(profile_id)
        try:
            remove_user_extension(sessions.data_root, profile_id, ext_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        restart_required = (
            sessions.status(profile_id).get("status") in {"launching", "running"}
        )
        return {"removed": True, "restart_required": restart_required}

    @app.put("/api/profiles/{profile_id}")
    def update_profile(profile_id: str, payload: dict[str, Any]) -> dict:
        existing = profile_or_404(profile_id)
        patch = _normalize_totp_input(payload)
        clear_totp = bool(patch.pop("clear_totp", False))
        patch.pop("has_totp", None)
        if clear_totp:
            patch["totp_key"] = None
        elif "totp_key" in patch and not patch["totp_key"]:
            # Preserve existing encrypted 2FA key when UI submits blank/null
            patch["totp_key"] = existing.get("totp_key")
        try:
            updated = store.update_profile(profile_id, patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="档案不存在")
        return _public_profile(updated)

    @app.delete("/api/profiles/{profile_id}")
    def delete_profile(profile_id: str) -> Response:
        try:
            deleted = store.delete_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="档案不存在")
        ws_manager.forget_profile(profile_id)
        workspace_store.clear_profile_refs(profile_id)
        return Response(status_code=204)

    @app.get("/api/recycle-bin")
    def list_recycle_bin() -> list[dict]:
        return [_public_profile(p) for p in store.list_recycle_bin()]

    @app.post("/api/recycle-bin/{profile_id}/restore")
    def restore_profile(profile_id: str) -> dict:
        try:
            restored = store.restore_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if restored is None:
            raise HTTPException(status_code=404, detail="回收站中没有该档案")
        return _public_profile(restored)

    @app.delete("/api/recycle-bin/{profile_id}")
    def permanent_delete_profile(profile_id: str) -> Response:
        try:
            deleted = store.permanent_delete_profile(profile_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="回收站中没有该档案")
        return Response(status_code=204)

    def running_profile_ids() -> list[str]:
        return [
            item["profile_id"]
            for item in sessions.status()
            if isinstance(item, dict)
            and item.get("status") not in (None, "stopped", "error")
        ]

    @app.post("/api/backup/export")
    def backup_export(payload: dict) -> dict:
        passphrase = str(payload.get("passphrase") or "")
        include_data = bool(payload.get("include_data", True))
        try:
            return create_backup(
                store.root,
                passphrase,
                include_data=include_data,
                running_ids=running_profile_ids(),
            )
        except BackupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/backup/import")
    async def backup_import(
        file: UploadFile,
        passphrase: str = Form(""),
        overwrite: bool = Form(False),
    ) -> dict:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="备份文件为空")
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
        try:
            tmp.write(content)
            tmp.close()
            try:
                result = restore_backup(
                    tmp.name,
                    passphrase,
                    store.root,
                    running_ids=running_profile_ids(),
                    overwrite=overwrite,
                )
            except BackupError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            try:
                os.unlink(tmp.name)
            except OSError:
                pass
        return result

    @app.get("/api/sessions")
    def list_sessions() -> list[dict]:
        statuses = {
            item["profile_id"]: item
            for item in sessions.status()
            if isinstance(item, dict)
        }
        return [
            statuses.get(
                profile["id"],
                {
                    "profile_id": profile["id"],
                    "status": "stopped",
                    "started_at": None,
                    "stopped_at": None,
                    "error": None,
                },
            )
            for profile in store.list_profiles()
        ]

    @app.post("/api/sessions/{profile_id}/launch")
    def launch_session(profile_id: str, headless: bool = False) -> dict:
        profile = profile_or_404(profile_id)
        try:
            if headless:
                return sessions.launch(profile, headless=True)
            return sessions.launch(profile)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/sessions/{profile_id}/stop")
    def stop_session(profile_id: str, clear_cache: bool = False) -> dict:
        profile_or_404(profile_id)
        ws_manager.forget_profile(profile_id)
        return sessions.stop(profile_id, clear_cache=clear_cache)

    @app.get("/api/sessions/metrics")
    def sessions_metrics() -> dict:
        data_root = getattr(sessions, "data_root", None)
        if not data_root:
            return {"metrics": {}}
        try:
            return {"metrics": collect_profile_memory(Path(data_root))}
        except Exception:  # noqa: BLE001 - best-effort telemetry
            return {"metrics": {}}

    @app.post("/api/sessions/{profile_id}/locate")
    def locate_session(profile_id: str) -> dict:
        profile_or_404(profile_id)
        try:
            return sessions.locate(profile_id)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/sessions/arrange")
    def arrange_session_windows(payload: dict[str, Any] | None = None) -> dict:
        mode = str((payload or {}).get("mode") or "grid")
        try:
            return sessions.arrange_windows(mode)
        except SessionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/batch-launch")
    def batch_launch(payload: dict[str, Any]) -> list[dict]:
        results: list[dict] = []
        for profile_id in payload.get("ids") or []:
            try:
                profile = profile_or_404(profile_id)
                results.append(
                    {"profile_id": profile_id, "ok": True, **sessions.launch(profile)}
                )
            except HTTPException as exc:
                results.append(
                    {"profile_id": profile_id, "ok": False, "error": str(exc.detail)}
                )
            except SessionError as exc:
                results.append({"profile_id": profile_id, "ok": False, "error": str(exc)})
        return results

    @app.post("/api/sessions/batch-stop")
    def batch_stop(payload: dict[str, Any]) -> list[dict]:
        results: list[dict] = []
        for profile_id in payload.get("ids") or []:
            try:
                profile_or_404(profile_id)
                results.append(
                    {"profile_id": profile_id, "ok": True, **sessions.stop(profile_id)}
                )
            except HTTPException as exc:
                results.append(
                    {"profile_id": profile_id, "ok": False, "error": str(exc.detail)}
                )
            except SessionError as exc:
                results.append({"profile_id": profile_id, "ok": False, "error": str(exc)})
        return results

    @app.post("/api/sessions/{profile_id}/open")
    def open_session_url(profile_id: str, payload: dict[str, Any]) -> dict:
        profile_or_404(profile_id)
        url = payload.get("url")
        if not isinstance(url, str) or not url.strip():
            raise HTTPException(status_code=400, detail="url 不能为空")
        try:
            normalized = normalize_start_url(url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if normalized is None:
            raise HTTPException(status_code=400, detail="url 不能为空")
        try:
            return sessions.open_url(
                profile_id,
                normalized,
                background=bool(payload.get("background", False)),
            )
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/engine")
    def engine_status() -> dict:
        return {**_engine_info(), "app_version": app.version}

    @app.get("/api/kernels")
    def kernels() -> list[dict]:
        availability = kernel_availability()
        return [
            {
                **meta,
                "available": availability.get(meta["id"], (False, "未知"))[0],
                "reason": availability.get(meta["id"], (False, "未知"))[1],
            }
            for meta in KERNELS
        ]

    @app.post("/api/proxy/subscriptions/import")
    def proxy_import_subscription(payload: dict[str, Any]) -> dict:
        source = payload.get("source")
        url = payload.get("url")
        if url:
            source = _fetch_text(str(url))
        if not isinstance(source, str) or not source.strip():
            raise HTTPException(status_code=400, detail="订阅内容不能为空")
        try:
            return import_subscription(
                source,
                proxy_root(),
                name=payload.get("name"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/proxy/subscriptions")
    def proxy_list_subscriptions() -> list[dict]:
        return list_subscriptions(proxy_root())

    def subscription_or_404(sub_id: str) -> dict:
        """Load a subscription, turning a bad ID or missing store into 404."""
        try:
            meta = get_subscription(proxy_root(), sub_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if meta is None:
            raise HTTPException(status_code=404, detail="订阅不存在")
        return meta

    def subscription_nodes_or_404(sub_id: str) -> list[dict]:
        """Load a subscription's full node list for a bad-ID-safe 404."""
        try:
            return load_nodes(proxy_root(), sub_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/proxy/subscriptions/{sub_id}/nodes")
    def proxy_subscription_nodes(sub_id: str) -> list[dict]:
        return subscription_or_404(sub_id)["nodes"]

    @app.post("/api/proxy/subscriptions/{sub_id}/refresh")
    def proxy_refresh_subscription(sub_id: str) -> dict:
        try:
            return refresh_subscription(proxy_root(), sub_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - network failures surface to UI
            raise HTTPException(status_code=502, detail=f"刷新失败: {exc}") from exc

    @app.patch("/api/proxy/subscriptions/{sub_id}")
    def proxy_rename_subscription(sub_id: str, payload: dict[str, Any]) -> dict:
        name = payload.get("name")
        if not isinstance(name, str) or not name.strip():
            raise HTTPException(status_code=400, detail="订阅名称不能为空")
        try:
            meta = rename_subscription(proxy_root(), sub_id, name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if meta is None:
            raise HTTPException(status_code=404, detail="订阅不存在")
        return meta

    @app.delete("/api/proxy/subscriptions/{sub_id}")
    def proxy_delete_subscription(sub_id: str, force: bool = False) -> dict:
        subscription_or_404(sub_id)
        using_profiles = [
            profile
            for profile in store.list_profiles()
            if profile.get("proxy_subscription_id") == sub_id
        ]
        if using_profiles and not force:
            names = [profile["name"] for profile in using_profiles]
            raise HTTPException(
                status_code=409,
                detail=f"该订阅正被 {len(names)} 个档案使用：{'、'.join(names)}",
            )
        for profile in using_profiles:
            store.update_profile(
                profile["id"],
                {
                    "proxy_subscription_id": None,
                    "proxy_region": None,
                    "proxy_node": None,
                },
            )
        delete_subscription(proxy_root(), sub_id)
        return {"ok": True, "unbound": len(using_profiles)}

    @app.post("/api/proxy/nodes/test")
    def proxy_test_node(payload: dict[str, Any]) -> dict:
        sub_id = payload.get("subscription_id")
        node_name = payload.get("node")
        if not sub_id or not node_name:
            raise HTTPException(status_code=400, detail="缺少订阅或节点")
        manager = require_proxy_manager()
        nodes = subscription_nodes_or_404(sub_id)
        node = next((item for item in nodes if item.get("name") == node_name), None)
        if node is None:
            raise HTTPException(status_code=404, detail="节点不存在")
        try:
            result = manager.test_nodes([node])[0]
        except MihomoError as exc:
            # A missing core or an unusable runtime dir is an upstream problem,
            # not a request the caller got wrong. Letting it escape produced a
            # bare 500 with no explanation.
            raise HTTPException(status_code=502, detail=f"测速核心启动失败: {exc}") from exc
        if result["error"]:
            raise HTTPException(status_code=502, detail=f"节点连接失败: {result['error']}")
        return {"node": node_name, "latency_ms": result["delay_ms"]}

    @app.post("/api/proxy/nodes/test-batch")
    def proxy_test_nodes_batch(payload: dict[str, Any]) -> dict:
        """Real proxy latency for several nodes via a temporary mihomo core."""
        sub_id = payload.get("subscription_id")
        names = payload.get("nodes")
        if not sub_id or not isinstance(names, list) or not names:
            raise HTTPException(status_code=400, detail="缺少订阅或节点列表")
        manager = require_proxy_manager()
        wanted = set(names)
        nodes = [
            item
            for item in subscription_nodes_or_404(sub_id)
            if item.get("name") in wanted
        ]
        try:
            results = manager.test_nodes(nodes)
        except MihomoError as exc:
            raise HTTPException(status_code=502, detail=f"测速核心启动失败: {exc}") from exc
        return {
            "results": [
                {
                    "node": item["node"],
                    "latency_ms": item["delay_ms"],
                    "error": item["error"],
                }
                for item in results
            ]
        }

    @app.get("/api/sessions/{profile_id}/proxy/status")
    def session_proxy_status(profile_id: str) -> dict:
        manager = require_proxy_manager()
        status = manager.status(profile_id)
        if status.get("status") == "running":
            try:
                status["exit_ip"] = manager.detect_exit_ip(profile_id)
            except Exception:  # noqa: BLE001 - exit IP is best effort
                status["exit_ip"] = None
        return status

    @app.get("/api/sessions/{profile_id}/proxy/traffic")
    def session_proxy_traffic(profile_id: str, limit: int = 80) -> dict:
        profile_or_404(profile_id)
        manager = require_proxy_manager()
        safe_limit = max(1, min(int(limit), 200))
        return {"items": manager.recent_traffic(profile_id, limit=safe_limit)}

    @app.post("/api/profiles/{profile_id}/rotate-proxy")
    def rotate_profile_proxy(profile_id: str) -> dict:
        profile = profile_or_404(profile_id)
        raw_url = profile.get("proxy_rotation_url")
        try:
            url = validate_rotation_url(raw_url, resolve_dns=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not url:
            raise HTTPException(status_code=400, detail="请先配置换 IP 链接")

        class _SafeRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                validate_rotation_url(newurl, resolve_dns=True)
                return super().redirect_request(req, fp, code, msg, headers, newurl)

        opener = urllib.request.build_opener(_SafeRedirect)
        request = urllib.request.Request(url, headers={"User-Agent": "ZenCloak/1.0"})
        try:
            with opener.open(request, timeout=15) as response:
                status_code = getattr(response, "status", 200)
                preview = response.read(512).decode("utf-8", "replace").strip()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - upstream error surfaced to UI
            raise HTTPException(status_code=502, detail=f"换 IP 请求失败: {exc}") from exc
        return {"ok": True, "status_code": status_code, "preview": preview[:200]}

    def _consistency_report(profile: dict) -> dict:
        """Resolve the egress geo through the profile's proxy and compare."""
        if not profile.get("proxy_enabled"):
            return {"checked": False, "reason": "未启用代理"}
        if profile.get("proxy_mode") == "mihomo":
            if proxy_manager is None:
                raise HTTPException(status_code=503, detail="内置代理未启用")
            status = proxy_manager.status(profile["id"])
            if status.get("status") != "running":
                return {"checked": False, "reason": "代理未运行"}
            proxy_url = f"http://127.0.0.1:{status['mixed_port']}"
        else:
            manual = profile.get("proxy") or {}
            if manual.get("type") != "http":
                return {"checked": False, "reason": "SOCKS5 手动代理暂不支持自动检测"}
            auth = ""
            if manual.get("username"):
                auth = f"{manual['username']}:{manual.get('password', '')}@"
            proxy_url = f"http://{auth}{manual['host']}:{manual['port']}"
        try:
            geo = lookup_ip_geo(proxy_url)
        except ConsistencyError as exc:
            return {"checked": False, "reason": str(exc)}
        return {
            "checked": True,
            "ip": geo.get("ip"),
            "country": geo.get("country"),
            "city": geo.get("city"),
            "ip_timezone": geo.get("timezone"),
            "profile_timezone": profile.get("timezone"),
            "warnings": check_consistency(profile, geo),
        }

    @app.get("/api/sessions/{profile_id}/consistency")
    def session_consistency(profile_id: str) -> dict:
        profile = profile_or_404(profile_id)
        return _consistency_report(profile)

    @app.post("/api/sessions/{profile_id}/apply-ip-timezone")
    def session_apply_ip_timezone(profile_id: str) -> dict:
        profile = profile_or_404(profile_id)
        report = _consistency_report(profile)
        if not report.get("checked"):
            raise HTTPException(
                status_code=409, detail=report.get("reason") or "无法检测出口 IP"
            )
        suggested = next(
            (
                w.get("suggested_timezone")
                for w in report.get("warnings", [])
                if w.get("kind") == "timezone"
            ),
            None,
        )
        if not suggested:
            raise HTTPException(status_code=409, detail="时区已一致，无需修改")
        updated = store.update_profile(profile_id, {"timezone": suggested})
        if updated is None:
            raise HTTPException(status_code=404, detail="档案不存在")
        return {"ok": True, "timezone": suggested, "profile": _public_profile(updated)}

    def _geo_for_health(profile: dict) -> dict | None:
        """Egress geo for the health report; None when it cannot be resolved."""
        if profile.get("proxy_enabled"):
            report = _consistency_report(profile)
            if not report.get("checked"):
                return None
            return {
                "ip": report.get("ip"),
                "country": report.get("country"),
                "timezone": report.get("ip_timezone"),
            }
        try:
            return lookup_ip_geo(None)
        except ConsistencyError:
            return None

    @app.post("/api/sessions/{profile_id}/health-check")
    def session_health_check(profile_id: str) -> dict:
        profile = profile_or_404(profile_id)
        try:
            signals = sessions.run_probe(profile_id)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return build_report(signals, profile, _geo_for_health(profile))

    def _page_op_or_409(profile_id: str, **kwargs) -> Any:
        try:
            return sessions.run_page_op(profile_id, **kwargs)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/sessions/{profile_id}/pages")
    def session_pages(profile_id: str) -> list[dict]:
        return _page_op_or_409(profile_id, op="list")

    @app.get("/api/sessions/{profile_id}/pages/{index}/content")
    def session_page_content(
        profile_id: str, index: int, max_chars: int = 12000
    ) -> dict:
        return _page_op_or_409(
            profile_id, op="read", index=index, max_chars=max_chars
        )

    @app.get("/api/sessions/{profile_id}/pages/{index}/snapshot")
    def session_page_snapshot(
        profile_id: str, index: int, max_chars: int = 12000
    ) -> dict:
        return _page_op_or_409(
            profile_id, op="snapshot", index=index, max_chars=max_chars
        )

    @app.post("/api/sessions/{profile_id}/pages/{index}/act")
    def session_page_act(
        profile_id: str, index: int, payload: dict[str, Any]
    ) -> dict:
        steps = payload.get("steps")
        if not isinstance(steps, list) or not steps:
            raise HTTPException(status_code=400, detail="steps 必须是非空数组")
        return _page_op_or_409(
            profile_id,
            op="act",
            index=index,
            steps=steps,
            return_snapshot=bool(payload.get("return_snapshot", True)),
            max_chars=int(payload.get("max_chars") or 12000),
            timeout=60.0,
        )

    @app.post("/api/sessions/{profile_id}/pages/{index}/screenshot")
    def session_page_screenshot(profile_id: str, index: int) -> dict:
        # Validate the ID (and confirm the profile exists) before touching the
        # filesystem: this route used to mkdir from a raw path parameter, so a
        # traversal could create directories anywhere before the ID was checked.
        profile_or_404(profile_id)
        try:
            shots_dir = store.profile_data_subdir(profile_id, "screenshots")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        shots_dir.mkdir(parents=True, exist_ok=True)
        path = shots_dir / f"{time.strftime('%Y%m%d-%H%M%S')}.png"
        return _page_op_or_409(
            profile_id, op="screenshot", index=index, path=str(path)
        )

    @app.get("/api/workspace/state")
    def get_workspace_state() -> dict:
        return {
            **workspace_store.load(),
            "dock": ws_manager.status(),
        }

    @app.put("/api/workspace/state")
    def update_workspace_state(payload: dict[str, Any]) -> dict:
        try:
            updated = workspace_store.update_state(payload or {})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            **updated,
            "dock": ws_manager.status(),
        }

    @app.post("/api/workspace/apps")
    def add_workspace_app(payload: dict[str, Any]) -> dict:
        try:
            entry = workspace_store.add_app(
                name=str((payload or {}).get("name") or ""),
                url=str((payload or {}).get("url") or ""),
                icon=(payload or {}).get("icon"),
                color=(payload or {}).get("color"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"app": entry, "state": workspace_store.load()}

    @app.delete("/api/workspace/apps/{app_id}")
    def delete_workspace_app(app_id: str) -> dict:
        try:
            state = workspace_store.delete_app(app_id)
        except ValueError as exc:
            status_code = 404 if "不存在" in str(exc) else 400
            raise HTTPException(status_code=status_code, detail=str(exc)) from exc
        return {"ok": True, "state": state}

    @app.post("/api/workspace/open")
    def workspace_open_profile(payload: dict[str, Any]) -> dict:
        profile_id = str((payload or {}).get("profile_id") or "").strip()
        if not profile_id:
            raise HTTPException(status_code=400, detail="缺少 profile_id")
        profile = profile_or_404(profile_id)
        raw_url = str((payload or {}).get("app_url") or "").strip()
        if not raw_url:
            ws_state = workspace_store.load()
            active = next(
                (a for a in ws_state["apps"] if a["id"] == ws_state["active_app_id"]),
                ws_state["apps"][0],
            )
            raw_url = active["url"]
        try:
            app_url = normalize_start_url(raw_url)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not app_url:
            raise HTTPException(status_code=400, detail="无效的应用网址")

        current = sessions.status(profile_id)
        slot_payload = (payload or {}).get("slot")
        if isinstance(slot_payload, dict):
            slot_payload = {**slot_payload, "profile_id": profile_id}
        initial_bounds = ws_manager.resolve_launch_bounds(slot_payload)

        if current.get("status") not in {"launching", "running"}:
            try:
                launched = sessions.launch(
                    profile,
                    app_url=app_url,
                    skip_maximize=True,
                    initial_bounds=initial_bounds,
                )
            except SessionError as exc:
                ws_manager.forget_profile(profile_id)
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return {**launched, "app_url": app_url, "reused": False}

        # Already running: unlock any fixed Playwright viewport so it reflows
        # cleanly inside the workspace slot, and navigate if needed.
        if current.get("status") == "running":
            try:
                sessions.run_page_op(profile_id, op="clear_viewport", index=0, timeout=5.0)
            except SessionError:
                pass
            if bool((payload or {}).get("navigate_if_needed", True)):
                try:
                    pages = sessions.run_page_op(profile_id, op="list", timeout=8.0)
                    target_parts = urlsplit(app_url)
                    target_host = target_parts.netloc.lower()
                    target_path = target_parts.path.rstrip("/")

                    def _matches_target(raw_page_url: str) -> bool:
                        cur = urlsplit(str(raw_page_url or ""))
                        if cur.netloc.lower() != target_host:
                            return False
                        if not target_path:
                            return True
                        return cur.path.rstrip("/").startswith(target_path)

                    has_target = any(
                        _matches_target(p.get("url")) for p in (pages or [])
                    )
                    if not has_target:
                        if pages:
                            sessions.run_page_op(
                                profile_id,
                                op="navigate",
                                index=0,
                                url=app_url,
                                timeout=15.0,
                            )
                        else:
                            sessions.open_url(profile_id, app_url)
                except SessionError:
                    pass
        return {**current, "app_url": app_url, "reused": True}

    @app.post("/api/workspace/layout")
    def workspace_sync_layout(payload: dict[str, Any]) -> dict:
        raw_slots = (payload or {}).get("slots")
        if raw_slots is None:
            slots: list[Any] = []
        elif isinstance(raw_slots, list):
            slots = raw_slots
        else:
            raise HTTPException(status_code=400, detail="slots 必须为数组")
        hidden = bool((payload or {}).get("hidden", False))
        return ws_manager.sync_layout(slots, hidden=hidden)

    @app.post("/api/workspace/hide")
    def workspace_hide() -> dict:
        return ws_manager.hide_all()

    @app.post("/api/workspace/profiles/{profile_id}/detach")
    def workspace_detach_profile(profile_id: str) -> dict:
        profile_or_404(profile_id)
        return ws_manager.detach(profile_id)

    @app.post("/api/workspace/profiles/{profile_id}/reload")
    def workspace_reload_profile(profile_id: str) -> dict:
        profile_or_404(profile_id)
        return _page_op_or_409(profile_id, op="reload", index=0)

    @app.post("/api/workspace/profiles/{profile_id}/proxy-bind")
    def workspace_bind_proxy(profile_id: str, payload: dict[str, Any]) -> dict:
        existing = profile_or_404(profile_id)
        data = payload or {}
        patch: dict[str, Any] = {}
        if "proxy_enabled" in data:
            patch["proxy_enabled"] = bool(data["proxy_enabled"])
        if "proxy_mode" in data:
            patch["proxy_mode"] = str(data["proxy_mode"])
        if "proxy_subscription_id" in data:
            sub_id = data["proxy_subscription_id"] or None
            if sub_id:
                subscription_or_404(sub_id)
            patch["proxy_subscription_id"] = sub_id
        if "proxy_region" in data:
            patch["proxy_region"] = data["proxy_region"] or None
        if "proxy_node" in data:
            patch["proxy_node"] = data["proxy_node"] or None
        if "cn_direct" in data:
            patch["cn_direct"] = bool(data["cn_direct"])

        effective_enabled = patch.get("proxy_enabled", existing.get("proxy_enabled"))
        effective_mode = patch.get("proxy_mode", existing.get("proxy_mode"))
        effective_sub_id = patch.get(
            "proxy_subscription_id", existing.get("proxy_subscription_id")
        )
        effective_node = patch.get("proxy_node", existing.get("proxy_node"))
        if effective_enabled and effective_mode == "mihomo" and "proxy_subscription_id" in data:
            if not effective_sub_id:
                raise HTTPException(status_code=400, detail="启用内置代理时必须指定代理池")
            if effective_node:
                try:
                    nodes = load_nodes(proxy_root(), effective_sub_id)
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
                if not any(n.get("name") == effective_node for n in nodes):
                    raise HTTPException(status_code=400, detail="所选节点不属于该代理池")
        try:
            updated = store.update_profile(profile_id, patch)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="档案不存在")
        running = sessions.status(profile_id).get("status") in {"launching", "running"}
        return {"profile": _public_profile(updated), "restart_required": running}

    @app.post("/api/window/show")
    def show_window() -> dict:
        """Bring the hidden/minimized desktop window back to the foreground."""
        cb = getattr(app.state, "show_window", None)
        if cb is not None:
            cb()
        return {"ok": True}

    @app.post("/api/shutdown")
    def shutdown() -> dict:
        """Stop everything, then exit.

        When running inside the desktop shell, delegates to
        ``app.state.request_quit`` so ``webview.start()`` returns cleanly with
        a ``TerminateProcess`` watchdog fallback. Falls back to
        ``spawn_hard_exit`` (which cleans up before ``os._exit``) when no
        desktop quit hook is registered.
        """
        request_quit = getattr(app.state, "request_quit", None)
        if request_quit is not None:
            request_quit("api shutdown", delay=0.3)
            return {"ok": True}
        ws_manager.close()
        remove_tray = getattr(app.state, "remove_tray", None)
        if remove_tray is not None:
            try:
                remove_tray()
            except Exception:
                pass
        spawn_hard_exit(sessions=sessions, proxy_manager=proxy_manager)
        return {"ok": True}

    def _resolve_profile_name(profile_id: str | None) -> str | None:
        if not profile_id:
            return None
        try:
            profile = store.get_profile(profile_id)
        except ValueError:
            return None
        return profile.get("name") if isinstance(profile, dict) else None

    def _session_network_responses(
        profile_id: str, url_filter: str = "", limit: int = 20
    ) -> list[dict[str, Any]]:
        profile_or_404(profile_id)
        if not hasattr(sessions, "get_network_responses"):
            return []
        try:
            return sessions.get_network_responses(
                profile_id, url_filter=url_filter, limit=limit
            )
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    remote_mcp = RemoteMcpRuntime(
        data_dir=store.data_dir,
        handlers={
            "list_profiles": list_profiles,
            "list_sessions": list_sessions,
            "launch_session": launch_session,
            "stop_session": stop_session,
            "locate_session": locate_session,
            "open_url": open_session_url,
            "list_pages": session_pages,
            "read_page": session_page_content,
            "screenshot_page": session_page_screenshot,
            "snapshot_page": session_page_snapshot,
            "act_page": session_page_act,
            "fingerprint_health_check": session_health_check,
            "check_consistency": session_consistency,
            "get_network_responses": _session_network_responses,
            "get_totp_code": get_profile_totp,
        },
        resolve_profile_name=_resolve_profile_name,
    )
    remote_mcp_holder.append(remote_mcp)
    app.state.remote_mcp = remote_mcp

    task_scheduler = TaskScheduler(
        data_dir=store.data_dir,
        handlers={
            "list_sessions": list_sessions,
            "launch_session": launch_session,
            "stop_session": stop_session,
            "open_url": open_session_url,
            "act_page": session_page_act,
        },
        resolve_profile_name=_resolve_profile_name,
    )
    app.state.task_scheduler = task_scheduler

    cookie_robot = CookieRobotRunner(
        handlers={
            "list_sessions": list_sessions,
            "launch_session": launch_session,
            "stop_session": stop_session,
            "open_url": open_session_url,
            "act_page": session_page_act,
        }
    )
    app.state.cookie_robot = cookie_robot

    def _recorder_start_handler(profile_id: str, index: int = 0, capture_scroll: bool = False) -> dict:
        profile_or_404(profile_id)
        try:
            return sessions.run_page_op(
                profile_id,
                op="recorder_start",
                index=index,
                capture_scroll=capture_scroll,
            )
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _recorder_poll_handler(profile_id: str, index: int = 0) -> dict:
        profile_or_404(profile_id)
        try:
            return sessions.run_page_op(profile_id, op="recorder_poll", index=index)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _recorder_stop_handler(profile_id: str, index: int = 0) -> dict:
        profile_or_404(profile_id)
        try:
            return sessions.run_page_op(profile_id, op="recorder_stop", index=index)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    synchronizer = WindowSynchronizer(
        handlers={
            "recorder_start": _recorder_start_handler,
            "recorder_poll": _recorder_poll_handler,
            "recorder_stop": _recorder_stop_handler,
            "act_page": session_page_act,
        }
    )
    app.state.synchronizer = synchronizer

    # ---------- Feature 1: Global Extensions & Bookmark Templates ----------
    @app.get("/api/global-extensions")
    def list_global_extensions() -> dict:
        return {"extensions": global_library.list_extensions()}

    @app.post("/api/global-extensions/pick-dir")
    def pick_global_extension_dir() -> dict:
        try:
            chosen = ask_directory(title="选择全局未打包扩展目录")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"无法打开目录选择框: {exc}") from exc
        return {"cancelled": not chosen, "path": chosen or None}

    @app.post("/api/global-extensions/pick-file")
    def pick_global_extension_file() -> dict:
        try:
            chosen = ask_open_file(
                title="选择全局 .crx 扩展安装包",
                filetypes=[("Chrome 扩展安装包", "*.crx"), ("所有文件", "*.*")],
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"无法打开文件选择框: {exc}") from exc
        return {"cancelled": not chosen, "path": chosen or None}

    @app.post("/api/global-extensions/import")
    def import_global_extension(payload: dict[str, Any]) -> dict:
        source = str((payload or {}).get("path") or "").strip()
        if not source:
            raise HTTPException(status_code=400, detail="请先选择扩展目录或 .crx 文件")
        try:
            item = global_library.import_extension(
                source,
                scope=str((payload or {}).get("scope") or "all"),
                tags=(payload or {}).get("tags"),
                store_id=(payload or {}).get("store_id"),
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"extension": item, "extensions": global_library.list_extensions()}

    @app.patch("/api/global-extensions/{ext_id}")
    def update_global_extension(ext_id: str, payload: dict[str, Any]) -> dict:
        try:
            item = global_library.update_extension(
                ext_id,
                enabled=payload["enabled"] if "enabled" in payload else None,
                scope=payload["scope"] if "scope" in payload else None,
                tags=payload["tags"] if "tags" in payload else None,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="全局扩展不存在") from exc
        return {"extension": item, "extensions": global_library.list_extensions()}

    @app.delete("/api/global-extensions/{ext_id}")
    def delete_global_extension(ext_id: str) -> dict:
        try:
            global_library.remove_extension(ext_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="全局扩展不存在") from exc
        return {"ok": True, "extensions": global_library.list_extensions()}

    @app.get("/api/global-bookmarks")
    def get_global_bookmarks() -> dict:
        return {"bookmarks": global_library.get_bookmarks()}

    @app.put("/api/global-bookmarks")
    def put_global_bookmarks(payload: dict[str, Any]) -> dict:
        try:
            items = global_library.set_bookmarks((payload or {}).get("bookmarks") or [])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"bookmarks": items}

    # ---------- Feature 3: Cookie Robot ----------
    @app.get("/api/cookie-robot/presets")
    def list_cookie_robot_presets() -> dict:
        return {"presets": COOKIE_ROBOT_PRESETS}

    @app.get("/api/profiles/{profile_id}/cookie-robot/status")
    def get_cookie_robot_status(profile_id: str) -> dict:
        profile_or_404(profile_id)
        return cookie_robot.status(profile_id)

    @app.post("/api/profiles/{profile_id}/cookie-robot/start")
    def start_cookie_robot(profile_id: str, payload: dict[str, Any] | None = None) -> dict:
        profile_or_404(profile_id)
        body = payload or {}
        try:
            return cookie_robot.start(
                profile_id,
                urls=body.get("urls"),
                preset=body.get("preset"),
                dwell_seconds=int(body.get("dwell_seconds") or 8),
                scrolls=int(body.get("scrolls") or 3),
                headless=bool(body.get("headless", True)),
                auto_stop=bool(body.get("auto_stop", True)),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/profiles/{profile_id}/cookie-robot/stop")
    def stop_cookie_robot(profile_id: str) -> dict:
        profile_or_404(profile_id)
        return cookie_robot.stop(profile_id)

    # ---------- Feature 4: Multi-Device Encrypted Sync ----------
    @app.get("/api/sync/config")
    def get_sync_config() -> dict:
        return sync_manager.get_public_config()

    @app.put("/api/sync/config")
    def put_sync_config(payload: dict[str, Any]) -> dict:
        try:
            return sync_manager.update_config(payload or {})
        except SyncError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sync/pick-folder")
    def pick_sync_folder() -> dict:
        try:
            chosen = ask_directory(title="选择加密同步目录（本地 / NAS 共享文件夹）")
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"无法打开目录选择框: {exc}") from exc
        return {"cancelled": not chosen, "path": chosen or None}

    @app.get("/api/sync/status")
    def get_sync_status() -> dict:
        try:
            return sync_manager.remote_status()
        except SyncError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sync/push")
    def push_sync(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        running = [
            s["profile_id"]
            for s in (sessions.status() or [])
            if isinstance(s, dict) and s.get("status") in {"launching", "running", "stopping"}
        ]
        try:
            return sync_manager.push(
                passphrase=body.get("passphrase"),
                include_data=body.get("include_data"),
                running_ids=running,
            )
        except SyncError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sync/pull")
    def pull_sync(payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        running = [
            s["profile_id"]
            for s in (sessions.status() or [])
            if isinstance(s, dict) and s.get("status") in {"launching", "running", "stopping"}
        ]
        try:
            return sync_manager.pull(
                passphrase=body.get("passphrase"),
                overwrite=bool(body.get("overwrite", False)),
                running_ids=running,
            )
        except SyncError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ---------- Feature 5 & 6: Action Recorder & Network Responses ----------
    @app.post("/api/sessions/{profile_id}/recorder/start")
    def start_session_recorder(profile_id: str, payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        try:
            idx = int(body.get("index") or 0)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="index 必须是整数") from exc
        return _recorder_start_handler(
            profile_id,
            index=idx,
            capture_scroll=bool(body.get("capture_scroll", False)),
        )

    @app.post("/api/sessions/{profile_id}/recorder/stop")
    def stop_session_recorder(profile_id: str, payload: dict[str, Any] | None = None) -> dict:
        body = payload or {}
        try:
            idx = int(body.get("index") or 0)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="index 必须是整数") from exc
        return _recorder_stop_handler(profile_id, index=idx)

    @app.get("/api/sessions/{profile_id}/network")
    def list_session_network(
        profile_id: str, url_filter: str = "", limit: int = 20
    ) -> dict:
        return {
            "items": _session_network_responses(
                profile_id, url_filter=url_filter, limit=limit
            )
        }

    # ---------- Feature 8: Multi-Window Synchronizer ----------
    @app.get("/api/workspace/sync/status")
    def get_window_sync_status() -> dict:
        return synchronizer.status()

    @app.post("/api/workspace/sync/start")
    def start_window_sync(payload: dict[str, Any]) -> dict:
        body = payload or {}
        slaves = body.get("slave_ids")
        if not isinstance(slaves, list):
            raise HTTPException(status_code=400, detail="slave_ids 必须是列表")
        try:
            return synchronizer.start(
                master_id=str(body.get("master_id") or ""),
                slave_ids=slaves,
                jitter_min_ms=int(body.get("jitter_min_ms") if body.get("jitter_min_ms") is not None else 50),
                jitter_max_ms=int(body.get("jitter_max_ms") if body.get("jitter_max_ms") is not None else 220),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/workspace/sync/stop")
    def stop_window_sync() -> dict:
        return synchronizer.stop()

    @app.post("/api/workspace/sync/broadcast")
    def broadcast_window_sync(payload: dict[str, Any]) -> dict:
        body = payload or {}
        pids = body.get("profile_ids")
        steps = body.get("steps")
        if not isinstance(pids, list) or not isinstance(steps, list):
            raise HTTPException(status_code=400, detail="profile_ids 与 steps 必须是列表")
        try:
            return synchronizer.broadcast(
                pids,
                steps=steps,
                jitter_min_ms=int(body.get("jitter_min_ms") if body.get("jitter_min_ms") is not None else 50),
                jitter_max_ms=int(body.get("jitter_max_ms") if body.get("jitter_max_ms") is not None else 220),
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/remote-mcp/settings")
    def get_remote_mcp_settings() -> dict:
        return {
            **remote_mcp.store.get_settings(),
            "listener": remote_mcp.listener_status(),
            "log_path": str(remote_mcp.audit.log_path),
        }

    @app.put("/api/remote-mcp/settings")
    def update_remote_mcp_settings(payload: dict[str, Any]) -> dict:
        try:
            updated = remote_mcp.store.update_settings(
                enabled=payload["enabled"] if "enabled" in payload else None,
                host=payload["host"] if "host" in payload else None,
                port=payload["port"] if "port" in payload else None,
                allow_actions=(
                    payload["allow_actions"] if "allow_actions" in payload else None
                ),
                headless_launch=(
                    payload["headless_launch"]
                    if "headless_launch" in payload
                    else None
                ),
                allowed_hosts=(
                    payload["allowed_hosts"] if "allowed_hosts" in payload else None
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        listener = (
            remote_mcp.reconcile_listener()
            if manage_remote_listener
            else remote_mcp.listener_status()
        )
        return {
            **updated,
            "listener": listener,
            "log_path": str(remote_mcp.audit.log_path),
        }

    def _remote_mcp_payload(settings: dict[str, Any] | None = None) -> dict:
        base = settings if settings is not None else remote_mcp.store.get_settings()
        return {
            **base,
            "listener": remote_mcp.listener_status(),
            "log_path": str(remote_mcp.audit.log_path),
        }

    @app.post("/api/remote-mcp/tokens")
    def create_remote_mcp_token(payload: dict[str, Any] | None = None) -> dict:
        name = (payload or {}).get("name")
        token, meta, settings = remote_mcp.store.create_token(name=name)
        return {
            "token": token,
            "token_meta": meta,
            "settings": _remote_mcp_payload(settings),
        }

    @app.patch("/api/remote-mcp/tokens/{token_id}")
    def rename_remote_mcp_token(token_id: str, payload: dict[str, Any]) -> dict:
        try:
            settings = remote_mcp.store.update_token(
                token_id,
                name=(
                    str(payload["name"])
                    if "name" in payload and payload["name"] is not None
                    else None
                ),
                allowed_profile_ids=(
                    payload["allowed_profile_ids"]
                    if "allowed_profile_ids" in payload
                    and payload["allowed_profile_ids"] is not None
                    else None
                ),
                allow_actions=(
                    payload["allow_actions"] if "allow_actions" in payload else ...
                ),
                allow_totp=(
                    bool(payload["allow_totp"])
                    if "allow_totp" in payload and payload["allow_totp"] is not None
                    else None
                ),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="令牌不存在") from exc
        return _remote_mcp_payload(settings)

    @app.get("/api/remote-mcp/takeovers")
    def list_remote_mcp_takeovers() -> dict:
        return {"items": remote_mcp.list_takeovers()}

    @app.post("/api/remote-mcp/takeovers/{takeover_id}/dismiss")
    def dismiss_remote_mcp_takeover(takeover_id: str) -> dict:
        remote_mcp.dismiss_takeover(takeover_id)
        return {"ok": True}

    @app.post("/api/remote-mcp/takeovers/{takeover_id}/relaunch-headed")
    def relaunch_headed_for_takeover(takeover_id: str) -> dict:
        items = remote_mcp.list_takeovers()
        target = next((t for t in items if t["id"] == takeover_id), None)
        if target is None:
            raise HTTPException(status_code=404, detail="接管请求不存在")
        pid = target["profile_id"]
        profile = profile_or_404(pid)
        sessions.stop(pid)
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if sessions.status(pid).get("status") in {"stopped", "error"}:
                break
            time.sleep(0.15)
        try:
            res = sessions.launch(profile, headless=False)
        except SessionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        remote_mcp.dismiss_takeover(takeover_id)
        return {"ok": True, "session": res}

    @app.get("/api/tasks")
    def list_scheduled_tasks() -> list[dict]:
        return task_scheduler.list_tasks()

    @app.post("/api/tasks")
    def create_scheduled_task(payload: dict[str, Any]) -> dict:
        try:
            return task_scheduler.create_task(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/tasks/{task_id}")
    def update_scheduled_task(task_id: str, payload: dict[str, Any]) -> dict:
        try:
            return task_scheduler.update_task(task_id, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc

    @app.delete("/api/tasks/{task_id}")
    def delete_scheduled_task(task_id: str) -> dict:
        try:
            task_scheduler.delete_task(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/run")
    def run_scheduled_task_now(task_id: str) -> dict:
        try:
            return task_scheduler.run_task_now(task_id)
        except HTTPException:
            raise
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="任务不存在") from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/remote-mcp/tokens/{token_id}/rotate")
    def rotate_remote_mcp_token(token_id: str) -> dict:
        try:
            token, meta, settings = remote_mcp.store.rotate_token(token_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="令牌不存在") from exc
        return {
            "token": token,
            "token_meta": meta,
            "settings": _remote_mcp_payload(settings),
        }

    @app.post("/api/remote-mcp/tokens/{token_id}/copy")
    def copy_remote_mcp_token_by_id(token_id: str) -> dict:
        token = remote_mcp.store.get_token(token_id)
        if not token:
            raise HTTPException(status_code=404, detail="令牌不存在")
        return {"token": token}

    @app.delete("/api/remote-mcp/tokens/{token_id}")
    def delete_remote_mcp_token(token_id: str) -> dict:
        try:
            settings = remote_mcp.store.delete_token(token_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="令牌不存在") from exc
        return _remote_mcp_payload(settings)

    @app.post("/api/remote-mcp/token/generate")
    def generate_remote_mcp_token() -> dict:
        token, settings = remote_mcp.store.generate_token()
        return {
            "token": token,
            "settings": _remote_mcp_payload(settings),
        }

    @app.post("/api/remote-mcp/token/copy")
    def copy_remote_mcp_token() -> dict:
        token = remote_mcp.store.get_token()
        if not token:
            raise HTTPException(status_code=404, detail="尚未生成远程访问令牌")
        return {"token": token}

    @app.post("/api/remote-mcp/token/revoke")
    def revoke_remote_mcp_token() -> dict:
        settings = remote_mcp.store.revoke_token()
        return _remote_mcp_payload(settings)

    @app.get("/api/remote-mcp/logs")
    def list_remote_mcp_logs(limit: int = 50) -> dict:
        return {
            "entries": remote_mcp.audit.read_recent(limit=limit),
            "log_path": str(remote_mcp.audit.log_path),
        }

    @app.get("/api/remote-mcp/logs/shot/{shot_id}")
    def get_remote_mcp_log_shot(shot_id: str) -> FileResponse:
        path = remote_mcp.get_audit_shot_path(shot_id)
        if path is None:
            raise HTTPException(status_code=404, detail="报错现场截图不存在")
        return FileResponse(path, media_type="image/png")

    @app.get("/api/remote-mcp/tunnel-health")
    def get_remote_mcp_tunnel_health(force: bool = False) -> dict:
        return remote_mcp.check_tunnel_health(force=force)

    @app.post("/api/remote-mcp/logs/open")
    def open_remote_mcp_logs() -> dict:
        log_dir = remote_mcp.audit.log_path.parent
        log_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(log_dir))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {"ok": True, "path": str(log_dir)}

    app.add_route(
        "/mcp",
        remote_mcp.create_gated_asgi(),
        methods=["GET", "POST", "DELETE", "OPTIONS"],
    )

    if (UI_DIR / "index.html").exists():
        app.mount("/", StaticFiles(directory=UI_DIR, html=True), name="ui")
    return app


def _engine_info() -> dict:
    try:
        version = get_effective_version()
        binary = get_binary_path(version)
        if binary.exists():
            return {"available": True, "version": version, "binary": str(binary)}
        return {
            "available": False,
            "version": version,
            "binary": None,
            "error": "CloakBrowser 二进制尚未下载",
        }
    except Exception as exc:  # noqa: BLE001 - engine status should never crash API
        return {
            "available": False,
            "version": None,
            "binary": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _fetch_text(url: str) -> str:
    try:
        safe_url = validate_public_http_url(url, label="订阅链接", resolve_dns=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    max_bytes = 10 * 1024 * 1024
    proxies: list[str | None] = [None]
    env_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if env_proxy:
        proxies.append(env_proxy)
    else:
        proxies.append("http://127.0.0.1:7890")
    last_error: Exception | None = None
    for proxy in proxies:
        try:
            handlers = (
                [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
                if proxy
                else []
            )
            opener = urllib.request.build_opener(*handlers)
            request = urllib.request.Request(
                safe_url,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            with opener.open(request, timeout=30) as response:
                raw = response.read(max_bytes + 1)
                if len(raw) > max_bytes:
                    raise ValueError("订阅内容超过 10MB 大小限制")
                return raw.decode("utf-8")
        except Exception as exc:
            last_error = exc
    raise HTTPException(
        status_code=400,
        detail=f"订阅下载失败: {last_error}",
    ) from last_error
