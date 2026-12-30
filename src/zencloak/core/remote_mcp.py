"""Remote Streamable HTTP MCP server for ZenCloak.

Exposes the existing ZenCloak MCP toolset over Streamable HTTP (``/mcp``)
for cloud/remote AI connectors while keeping local stdio MCP untouched:

- Disabled by default; returns 404 when off and does not bind a port.
- Dedicated on-demand uvicorn listener that mounts ONLY ``/mcp`` (never
  exposing ``/api/*`` or the desktop UI) on ``127.0.0.1:18923`` by default.
- Host-header allowlist: only localhost/127.0.0.1/::1 and user-configured
  tunnel hostnames are accepted (prevents DNS rebinding).
- Independent Bearer token (>= 32 bytes random), stored DPAPI-encrypted on
  Windows in ``~/.zencloak/remote_mcp.json`` (excluded from backups/exports),
  verified with ``hmac.compare_digest``.
- Two-tier tool permissions: read/session tools enabled by default,
  ``act_page`` disabled by default behind an explicit toggle.
- Dual-dimension sliding-window rate limiting (token+IP and token global),
  120s per-tool execution timeout, and JSONL audit logging (never logging
  tokens or page text).
- ``screenshot_page`` returns base64 ``Image`` content in remote mode so
  cloud clients can view screenshots directly without local filesystem access.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import hmac
import json
import secrets
import sys
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, HTTPException
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

DEFAULT_REMOTE_MCP_HOST = "127.0.0.1"
DEFAULT_REMOTE_MCP_PORT = 18923
DEFAULT_RATE_LIMIT_PER_MIN = 60
DEFAULT_TOOL_TIMEOUT_SECONDS = 120.0

READ_AND_SESSION_TOOLS = frozenset(
    {
        "list_profiles",
        "list_sessions",
        "launch_session",
        "stop_session",
        "open_url",
        "list_pages",
        "read_page",
        "screenshot_page",
        "snapshot_page",
        "wait_for_selector",
        "get_network_responses",
        "fingerprint_health_check",
        "batch_health_check",
        "check_consistency",
        "request_human_takeover",
    }
)
ACTION_TOOLS = frozenset({"act_page"})
TOTP_TOOLS = frozenset({"get_totp_code"})
LOCAL_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

_CURRENT_CLIENT: contextvars.ContextVar[dict[str, Any] | None] = (
    contextvars.ContextVar("zencloak_remote_mcp_client", default=None)
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encrypt_token(token: str) -> tuple[str, str]:
    """Return (storage_kind, encoded_value). Uses Windows DPAPI when available."""
    if not token:
        return ("none", "")
    if sys.platform == "win32":
        from zencloak.core.secrets import encrypt_text

        return ("dpapi", encrypt_text(token))
    # Non-Windows fallback (only relevant in non-Windows CI/dev).
    return ("plain", token)


def _decrypt_token(kind: str, encoded: str) -> str:
    if not encoded or kind == "none":
        return ""
    if kind == "dpapi":
        if sys.platform != "win32":
            return ""
        from zencloak.core.secrets import decrypt_text

        try:
            return decrypt_text(encoded)
        except OSError:
            return ""
    if kind == "plain":
        return encoded
    return ""


def normalize_allowed_host(raw: str) -> str | None:
    """Normalize a user-provided tunnel domain or host[:port] entry."""
    text = str(raw or "").strip()
    if not text:
        return None
    if "://" in text:
        parsed = urlsplit(text)
        host = parsed.hostname or ""
        port = parsed.port
    else:
        # Strip any accidental path or query suffix.
        text = text.split("/", 1)[0].split("?", 1)[0].strip()
        if not text:
            return None
        parsed = urlsplit(f"//{text}")
        host = parsed.hostname or ""
        port = parsed.port
    host = host.strip().lower().rstrip(".")
    if not host or any(ch.isspace() for ch in host):
        return None
    if port is not None:
        return f"{host}:{port}"
    return host


def normalize_allowed_hosts(entries: list[str] | str | None) -> list[str]:
    if entries is None:
        return []
    if isinstance(entries, str):
        raw_items = entries.replace(",", "\n").splitlines()
    else:
        raw_items = list(entries)
    seen: set[str] = set()
    result: list[str] = []
    for item in raw_items:
        norm = normalize_allowed_host(item)
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def parse_host_header(host_header: str | None) -> tuple[str, str]:
    """Return (hostname_lower, host_with_port_lower) from an HTTP Host header."""
    raw = str(host_header or "").strip()
    if not raw or any(ch.isspace() for ch in raw):
        return ("", "")
    try:
        parsed = urlsplit(f"//{raw}")
    except ValueError:
        return ("", "")
    hostname = (parsed.hostname or "").lower().rstrip(".")
    if not hostname:
        return ("", "")
    try:
        port = parsed.port
    except ValueError:
        return ("", "")
    full = f"{hostname}:{port}" if port is not None else hostname
    return (hostname, full)


def is_host_allowed(host_header: str | None, allowed_hosts: list[str]) -> bool:
    hostname, full = parse_host_header(host_header)
    if not hostname:
        return False
    if hostname in LOCAL_ALLOWED_HOSTS:
        return True
    allowed = set(allowed_hosts)
    return hostname in allowed or full in allowed


def extract_client_ip(scope: Scope) -> str:
    headers = {
        k.decode("latin-1").lower(): v.decode("latin-1")
        for k, v in scope.get("headers") or ()
    }
    cf_ip = headers.get("cf-connecting-ip", "").strip()
    if cf_ip:
        return cf_ip
    xff = headers.get("x-forwarded-for", "").strip()
    if xff:
        first = xff.split(",", 1)[0].strip()
        if first:
            return first
    client = scope.get("client")
    if client and len(client) >= 1 and client[0]:
        return str(client[0])
    return "unknown"


class DualRateLimiter:
    """Sliding-window rate limiter enforcing both (token, ip) and token limits."""

    def __init__(
        self,
        max_requests: int = DEFAULT_RATE_LIMIT_PER_MIN,
        window_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = float(window_seconds)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._by_token_ip: dict[tuple[str, str], deque[float]] = {}
        self._by_token: dict[str, deque[float]] = {}

    def allow(self, token: str, client_ip: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds)."""
        now = self._clock()
        cutoff = now - self.window_seconds
        token_fp = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
        pair_key = (token_fp, client_ip or "unknown")
        with self._lock:
            pair_bucket = self._by_token_ip.setdefault(pair_key, deque())
            token_bucket = self._by_token.setdefault(token_fp, deque())
            while pair_bucket and pair_bucket[0] <= cutoff:
                pair_bucket.popleft()
            while token_bucket and token_bucket[0] <= cutoff:
                token_bucket.popleft()
            if len(self._by_token_ip) > 512:
                stale = [k for k, q in self._by_token_ip.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    self._by_token_ip.pop(k, None)
            if len(pair_bucket) >= self.max_requests:
                retry = max(1, int(self.window_seconds - (now - pair_bucket[0])) + 1)
                return (False, retry)
            if len(token_bucket) >= self.max_requests:
                retry = max(1, int(self.window_seconds - (now - token_bucket[0])) + 1)
                return (False, retry)
            pair_bucket.append(now)
            token_bucket.append(now)
            return (True, 0)


class RemoteAuditLogger:
    """Append-only JSONL audit log for remote MCP calls (no tokens, no page text)."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = log_path
        self._lock = threading.Lock()

    def record(
        self,
        *,
        tool: str,
        profile_id: str | None,
        profile_name: str | None,
        ok: bool,
        duration_ms: int,
        error: str | None = None,
        client_ip: str | None = None,
        client_name: str | None = None,
        token_id: str | None = None,
        screenshot_id: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "timestamp": _utc_now(),
            "tool": tool,
            "profile_id": profile_id,
            "profile_name": profile_name,
            "ok": bool(ok),
            "duration_ms": int(duration_ms),
        }
        if client_name:
            entry["client_name"] = client_name
        if token_id:
            entry["token_id"] = token_id
        if client_ip:
            entry["client_ip"] = client_ip
        if screenshot_id:
            entry["screenshot_id"] = screenshot_id
        if error:
            clean = " ".join(str(error).split())[:200]
            entry["error"] = clean
        line = json.dumps(entry, ensure_ascii=False)
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._lock:
            if not self.log_path.exists():
                return []
            try:
                lines = self.log_path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []
        entries: list[dict[str, Any]] = []
        for raw in reversed(lines[-limit:]):
            try:
                entries.append(json.loads(raw))
            except ValueError:
                continue
        return entries


class RemoteMcpStore:
    """Persists remote MCP settings and per-AI DPAPI-encrypted tokens in remote_mcp.json."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.config_path = self.data_dir / "remote_mcp.json"
        self._lock = threading.Lock()

    def _default_raw(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "host": DEFAULT_REMOTE_MCP_HOST,
            "port": DEFAULT_REMOTE_MCP_PORT,
            "allow_actions": False,
            "headless_launch": False,
            "allowed_hosts": [],
            "tokens": [],
        }

    @staticmethod
    def _clean_token_name(name: str | None, fallback: str = "默认令牌") -> str:
        text = " ".join(str(name or "").split()).strip()
        if not text:
            return fallback
        return text[:40]

    def _read_raw_unlocked(self) -> dict[str, Any]:
        data = self._default_raw()
        if not self.config_path.exists():
            return data
        try:
            loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return data
        if not isinstance(loaded, dict):
            return data
        data["enabled"] = bool(loaded.get("enabled", False))
        host = str(loaded.get("host") or DEFAULT_REMOTE_MCP_HOST).strip()
        data["host"] = host if host in {"127.0.0.1", "0.0.0.0"} else DEFAULT_REMOTE_MCP_HOST
        try:
            port = int(loaded.get("port", DEFAULT_REMOTE_MCP_PORT))
        except (TypeError, ValueError):
            port = DEFAULT_REMOTE_MCP_PORT
        data["port"] = port if 1024 <= port <= 65535 else DEFAULT_REMOTE_MCP_PORT
        data["allow_actions"] = bool(loaded.get("allow_actions", False))
        data["headless_launch"] = bool(loaded.get("headless_launch", False))
        data["allowed_hosts"] = normalize_allowed_hosts(loaded.get("allowed_hosts"))

        tokens: list[dict[str, Any]] = []
        raw_tokens = loaded.get("tokens")
        if isinstance(raw_tokens, list):
            for item in raw_tokens:
                if not isinstance(item, dict):
                    continue
                tid = str(item.get("id") or "").strip()
                storage = str(item.get("storage") or "none")
                value = str(item.get("value") or "")
                if not tid or not value or storage == "none":
                    continue
                raw_allowed = item.get("allowed_profile_ids")
                allowed_ids = (
                    [str(x).strip() for x in raw_allowed if str(x).strip()]
                    if isinstance(raw_allowed, list)
                    else []
                )
                raw_allow_actions = item.get("allow_actions")
                allow_actions = (
                    bool(raw_allow_actions)
                    if isinstance(raw_allow_actions, bool)
                    else None
                )
                tokens.append(
                    {
                        "id": tid,
                        "name": self._clean_token_name(item.get("name")),
                        "storage": storage,
                        "value": value,
                        "created_at": item.get("created_at"),
                        "updated_at": item.get("updated_at") or item.get("created_at"),
                        "last_used_at": item.get("last_used_at"),
                        "allowed_profile_ids": allowed_ids,
                        "allow_actions": allow_actions,
                        "allow_totp": bool(item.get("allow_totp", False)),
                    }
                )
        elif loaded.get("token_value") and str(loaded.get("token_storage") or "none") != "none":
            # Seamless migration from single-token v0.10.0 config: keep existing
            # token working without forcing the user to reconfigure clients.
            tokens.append(
                {
                    "id": "default",
                    "name": "默认令牌",
                    "storage": str(loaded.get("token_storage")),
                    "value": str(loaded.get("token_value")),
                    "created_at": loaded.get("token_updated_at"),
                    "updated_at": loaded.get("token_updated_at"),
                    "last_used_at": None,
                    "allowed_profile_ids": [],
                    "allow_actions": None,
                    "allow_totp": False,
                }
            )
        data["tokens"] = tokens
        return data

    def _write_raw_unlocked(self, data: dict[str, Any]) -> None:
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.config_path)

    @staticmethod
    def _public_token_meta(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item["id"],
            "name": item["name"],
            "created_at": item.get("created_at"),
            "updated_at": item.get("updated_at"),
            "last_used_at": item.get("last_used_at"),
            "allowed_profile_ids": list(item.get("allowed_profile_ids") or []),
            "allow_actions": item.get("allow_actions"),
            "allow_totp": bool(item.get("allow_totp", False)),
        }

    def get_settings(self) -> dict[str, Any]:
        """Return safe settings summary (never includes raw token)."""
        with self._lock:
            raw = self._read_raw_unlocked()
            valid_tokens = [
                self._public_token_meta(t)
                for t in raw["tokens"]
                if _decrypt_token(t["storage"], t["value"])
            ]
        latest_updated = max(
            (t.get("updated_at") or "" for t in valid_tokens),
            default=None,
        ) or None
        return {
            "enabled": raw["enabled"],
            "host": raw["host"],
            "port": raw["port"],
            "allow_actions": raw["allow_actions"],
            "headless_launch": raw["headless_launch"],
            "allowed_hosts": list(raw["allowed_hosts"]),
            "tokens": valid_tokens,
            "has_token": bool(valid_tokens),
            "token_updated_at": latest_updated,
        }

    def get_token(self, token_id: str | None = None) -> str:
        with self._lock:
            raw = self._read_raw_unlocked()
            if not raw["tokens"]:
                return ""
            if token_id is None:
                first = raw["tokens"][0]
                return _decrypt_token(first["storage"], first["value"])
            for item in raw["tokens"]:
                if item["id"] == token_id:
                    return _decrypt_token(item["storage"], item["value"])
            return ""

    def verify_bearer(self, auth_header: str | None) -> dict[str, str] | None:
        """Verify ``Authorization: Bearer <token>``.

        Returns ``{"token": ..., "token_id": ..., "client_name": ...}`` on match,
        or None on failure. Compares every configured token in constant time.
        """
        if not auth_header or not auth_header.startswith("Bearer "):
            return None
        provided = auth_header[7:].strip()
        if not provided:
            return None
        with self._lock:
            raw = self._read_raw_unlocked()
            candidates = [
                (
                    item["id"],
                    item["name"],
                    list(item.get("allowed_profile_ids") or []),
                    item.get("allow_actions"),
                    bool(item.get("allow_totp", False)),
                    _decrypt_token(item["storage"], item["value"]),
                )
                for item in raw["tokens"]
            ]
        matched: dict[str, Any] | None = None
        for tid, name, allowed_ids, allow_actions, allow_totp, expected in candidates:
            if expected and hmac.compare_digest(expected, provided):
                matched = {
                    "token": provided,
                    "token_id": tid,
                    "client_name": name,
                    "allowed_profile_ids": allowed_ids,
                    "allow_actions": allow_actions,
                    "allow_totp": allow_totp,
                }
        return matched

    def touch_token_used(self, token_id: str) -> None:
        with self._lock:
            raw = self._read_raw_unlocked()
            changed = False
            for item in raw["tokens"]:
                if item["id"] == token_id:
                    item["last_used_at"] = _utc_now()
                    changed = True
                    break
            if changed:
                self._write_raw_unlocked(raw)

    def update_settings(
        self,
        *,
        enabled: bool | None = None,
        host: str | None = None,
        port: int | None = None,
        allow_actions: bool | None = None,
        headless_launch: bool | None = None,
        allowed_hosts: list[str] | str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
            if enabled is not None:
                raw["enabled"] = bool(enabled)
            if host is not None:
                h = str(host).strip()
                if h not in {"127.0.0.1", "0.0.0.0"}:
                    raise ValueError("监听地址仅支持 127.0.0.1 或 0.0.0.0")
                raw["host"] = h
            if port is not None:
                try:
                    p = int(port)
                except (TypeError, ValueError) as exc:
                    raise ValueError("端口必须是 1024-65535 之间的整数") from exc
                if not (1024 <= p <= 65535):
                    raise ValueError("端口必须在 1024-65535 之间")
                raw["port"] = p
            if allow_actions is not None:
                raw["allow_actions"] = bool(allow_actions)
            if headless_launch is not None:
                raw["headless_launch"] = bool(headless_launch)
            if allowed_hosts is not None:
                raw["allowed_hosts"] = normalize_allowed_hosts(allowed_hosts)
            self._write_raw_unlocked(raw)
        return self.get_settings()

    def create_token(self, name: str | None = None) -> tuple[str, dict[str, Any], dict[str, Any]]:
        """Create a new per-AI token, return (raw_token, token_meta, settings)."""
        token = secrets.token_urlsafe(32)
        kind, encoded = _encrypt_token(token)
        now = _utc_now()
        with self._lock:
            raw = self._read_raw_unlocked()
            fallback = f"AI-{len(raw['tokens']) + 1}"
            item = {
                "id": uuid.uuid4().hex[:10],
                "name": self._clean_token_name(name, fallback=fallback),
                "storage": kind,
                "value": encoded,
                "created_at": now,
                "updated_at": now,
                "last_used_at": None,
                "allowed_profile_ids": [],
                "allow_actions": None,
                "allow_totp": False,
            }
            raw["tokens"].append(item)
            self._write_raw_unlocked(raw)
        return token, self._public_token_meta(item), self.get_settings()

    def update_token(
        self,
        token_id: str,
        *,
        name: str | None = None,
        allowed_profile_ids: list[str] | None = None,
        allow_actions: Any = ...,
        allow_totp: bool | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
            for item in raw["tokens"]:
                if item["id"] == token_id:
                    if name is not None:
                        clean = " ".join(str(name or "").split()).strip()
                        if not clean:
                            raise ValueError("AI 名称不能为空")
                        item["name"] = clean[:40]
                    if allowed_profile_ids is not None:
                        if not isinstance(allowed_profile_ids, list):
                            raise ValueError("allowed_profile_ids 必须是列表")
                        cleaned_ids = []
                        seen: set[str] = set()
                        for pid in allowed_profile_ids:
                            p = str(pid or "").strip()
                            if p and p not in seen:
                                seen.add(p)
                                cleaned_ids.append(p)
                        item["allowed_profile_ids"] = cleaned_ids
                    if allow_actions is not ...:
                        if allow_actions is None or allow_actions == "":
                            item["allow_actions"] = None
                        else:
                            item["allow_actions"] = bool(allow_actions)
                    if allow_totp is not None:
                        item["allow_totp"] = bool(allow_totp)
                    self._write_raw_unlocked(raw)
                    break
            else:
                raise KeyError("令牌不存在")
        return self.get_settings()

    def rename_token(self, token_id: str, name: str) -> dict[str, Any]:
        return self.update_token(token_id, name=name)

    def rotate_token(self, token_id: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        token = secrets.token_urlsafe(32)
        kind, encoded = _encrypt_token(token)
        now = _utc_now()
        with self._lock:
            raw = self._read_raw_unlocked()
            target = None
            for item in raw["tokens"]:
                if item["id"] == token_id:
                    item["storage"] = kind
                    item["value"] = encoded
                    item["updated_at"] = now
                    target = item
                    break
            if target is None:
                raise KeyError("令牌不存在")
            self._write_raw_unlocked(raw)
        return token, self._public_token_meta(target), self.get_settings()

    def delete_token(self, token_id: str) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
            before = len(raw["tokens"])
            raw["tokens"] = [item for item in raw["tokens"] if item["id"] != token_id]
            if len(raw["tokens"]) == before:
                raise KeyError("令牌不存在")
            self._write_raw_unlocked(raw)
        return self.get_settings()

    # Legacy single-token helpers (kept for backward compatibility)
    def generate_token(self) -> tuple[str, dict[str, Any]]:
        """Create or rotate the first token, return (token, settings)."""
        with self._lock:
            raw = self._read_raw_unlocked()
            first_id = raw["tokens"][0]["id"] if raw["tokens"] else None
        if first_id is not None:
            token, _, settings = self.rotate_token(first_id)
            return token, settings
        token, _, settings = self.create_token("默认令牌")
        return token, settings

    def revoke_token(self) -> dict[str, Any]:
        with self._lock:
            raw = self._read_raw_unlocked()
            raw["tokens"] = []
            self._write_raw_unlocked(raw)
        return self.get_settings()


def _redact_profile_for_remote(profile: dict[str, Any]) -> dict[str, Any]:
    """Remove plaintext credentials before exposing profile data to remote AI."""
    redacted = dict(profile)
    proxy = redacted.get("proxy")
    if isinstance(proxy, dict):
        sanitized = {k: v for k, v in proxy.items() if k != "password"}
        sanitized["has_password"] = bool(proxy.get("password"))
        redacted["proxy"] = sanitized
    if redacted.get("proxy_rotation_url"):
        redacted["proxy_rotation_url"] = None
        redacted["has_proxy_rotation_url"] = True
    has_totp = bool(redacted.get("totp_key") or redacted.get("has_totp"))
    redacted["totp_key"] = None
    redacted["has_totp"] = has_totp
    return redacted


def _validate_remote_target_url(url: str) -> str:
    from zencloak.core.proxy_uri import validate_public_http_url

    return validate_public_http_url(url, label="远程打开网址", resolve_dns=True)


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=1)


def _format_error(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        return f"ZenCloak API 错误 {exc.status_code}: {exc.detail}"
    return str(exc) or type(exc).__name__


class _GatedRemoteMcpASGI:
    """ASGI class (not a plain function) so Starlette Route invokes it as raw ASGI."""

    def __init__(self, runtime: "RemoteMcpRuntime", inner: ASGIApp) -> None:
        self._runtime = runtime
        self._inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._inner(scope, receive, send)
            return

        cfg = self._runtime.store.get_settings()
        if not cfg["enabled"]:
            resp = JSONResponse(status_code=404, content={"detail": "远程 MCP 未开启"})
            await resp(scope, receive, send)
            return

        request = Request(scope)
        if not is_host_allowed(request.headers.get("host"), cfg["allowed_hosts"]):
            resp = JSONResponse(
                status_code=421,
                content={"detail": "Host 未在允许的白名单中"},
            )
            await resp(scope, receive, send)
            return

        auth_info = self._runtime.store.verify_bearer(request.headers.get("authorization"))
        if auth_info is None:
            resp = JSONResponse(
                status_code=401,
                content={"detail": "未授权：缺少或无效的远程访问令牌"},
                headers={"WWW-Authenticate": "Bearer"},
            )
            await resp(scope, receive, send)
            return

        client_ip = extract_client_ip(scope)
        allowed, retry_after = self._runtime.limiter.allow(auth_info["token"], client_ip)
        if not allowed:
            resp = JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后重试"},
                headers={"Retry-After": str(retry_after)},
            )
            await resp(scope, receive, send)
            return

        ctx_token = _CURRENT_CLIENT.set(
            {
                "token_id": auth_info["token_id"],
                "client_name": auth_info["client_name"],
                "client_ip": client_ip,
                "allowed_profile_ids": auth_info.get("allowed_profile_ids") or [],
                "allow_actions": auth_info.get("allow_actions"),
                "allow_totp": bool(auth_info.get("allow_totp", False)),
            }
        )
        try:
            await self._inner(scope, receive, send)
        finally:
            _CURRENT_CLIENT.reset(ctx_token)


class RemoteMcpRuntime:
    """Coordinates remote MCP Streamable HTTP endpoint, auth, rate limit, audit & listener."""

    def __init__(
        self,
        *,
        data_dir: Path,
        handlers: dict[str, Callable[..., Any]],
        resolve_profile_name: Callable[[str | None], str | None],
        rate_limit_per_min: int = DEFAULT_RATE_LIMIT_PER_MIN,
        tool_timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS,
    ) -> None:
        self.store = RemoteMcpStore(data_dir)
        self.audit = RemoteAuditLogger(Path(data_dir) / "logs" / "remote_mcp_audit.jsonl")
        self.audit_shots_dir = Path(data_dir) / "logs" / "audit_shots"
        self.limiter = DualRateLimiter(max_requests=rate_limit_per_min, window_seconds=60.0)
        self.tool_timeout_seconds = float(tool_timeout_seconds)
        self._handlers = handlers
        self._resolve_profile_name = resolve_profile_name

        # Dedicated standalone uvicorn listener state
        self._listener_lock = threading.RLock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._bound_host: str | None = None
        self._bound_port: int | None = None
        self._last_error: str | None = None

        # Pending human takeover alerts raised by remote AI agents
        self._takeover_lock = threading.Lock()
        self._takeovers: list[dict[str, Any]] = []

        # Active tunnel health watchdog state
        self._tunnel_lock = threading.Lock()
        self._tunnel_cache: dict[str, Any] | None = None
        self._tunnel_checked_mono: float = 0.0
        self._tunnel_prev_ok: dict[str, bool] = {}
        self._tunnel_stop_event = threading.Event()
        self._tunnel_thread: threading.Thread | None = None
        self._tunnel_prober: Callable[[str], dict[str, Any]] = self._default_probe_tunnel_host

        self._mcp = self._build_mcp_server()
        self._mcp_asgi = self._mcp.streamable_http_app()

    def get_audit_shot_path(self, shot_id: str) -> Path | None:
        clean = str(shot_id or "").strip()
        if not clean or not all(c in "0123456789abcdef" for c in clean) or len(clean) > 24:
            return None
        candidate = (self.audit_shots_dir / f"{clean}.png").resolve()
        try:
            root = self.audit_shots_dir.resolve()
            if not candidate.is_relative_to(root) or not candidate.is_file():
                return None
        except OSError:
            return None
        return candidate

    def _capture_error_screenshot(self, profile_id: str | None) -> str | None:
        """Best-effort capture of the active page when a remote tool fails."""
        if not profile_id:
            return None
        shot_fn = self._handlers.get("screenshot_page")
        if shot_fn is None:
            return None
        try:
            res = shot_fn(profile_id, 0)
            src = Path(res["path"]) if isinstance(res, dict) and res.get("path") else None
            if src is None or not src.is_file():
                return None
            self.audit_shots_dir.mkdir(parents=True, exist_ok=True)
            shot_id = uuid.uuid4().hex[:12]
            dst = self.audit_shots_dir / f"{shot_id}.png"
            dst.write_bytes(src.read_bytes())
            try:
                src.unlink(missing_ok=True)
            except OSError:
                pass
            # Prune old shots (keep latest 30)
            shots = sorted(
                self.audit_shots_dir.glob("*.png"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in shots[30:]:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass
            return shot_id
        except Exception:  # noqa: BLE001 - never break error reporting
            return None

    def list_takeovers(self) -> list[dict[str, Any]]:
        with self._takeover_lock:
            return [dict(item) for item in self._takeovers]

    def dismiss_takeover(self, takeover_id: str) -> bool:
        with self._takeover_lock:
            before = len(self._takeovers)
            self._takeovers = [t for t in self._takeovers if t["id"] != takeover_id]
            return len(self._takeovers) < before

    def _add_takeover(
        self,
        *,
        profile_id: str,
        profile_name: str | None,
        client_name: str | None,
        reason: str,
    ) -> dict[str, Any]:
        entry = {
            "id": uuid.uuid4().hex[:10],
            "profile_id": profile_id,
            "profile_name": profile_name or profile_id,
            "client_name": client_name or "远程 AI",
            "reason": " ".join(str(reason or "需要人工协助完成验证").split())[:200],
            "created_at": _utc_now(),
        }
        with self._takeover_lock:
            # Replace any older pending alert for the same profile
            self._takeovers = [
                t for t in self._takeovers if t["profile_id"] != profile_id
            ]
            self._takeovers.insert(0, entry)
            self._takeovers = self._takeovers[:10]
        return entry

    def _build_mcp_server(self) -> FastMCP:
        # Disable SDK's hardcoded localhost-only DNS rebinding check because our
        # outer ASGI gate enforces a strict Host allowlist (localhost + user's
        # configured tunnel domains).
        server = FastMCP(
            "zencloak-remote",
            streamable_http_path="/mcp",
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=False
            ),
        )

        async def _call_tool(
            tool_name: str,
            profile_id: str | None,
            fn: Callable[..., Any],
            *args: Any,
            **kwargs: Any,
        ) -> Any:
            started = time.monotonic()
            profile_name = self._resolve_profile_name(profile_id)
            client_ctx = _CURRENT_CLIENT.get() or {}
            client_name = client_ctx.get("client_name")
            token_id = client_ctx.get("token_id")
            client_ip = client_ctx.get("client_ip")
            allowed_pids = client_ctx.get("allowed_profile_ids") or []
            token_allow_actions = client_ctx.get("allow_actions")
            if token_id:
                try:
                    self.store.touch_token_used(token_id)
                except Exception:  # noqa: BLE001 - never fail tool call on timestamp update
                    pass
            # Enforce per-AI profile allowlist when configured
            if profile_id and allowed_pids and profile_id not in allowed_pids:
                err = f"当前 AI 令牌无权访问档案 {profile_name or profile_id}（不在该令牌的档案白名单内）"
                self.audit.record(
                    tool=tool_name,
                    profile_id=profile_id,
                    profile_name=profile_name,
                    ok=False,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                    client_ip=client_ip,
                    client_name=client_name,
                    token_id=token_id,
                )
                raise RuntimeError(err)
            if tool_name in ACTION_TOOLS:
                effective_allow_actions = (
                    token_allow_actions
                    if isinstance(token_allow_actions, bool)
                    else bool(self.store.get_settings().get("allow_actions"))
                )
                if not effective_allow_actions:
                    err = "远程页面交互动作（act_page）已禁用，请在 ZenCloak 设置中开启"
                    self.audit.record(
                        tool=tool_name,
                        profile_id=profile_id,
                        profile_name=profile_name,
                        ok=False,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        error=err,
                        client_ip=client_ip,
                        client_name=client_name,
                        token_id=token_id,
                    )
                    raise RuntimeError(err)
            if tool_name in TOTP_TOOLS and not bool(client_ctx.get("allow_totp", False)):
                err = "当前 AI 令牌未开启读取 2FA 验证码权限，请在 ZenCloak 设置页为该令牌勾选「允许读取 2FA」"
                self.audit.record(
                    tool=tool_name,
                    profile_id=profile_id,
                    profile_name=profile_name,
                    ok=False,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                    client_ip=client_ip,
                    client_name=client_name,
                    token_id=token_id,
                )
                raise RuntimeError(err)
            try:
                result = await asyncio.wait_for(
                    asyncio.to_thread(fn, *args, **kwargs),
                    timeout=self.tool_timeout_seconds,
                )
            except asyncio.TimeoutError as exc:
                err = f"工具调用超时（超过 {int(self.tool_timeout_seconds)} 秒）"
                self.audit.record(
                    tool=tool_name,
                    profile_id=profile_id,
                    profile_name=profile_name,
                    ok=False,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                    client_ip=client_ip,
                    client_name=client_name,
                    token_id=token_id,
                )
                raise RuntimeError(err) from exc
            except Exception as exc:  # noqa: BLE001 - surface clean tool error & audit
                err = _format_error(exc)
                shot_id = await asyncio.to_thread(self._capture_error_screenshot, profile_id)
                self.audit.record(
                    tool=tool_name,
                    profile_id=profile_id,
                    profile_name=profile_name,
                    ok=False,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    error=err,
                    client_ip=client_ip,
                    client_name=client_name,
                    token_id=token_id,
                    screenshot_id=shot_id,
                )
                raise RuntimeError(err) from exc

            self.audit.record(
                tool=tool_name,
                profile_id=profile_id,
                profile_name=profile_name,
                ok=True,
                duration_ms=int((time.monotonic() - started) * 1000),
                client_ip=client_ip,
                client_name=client_name,
                token_id=token_id,
            )
            return result

        @server.tool()
        async def list_profiles() -> str:
            """列出当前 AI 令牌有权访问的指纹档案（已脱敏代理密码）。"""
            profiles = await _call_tool(
                "list_profiles", None, self._handlers["list_profiles"]
            )
            allowed = (_CURRENT_CLIENT.get() or {}).get("allowed_profile_ids") or []
            allowed_set = set(allowed)
            safe = [
                _redact_profile_for_remote(p)
                for p in (profiles or [])
                if isinstance(p, dict) and (not allowed_set or p.get("id") in allowed_set)
            ]
            return _json_text(safe)

        @server.tool()
        async def list_sessions() -> str:
            """列出当前会话状态（仅包含该 AI 令牌白名单内的档案）。"""
            sessions_list = await _call_tool(
                "list_sessions", None, self._handlers["list_sessions"]
            )
            allowed = (_CURRENT_CLIENT.get() or {}).get("allowed_profile_ids") or []
            allowed_set = set(allowed)
            if allowed_set and isinstance(sessions_list, list):
                sessions_list = [
                    s
                    for s in sessions_list
                    if isinstance(s, dict) and s.get("profile_id") in allowed_set
                ]
            return _json_text(sessions_list)

        @server.tool()
        async def launch_session(profile_id: str) -> str:
            """启动指定档案的浏览器窗口（若设置页开启后台无头模式则静默后台启动）。"""
            headless = bool(self.store.get_settings().get("headless_launch", False))
            return _json_text(
                await _call_tool(
                    "launch_session",
                    profile_id,
                    self._handlers["launch_session"],
                    profile_id,
                    headless,
                )
            )

        @server.tool()
        async def stop_session(profile_id: str) -> str:
            """停止指定档案的浏览器窗口。"""
            return _json_text(
                await _call_tool(
                    "stop_session",
                    profile_id,
                    self._handlers["stop_session"],
                    profile_id,
                )
            )

        @server.tool()
        async def open_url(profile_id: str, url: str, background: bool = True) -> str:
            """在指定档案的浏览器里打开一个公网 http/https 网址（默认后台打开，返回 page_index）。"""
            def _open_checked() -> Any:
                safe_url = _validate_remote_target_url(url)
                return self._handlers["open_url"](
                    profile_id, {"url": safe_url, "background": background}
                )

            return _json_text(await _call_tool("open_url", profile_id, _open_checked))

        @server.tool()
        async def list_pages(profile_id: str) -> str:
            """列出指定档案浏览器当前打开的标签页（索引、URL、标题）。"""
            return _json_text(
                await _call_tool(
                    "list_pages",
                    profile_id,
                    self._handlers["list_pages"],
                    profile_id,
                )
            )

        @server.tool()
        async def read_page(profile_id: str, index: int, max_chars: int = 12000) -> str:
            """读取指定标签页的正文文本（按 index，内容截断到 max_chars）。"""
            return _json_text(
                await _call_tool(
                    "read_page",
                    profile_id,
                    self._handlers["read_page"],
                    profile_id,
                    index,
                    max_chars,
                )
            )

        @server.tool()
        async def screenshot_page(profile_id: str, index: int) -> Image:
            """对指定标签页截图，远程模式直接返回 PNG 图片数据（base64）。"""
            result = await _call_tool(
                "screenshot_page",
                profile_id,
                self._handlers["screenshot_page"],
                profile_id,
                index,
            )
            shot_path = result.get("path") if isinstance(result, dict) else None
            if not shot_path or not Path(shot_path).is_file():
                raise RuntimeError("截图文件不存在或读取失败")
            png_bytes = await asyncio.to_thread(Path(shot_path).read_bytes)
            return Image(data=png_bytes, format="png")

        @server.tool()
        async def snapshot_page(
            profile_id: str, index: int, max_chars: int = 12000
        ) -> str:
            """获取指定标签页的结构化 ARIA 快照，便于定位页面元素。"""
            return _json_text(
                await _call_tool(
                    "snapshot_page",
                    profile_id,
                    self._handlers["snapshot_page"],
                    profile_id,
                    index,
                    max_chars,
                )
            )

        @server.tool()
        async def act_page(
            profile_id: str,
            index: int,
            steps: list[dict],
            return_snapshot: bool = True,
        ) -> str:
            """在指定标签页执行交互步骤（远程默认禁用，需在设置页手动开启）。"""
            def _act_checked() -> Any:
                for step in steps or []:
                    if (
                        isinstance(step, dict)
                        and str(step.get("action") or "").strip().lower() == "goto"
                    ):
                        _validate_remote_target_url(str(step.get("url") or ""))
                return self._handlers["act_page"](
                    profile_id,
                    index,
                    {"steps": steps, "return_snapshot": return_snapshot},
                )

            return _json_text(await _call_tool("act_page", profile_id, _act_checked))

        @server.tool()
        async def fingerprint_health_check(profile_id: str) -> str:
            """对运行中的档案做指纹体检，返回 pass/warn/fail 检查项列表。"""
            return _json_text(
                await _call_tool(
                    "fingerprint_health_check",
                    profile_id,
                    self._handlers["fingerprint_health_check"],
                    profile_id,
                )
            )

        @server.tool()
        async def check_consistency(profile_id: str) -> str:
            """检查档案时区/语言与代理出口 IP 是否一致，返回警告列表。"""
            return _json_text(
                await _call_tool(
                    "check_consistency",
                    profile_id,
                    self._handlers["check_consistency"],
                    profile_id,
                )
            )

        @server.tool()
        async def wait_for_selector(
            profile_id: str,
            index: int,
            selector: str,
            timeout_ms: int = 10000,
        ) -> str:
            """等待指定标签页上的元素出现（支持 Playwright 语义选择器），返回最新页面快照。"""
            clean_selector = str(selector or "").strip()
            if not clean_selector:
                raise RuntimeError("selector 不能为空")
            return _json_text(
                await _call_tool(
                    "wait_for_selector",
                    profile_id,
                    self._handlers["act_page"],
                    profile_id,
                    index,
                    {
                        "steps": [
                            {
                                "action": "wait",
                                "selector": clean_selector,
                                "ms": min(max(int(timeout_ms), 500), 30000),
                            }
                        ],
                        "return_snapshot": True,
                    },
                )
            )

        @server.tool()
        async def batch_health_check() -> str:
            """一次对所有当前运行中（且在白名单内）的档案执行指纹体检并汇总结果。"""
            def _run_batch() -> list[dict[str, Any]]:
                all_sessions = self._handlers["list_sessions"]() or []
                allowed = (_CURRENT_CLIENT.get() or {}).get("allowed_profile_ids") or []
                allowed_set = set(allowed)
                results: list[dict[str, Any]] = []
                for sess in all_sessions:
                    if not isinstance(sess, dict) or sess.get("status") != "running":
                        continue
                    pid = sess.get("profile_id")
                    if not pid or (allowed_set and pid not in allowed_set):
                        continue
                    pname = self._resolve_profile_name(pid)
                    try:
                        report = self._handlers["fingerprint_health_check"](pid)
                        results.append(
                            {
                                "profile_id": pid,
                                "profile_name": pname,
                                "ok": True,
                                "summary": report.get("summary"),
                                "issues": [
                                    c
                                    for c in (report.get("checks") or [])
                                    if c.get("status") != "pass"
                                ],
                            }
                        )
                    except Exception as exc:  # noqa: BLE001
                        results.append(
                            {
                                "profile_id": pid,
                                "profile_name": pname,
                                "ok": False,
                                "error": _format_error(exc),
                            }
                        )
                return results

            return _json_text(await _call_tool("batch_health_check", None, _run_batch))

        @server.tool()
        async def request_human_takeover(
            profile_id: str,
            reason: str = "遇到验证码或二次验证，需要人工接管处理",
        ) -> str:
            """遇到验证码/2FA 等人工操作场景时通知桌面端用户接管窗口。"""
            client_ctx = _CURRENT_CLIENT.get() or {}

            def _trigger() -> dict[str, Any]:
                pname = self._resolve_profile_name(profile_id)
                if not pname:
                    raise ValueError(f"档案不存在: {profile_id}")
                entry = self._add_takeover(
                    profile_id=profile_id,
                    profile_name=pname,
                    client_name=client_ctx.get("client_name"),
                    reason=reason,
                )
                located = False
                locate_fn = self._handlers.get("locate_session")
                if locate_fn is not None:
                    try:
                        locate_fn(profile_id)
                        located = True
                    except Exception:  # noqa: BLE001 - headless or stopped
                        located = False
                return {
                    "ok": True,
                    "takeover_id": entry["id"],
                    "located": located,
                    "message": "已在 ZenCloak 桌面端弹出人工接管提示，请等待用户处理完成后继续。",
                }

            return _json_text(
                await _call_tool("request_human_takeover", profile_id, _trigger)
            )

        @server.tool()
        async def get_network_responses(
            profile_id: str,
            url_filter: str = "",
            limit: int = 20,
        ) -> str:
            """读取指定运行中档案最近捕获的 XHR/Fetch/JSON 接口响应（避免反复抓取整页 DOM）。"""
            net_fn = self._handlers.get("get_network_responses")
            if net_fn is None:
                raise RuntimeError("当前版本未启用网络响应捕获")
            return _json_text(
                await _call_tool(
                    "get_network_responses",
                    profile_id,
                    net_fn,
                    profile_id,
                    url_filter,
                    limit,
                )
            )

        @server.tool()
        async def get_totp_code(profile_id: str) -> str:
            """获取指定档案配置的 6 位 TOTP 2FA 动态验证码（需在设置页为该 AI 令牌单独开启权限）。"""
            totp_fn = self._handlers.get("get_totp_code")
            if totp_fn is None:
                raise RuntimeError("未启用 2FA 验证码服务")
            return _json_text(
                await _call_tool("get_totp_code", profile_id, totp_fn, profile_id)
            )

        return server

    @asynccontextmanager
    async def lifespan(self):
        async with self._mcp.session_manager.run():
            yield

    def create_gated_asgi(self) -> ASGIApp:
        """Wrap the Streamable HTTP ASGI app with enable/Host/Bearer/rate-limit checks."""
        return _GatedRemoteMcpASGI(self, self._mcp_asgi)

    def _build_standalone_app(self) -> FastAPI:
        """Create a minimal FastAPI app exposing ONLY ``/mcp`` (no ``/api/*``, no UI)."""
        # Build a dedicated FastMCP instance for the standalone listener's own
        # event loop / session_manager so its lifespan runs independently.
        standalone_mcp = self._build_mcp_server()
        standalone_inner = standalone_mcp.streamable_http_app()

        @asynccontextmanager
        async def _lifespan(_app: FastAPI):
            async with standalone_mcp.session_manager.run():
                yield

        app = FastAPI(
            title="ZenCloak Remote MCP",
            lifespan=_lifespan,
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
        )
        app.add_route(
            "/mcp",
            _GatedRemoteMcpASGI(self, standalone_inner),
            methods=["GET", "POST", "DELETE", "OPTIONS"],
        )
        return app

    def listener_status(self) -> dict[str, Any]:
        with self._listener_lock:
            alive = bool(self._thread and self._thread.is_alive() and self._server)
            listening = bool(alive and getattr(self._server, "started", False))
            return {
                "listening": listening,
                "bound_host": self._bound_host if listening else None,
                "bound_port": self._bound_port if listening else None,
                "error": self._last_error,
            }

    @staticmethod
    def _default_probe_tunnel_host(host: str, timeout: float = 8.0) -> dict[str, Any]:
        """Probe ``https://<host>/mcp`` without a token; HTTP 401 proves end-to-end reachability."""
        import urllib.error
        import urllib.request

        url = f"https://{host}/mcp"
        started = time.monotonic()
        proxies: list[str | None] = [None]
        env_proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
        proxies.append(env_proxy or "http://127.0.0.1:7890")
        last_err = ""
        for proxy in proxies:
            try:
                handlers = (
                    [urllib.request.ProxyHandler({"http": proxy, "https": proxy})]
                    if proxy
                    else []
                )
                opener = urllib.request.build_opener(*handlers)
                req = urllib.request.Request(
                    url,
                    data=b"{}",
                    method="POST",
                    headers={
                        "Content-Type": "application/json",
                        "User-Agent": "ZenCloak-TunnelCheck/1.0",
                    },
                )
                with opener.open(req, timeout=timeout) as resp:
                    code = int(getattr(resp, "status", 200))
                    ms = int((time.monotonic() - started) * 1000)
                    return {
                        "host": host,
                        "ok": True,
                        "status_code": code,
                        "latency_ms": ms,
                        "error": None,
                        "checked_at": _utc_now(),
                    }
            except urllib.error.HTTPError as exc:
                code = int(exc.code)
                ms = int((time.monotonic() - started) * 1000)
                if code in {200, 400, 401, 405, 429}:
                    return {
                        "host": host,
                        "ok": True,
                        "status_code": code,
                        "latency_ms": ms,
                        "error": None,
                        "checked_at": _utc_now(),
                    }
                hint = "Cloudflare 隧道已离线 (HTTP 530)" if code == 530 else f"公网返回异常 HTTP {code}"
                return {
                    "host": host,
                    "ok": False,
                    "status_code": code,
                    "latency_ms": ms,
                    "error": hint,
                    "checked_at": _utc_now(),
                }
            except Exception as exc:  # noqa: BLE001
                last_err = str(exc)[:140]
        ms = int((time.monotonic() - started) * 1000)
        return {
            "host": host,
            "ok": False,
            "status_code": None,
            "latency_ms": ms,
            "error": f"隧道无法连接: {last_err or '超时'}",
            "checked_at": _utc_now(),
        }

    def check_tunnel_health(self, *, force: bool = False) -> dict[str, Any]:
        """Check public tunnel reachability for configured ``allowed_hosts``."""
        cfg = self.store.get_settings()
        if not cfg.get("enabled"):
            return {"enabled": False, "hosts": [], "all_ok": True, "checked_at": _utc_now()}
        targets = [
            h for h in (cfg.get("allowed_hosts") or [])
            if h and h.split(":", 1)[0].lower() not in LOCAL_ALLOWED_HOSTS
        ]
        if not targets:
            return {"enabled": True, "hosts": [], "all_ok": True, "checked_at": _utc_now()}

        with self._tunnel_lock:
            if (
                not force
                and self._tunnel_cache is not None
                and (time.monotonic() - self._tunnel_checked_mono) < 30.0
            ):
                return dict(self._tunnel_cache)

        results: list[dict[str, Any]] = []
        for host in targets[:5]:
            res = self._tunnel_prober(host)
            results.append(res)
            with self._tunnel_lock:
                prev = self._tunnel_prev_ok.get(host)
                cur = bool(res.get("ok"))
                self._tunnel_prev_ok[host] = cur
            # Write audit log on disconnect (first failure or True -> False) and on recovery (False -> True)
            if (not cur and prev is not False) or (cur and prev is False):
                self.audit.record(
                    tool="tunnel_health",
                    profile_id=None,
                    profile_name=host,
                    ok=cur,
                    duration_ms=int(res.get("latency_ms") or 0),
                    error=None if cur else (res.get("error") or "隧道离线"),
                    client_name="系统巡检",
                )

        summary = {
            "enabled": True,
            "hosts": results,
            "all_ok": all(bool(r.get("ok")) for r in results),
            "checked_at": _utc_now(),
        }
        with self._tunnel_lock:
            self._tunnel_cache = dict(summary)
            self._tunnel_checked_mono = time.monotonic()
        return summary

    def start_tunnel_monitor(self, interval_seconds: float = 60.0) -> None:
        with self._tunnel_lock:
            if self._tunnel_thread is not None and self._tunnel_thread.is_alive():
                return
            self._tunnel_stop_event.clear()

            def _loop() -> None:
                # Short initial delay so listener & network settle first
                if self._tunnel_stop_event.wait(5.0):
                    return
                while not self._tunnel_stop_event.is_set():
                    try:
                        if self.store.get_settings().get("enabled"):
                            self.check_tunnel_health(force=True)
                    except Exception:  # noqa: BLE001
                        pass
                    if self._tunnel_stop_event.wait(max(15.0, float(interval_seconds))):
                        return

            self._tunnel_thread = threading.Thread(
                target=_loop, name="zencloak-tunnel-watchdog", daemon=True
            )
            self._tunnel_thread.start()

    def stop_tunnel_monitor(self) -> None:
        self._tunnel_stop_event.set()
        with self._tunnel_lock:
            t = self._tunnel_thread
            self._tunnel_thread = None
        if t is not None and t.is_alive():
            t.join(timeout=3.0)

    def stop_listener(self) -> None:
        self.stop_tunnel_monitor()
        with self._listener_lock:
            server = self._server
            thread = self._thread
            self._server = None
            self._thread = None
            self._bound_host = None
            self._bound_port = None
        if server is not None:
            server.should_exit = True
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)

    def reconcile_listener(self) -> dict[str, Any]:
        """Start, stop, or restart the dedicated ``/mcp`` listener to match settings."""
        cfg = self.store.get_settings()
        if not cfg["enabled"]:
            self.stop_listener()
            with self._listener_lock:
                self._last_error = None
            return self.listener_status()

        target_host = cfg["host"]
        target_port = cfg["port"]

        with self._listener_lock:
            already_ok = (
                self._thread is not None
                and self._thread.is_alive()
                and self._server is not None
                and getattr(self._server, "started", False)
                and self._bound_host == target_host
                and self._bound_port == target_port
            )
        if already_ok:
            return self.listener_status()

        # Stop previous listener before binding a new host/port.
        self.stop_listener()

        standalone_app = self._build_standalone_app()
        uv_config = uvicorn.Config(
            standalone_app,
            host=target_host,
            port=target_port,
            log_level="warning",
        )
        server = uvicorn.Server(uv_config)
        err_holder: list[str] = []

        def _serve() -> None:
            try:
                server.run()
            except BaseException as exc:  # noqa: BLE001 - capture bind errors cleanly
                err_holder.append(f"{type(exc).__name__}: {exc}")

        thread = threading.Thread(
            target=_serve,
            name="zencloak-remote-mcp",
            daemon=True,
        )
        thread.start()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if getattr(server, "started", False):
                break
            if not thread.is_alive():
                break
            time.sleep(0.05)

        with self._listener_lock:
            if getattr(server, "started", False) and thread.is_alive():
                self._server = server
                self._thread = thread
                self._bound_host = target_host
                self._bound_port = target_port
                self._last_error = None
            else:
                server.should_exit = True
                self._server = None
                self._thread = None
                self._bound_host = None
                self._bound_port = None
                self._last_error = (
                    err_holder[0]
                    if err_holder
                    else f"无法在 {target_host}:{target_port} 启动远程 MCP 监听（端口可能已被占用）"
                )
        return self.listener_status()
