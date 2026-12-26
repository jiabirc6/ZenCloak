import io
import json
import socket
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zencloak.api import create_app
from zencloak.core.backup import _plan_restore, _safe_member
from zencloak.core.extensions import import_user_extension
from zencloak.core.fingerprint import default_profile_draft
from zencloak.core.profiles import ProfileStore
from zencloak.core.proxy_uri import validate_public_http_url
from zencloak.core.sessions import SessionError, SessionManager


def test_remote_mcp_and_export_redact_proxy_password(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    profile = store.create_profile(
        {
            **default_profile_draft(),
            "name": "带密档案",
            "proxy_enabled": True,
            "proxy_mode": "manual",
            "proxy": {
                "type": "http",
                "host": "proxy.example.com",
                "port": 8080,
                "username": "u1",
                "password": "SUPER_SECRET_PROXY_PASSWORD",
            },
            "proxy_rotation_url": "https://api.example.com/rotate?key=SECRET_KEY",
        }
    )

    class _DummySessions:
        data_root = store.data_dir

        def status(self, profile_id=None):
            return {"profile_id": profile_id, "status": "stopped"} if profile_id else []

    local_token = "local-tok"
    app = create_app(store, _DummySessions(), api_token=local_token)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        # Export API must not leak plaintext proxy password
        exp = client.get(f"/api/profiles/{profile['id']}/export", headers=local_auth)
        assert exp.status_code == 200
        assert "SUPER_SECRET_PROXY_PASSWORD" not in exp.text
        assert exp.json()["proxy"]["password"] == ""

        # Remote MCP list_profiles must redact proxy password & rotation URL
        tok = client.post(
            "/api/remote-mcp/tokens", headers=local_auth, json={"name": "TestAI"}
        ).json()["token"]
        client.put(
            "/api/remote-mcp/settings", headers=local_auth, json={"enabled": True}
        )
        r = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                "Host": "127.0.0.1",
                "Authorization": f"Bearer {tok}",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_profiles", "arguments": {}},
            },
        )
        assert r.status_code == 200
        assert "SUPER_SECRET_PROXY_PASSWORD" not in r.text
        assert "SECRET_KEY" not in r.text
        items = json.loads(r.json()["result"]["content"][0]["text"])
        p0 = next(x for x in items if x["id"] == profile["id"])
        assert "password" not in p0["proxy"]
        assert p0["proxy"]["has_password"] is True
        assert p0["proxy_rotation_url"] is None


def test_remote_mcp_blocks_private_ip_urls(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    profile = store.create_profile({**default_profile_draft(), "name": "P"})

    class _DummySessions:
        data_root = store.data_dir

        def status(self, profile_id=None):
            return {"profile_id": profile_id, "status": "running"} if profile_id else []

        def open_url(self, profile_id, url, background=False):
            return {"ok": True}

    local_token = "local-tok"
    app = create_app(store, _DummySessions(), api_token=local_token)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        tok = client.post(
            "/api/remote-mcp/tokens", headers=local_auth, json={"name": "TestAI"}
        ).json()["token"]
        client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"enabled": True, "allow_actions": True},
        )
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Host": "127.0.0.1",
            "Authorization": f"Bearer {tok}",
        }
        r = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "open_url",
                    "arguments": {
                        "profile_id": profile["id"],
                        "url": "http://127.0.0.1:8080/admin",
                    },
                },
            },
        )
        assert r.status_code == 200
        assert r.json()["result"]["isError"] is True


def test_crx_import_blocks_zip_slip(tmp_path):
    crx = tmp_path / "evil.crx"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", '{"manifest_version": 3, "name": "x", "version": "1"}')
        zf.writestr("../escaped.txt", "pwned")
    crx.write_bytes(b"Cr24\x03\x00\x00\x00\x00\x00\x00\x00" + buf.getvalue())

    with pytest.raises(ValueError, match="越界路径|非法路径"):
        import_user_extension(tmp_path, "0123456789ab", crx)
    assert not (tmp_path / "0123456789ab" / "extensions" / "escaped.txt").exists()


def test_backup_blocks_windows_backslash_zip_slip_and_orphan_data():
    assert _safe_member("data/0123456789ab/..\\..\\evil.txt") is None
    assert _safe_member("data/0123456789ab/C:/evil.txt") is None

    # Orphan data without matching profile write must be dropped
    profile_writes, data_writes, restored, _, _ = _plan_restore(
        ["data/0123456789ab/Cookies"],
        existing_ids={"0123456789ab"},
        running=set(),
        overwrite=False,
    )
    assert profile_writes == []
    assert data_writes == []
    assert restored == []


def test_validate_public_http_url_blocks_file_and_dns_ssrf(monkeypatch):
    with pytest.raises(ValueError, match="http"):
        validate_public_http_url("file:///C:/Windows/win.ini")

    with pytest.raises(ValueError, match="内网|本机"):
        validate_public_http_url("http://[::ffff:100.64.0.1]/test")

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))],
    )
    with pytest.raises(ValueError, match="内网|本机"):
        validate_public_http_url("https://rebind.example.com/sub", resolve_dns=True)


def test_session_drain_wakes_waiters_immediately_on_launch_error(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    profile = store.create_profile({**default_profile_draft(), "name": "FailLaunch"})

    def failing_launcher(**_kw):
        raise RuntimeError("boom")

    mgr = SessionManager(data_root=store.data_dir, launcher=failing_launcher)
    mgr.launch(profile)
    # Wait for error state; queued probe should fail fast, not wait 30s
    with pytest.raises(SessionError):
        mgr.run_probe(profile["id"], timeout=5.0)


def test_main_api_host_rebinding_protection_security_headers_and_clone_local(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)

    class _DummySessions:
        data_root = store.data_dir

        def status(self, profile_id=None):
            return {"profile_id": profile_id, "status": "stopped"} if profile_id else []

    local_token = "local-tok"
    app = create_app(store, _DummySessions(), api_token=local_token)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        # Disallowed Host on /api/* -> 421 DNS rebinding protection
        bad = client.get(
            "/api/profiles",
            headers={**local_auth, "Host": "evil.attacker.com"},
        )
        assert bad.status_code == 421

        # Security headers present on valid response
        ok = client.get("/api/health")
        assert ok.status_code == 200
        assert ok.headers.get("x-content-type-options") == "nosniff"
        assert ok.headers.get("x-frame-options") == "DENY"

        # R6 clone-local draft & create
        cloned = client.post(
            "/api/profiles/clone-local",
            headers=local_auth,
            json={"name": "本机指纹克隆", "create": True},
        )
        assert cloned.status_code == 200
        body = cloned.json()
        assert body["name"] == "本机指纹克隆"
        assert body["id"]
        assert body["hardware_concurrency"] in {2, 4, 8, 12, 16}
        assert body["device_memory"] in {4, 8, 16, 32}
