import base64
import json
import socket
import time
from pathlib import Path

import httpx
import pytest
import pyzipper
from fastapi.testclient import TestClient

from zencloak.api import create_app
from zencloak.core.backup import create_backup
from zencloak.core.fingerprint import default_profile_draft
from zencloak.core.profiles import ProfileStore
from zencloak.core.remote_mcp import (
    DualRateLimiter,
    RemoteMcpRuntime,
    is_host_allowed,
    normalize_allowed_hosts,
)

# Minimal valid 1x1 PNG bytes for screenshot testing.
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
)

_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": "127.0.0.1",
}


class FakeSessions:
    def __init__(self, data_root: Path):
        self.data_root = data_root
        self.act_calls = 0
        self.launch_calls: list[dict] = []

    def status(self, profile_id=None):
        if profile_id:
            return {"profile_id": profile_id, "status": "running"}
        return []

    def launch(self, profile, headless: bool = False):
        self.launch_calls.append({"profile_id": profile["id"], "headless": headless})
        return {"profile_id": profile["id"], "status": "running", "headless": headless}

    def stop(self, profile_id, clear_cache=False):
        return {"profile_id": profile_id, "status": "stopped"}

    def open_url(self, profile_id, url, background=False):
        return {"ok": True, "url": url, "page_index": 0, "background": background}

    def run_probe(self, profile_id):
        return {"webdriver": False}

    def run_page_op(self, profile_id, **kwargs):
        op = kwargs.get("op")
        if op == "list":
            return [{"index": 0, "url": "https://example.com", "title": "Example"}]
        if op == "read":
            return {
                "index": 0,
                "url": "https://example.com",
                "title": "Example",
                "text": "SUPER_SECRET_PAGE_BODY_CONTENT_12345",
            }
        if op == "snapshot":
            return {"index": 0, "snapshot": "button 'Sign In'"}
        if op == "screenshot":
            shot = Path(kwargs["path"])
            shot.parent.mkdir(parents=True, exist_ok=True)
            shot.write_bytes(_TINY_PNG)
            return {"index": 0, "path": str(shot)}
        if op == "act":
            self.act_calls += 1
            return {"ok": True, "steps_run": len(kwargs.get("steps") or [])}
        raise AssertionError(f"Unexpected op: {op}")


def _rpc_call_tool(name: str, arguments: dict | None = None, req_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _make_app(tmp_path: Path, *, manage_listener: bool = False):
    store = ProfileStore(tmp_path, auto_init=True)
    profile = store.create_profile({**default_profile_draft(), "name": "测试档案Alpha"})
    sessions = FakeSessions(store.data_dir)
    local_token = "local-api-token-for-desktop"
    app = create_app(
        store,
        sessions,
        api_token=local_token,
        manage_remote_listener=manage_listener,
    )
    return app, store, sessions, profile, local_token


def test_remote_mcp_disabled_by_default_returns_404(tmp_path):
    app, _, _, _, local_token = _make_app(tmp_path)
    with TestClient(app) as client:
        settings = client.get(
            "/api/remote-mcp/settings",
            headers={"Authorization": f"Bearer {local_token}"},
        ).json()
        assert settings["enabled"] is False
        assert settings["host"] == "127.0.0.1"
        assert settings["port"] == 18923
        assert settings["allow_actions"] is False
        assert settings["listener"]["listening"] is False

        resp = client.post(
            "/mcp",
            headers=_MCP_HEADERS,
            json=_rpc_call_tool("list_profiles"),
        )
        assert resp.status_code == 404


def test_remote_mcp_auth_host_allowlist_and_list_profiles(tmp_path):
    app, _, _, profile, local_token = _make_app(tmp_path)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        # Generate remote token (>= 32 bytes entropy -> >= 43 chars urlsafe)
        gen = client.post("/api/remote-mcp/token/generate", headers=local_auth)
        assert gen.status_code == 200
        remote_token = gen.json()["token"]
        assert len(remote_token) >= 43
        assert remote_token != local_token

        # Enable remote MCP + allow a custom tunnel domain
        upd = client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"enabled": True, "allowed_hosts": ["https://mcp.example.com/mcp"]},
        )
        assert upd.status_code == 200
        assert upd.json()["allowed_hosts"] == ["mcp.example.com"]

        # 1) Missing token -> 401
        r_no_auth = client.post(
            "/mcp",
            headers=_MCP_HEADERS,
            json=_rpc_call_tool("list_profiles"),
        )
        assert r_no_auth.status_code == 401

        # 2) Wrong token (including local api token!) -> 401
        r_wrong = client.post(
            "/mcp",
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {local_token}"},
            json=_rpc_call_tool("list_profiles"),
        )
        assert r_wrong.status_code == 401

        # 3) Disallowed Host header -> 421
        r_bad_host = client.post(
            "/mcp",
            headers={
                **_MCP_HEADERS,
                "Host": "evil.attacker.com",
                "Authorization": f"Bearer {remote_token}",
            },
            json=_rpc_call_tool("list_profiles"),
        )
        assert r_bad_host.status_code == 421

        # 4) Allowed tunnel Host + valid Bearer token -> 200 list_profiles
        r_ok = client.post(
            "/mcp",
            headers={
                **_MCP_HEADERS,
                "Host": "mcp.example.com",
                "Authorization": f"Bearer {remote_token}",
            },
            json=_rpc_call_tool("list_profiles"),
        )
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert "result" in body
        assert body["result"]["isError"] is False
        text = body["result"]["content"][0]["text"]
        profiles = json.loads(text)
        assert any(p["id"] == profile["id"] for p in profiles)

        # 5) Revoke token -> subsequent calls immediately 401
        rev = client.post("/api/remote-mcp/token/revoke", headers=local_auth)
        assert rev.status_code == 200
        assert rev.json()["has_token"] is False

        r_after_revoke = client.post(
            "/mcp",
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {remote_token}"},
            json=_rpc_call_tool("list_profiles"),
        )
        assert r_after_revoke.status_code == 401


def test_remote_mcp_permissions_screenshot_base64_and_audit_log_redaction(tmp_path):
    app, store, sessions, profile, local_token = _make_app(tmp_path)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        remote_token = client.post(
            "/api/remote-mcp/token/generate", headers=local_auth
        ).json()["token"]
        client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"enabled": True},
        )
        remote_headers = {**_MCP_HEADERS, "Authorization": f"Bearer {remote_token}"}

        # snapshot_page is allowed by default (read-only)
        r_snap = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool(
                "snapshot_page", {"profile_id": profile["id"], "index": 0}
            ),
        )
        assert r_snap.status_code == 200
        assert r_snap.json()["result"]["isError"] is False

        # read_page succeeds, and its secret body must NOT appear in audit logs
        r_read = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool(
                "read_page", {"profile_id": profile["id"], "index": 0}
            ),
        )
        assert r_read.status_code == 200
        assert "SUPER_SECRET_PAGE_BODY_CONTENT_12345" in r_read.text

        # screenshot_page returns base64 PNG image content directly
        r_shot = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool(
                "screenshot_page", {"profile_id": profile["id"], "index": 0}
            ),
        )
        assert r_shot.status_code == 200
        content_blocks = r_shot.json()["result"]["content"]
        img_block = next(b for b in content_blocks if b.get("type") == "image")
        assert img_block["mimeType"] == "image/png"
        assert base64.b64decode(img_block["data"]) == _TINY_PNG

        # act_page is blocked by default
        r_act_blocked = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool(
                "act_page",
                {
                    "profile_id": profile["id"],
                    "index": 0,
                    "steps": [{"action": "click", "selector": "#ok"}],
                },
            ),
        )
        assert r_act_blocked.status_code == 200
        assert r_act_blocked.json()["result"]["isError"] is True
        assert sessions.act_calls == 0

        # Enabling allow_actions allows act_page
        client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"allow_actions": True},
        )
        r_act_ok = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool(
                "act_page",
                {
                    "profile_id": profile["id"],
                    "index": 0,
                    "steps": [{"action": "click", "selector": "#ok"}],
                },
            ),
        )
        assert r_act_ok.status_code == 200
        assert r_act_ok.json()["result"]["isError"] is False
        assert sessions.act_calls == 1

        # Verify audit log: contains tool + profile_name + ok, NO token, NO page body
        log_path = store.data_dir / "logs" / "remote_mcp_audit.jsonl"
        assert log_path.exists()
        raw_log = log_path.read_text(encoding="utf-8")
        assert remote_token not in raw_log
        assert local_token not in raw_log
        assert "SUPER_SECRET_PAGE_BODY_CONTENT_12345" not in raw_log
        entries = [json.loads(line) for line in raw_log.splitlines() if line.strip()]
        tools_logged = [e["tool"] for e in entries]
        assert "snapshot_page" in tools_logged
        assert "screenshot_page" in tools_logged
        assert "act_page" in tools_logged
        assert any(e["profile_name"] == "测试档案Alpha" for e in entries)

        # Verify backup archive never includes remote_mcp.json or logs/
        backup = create_backup(store.root, "strongpass123", include_data=True)
        with pyzipper.AESZipFile(backup["path"], "r") as zf:
            zf.setpassword(b"strongpass123")
            names = zf.namelist()
        assert not any("remote_mcp" in n for n in names)
        assert not any("logs/" in n for n in names)


def test_dual_rate_limiter_enforces_token_and_ip_dimensions():
    now = [1000.0]
    limiter = DualRateLimiter(max_requests=2, window_seconds=60.0, clock=lambda: now[0])

    assert limiter.allow("tok-a", "1.1.1.1")[0] is True
    assert limiter.allow("tok-a", "1.1.1.1")[0] is True
    # 3rd request from same token+IP -> blocked
    allowed, retry = limiter.allow("tok-a", "1.1.1.1")
    assert allowed is False
    assert retry >= 1
    # Different IP with same token -> still blocked by token-level cap
    assert limiter.allow("tok-a", "2.2.2.2")[0] is False
    # Different token -> allowed
    assert limiter.allow("tok-b", "2.2.2.2")[0] is True
    # After window passes -> allowed again
    now[0] += 61.0
    assert limiter.allow("tok-a", "1.1.1.1")[0] is True


def test_remote_mcp_timeout_returns_explicit_error(tmp_path):
    def slow_profiles():
        time.sleep(0.5)
        return []

    runtime = RemoteMcpRuntime(
        data_dir=tmp_path,
        handlers={
            "list_profiles": slow_profiles,
            "list_sessions": lambda: [],
            "launch_session": lambda pid: {},
            "stop_session": lambda pid: {},
            "open_url": lambda pid, payload: {},
            "list_pages": lambda pid: [],
            "read_page": lambda pid, idx, max_chars=12000: {},
            "screenshot_page": lambda pid, idx: {},
            "snapshot_page": lambda pid, idx, max_chars=12000: {},
            "act_page": lambda pid, idx, payload: {},
            "fingerprint_health_check": lambda pid: {},
            "check_consistency": lambda pid: {},
        },
        resolve_profile_name=lambda _pid: None,
        tool_timeout_seconds=0.1,
    )
    token, _ = runtime.store.generate_token()
    runtime.store.update_settings(enabled=True)

    from fastapi import FastAPI

    app = FastAPI(lifespan=lambda _a: runtime.lifespan())
    app.add_route("/mcp", runtime.create_gated_asgi(), methods=["POST"])

    with TestClient(app) as client:
        resp = client.post(
            "/mcp",
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {token}"},
            json=_rpc_call_tool("list_profiles"),
        )
        assert resp.status_code == 200
        result = resp.json()["result"]
        assert result["isError"] is True
        assert "超时" in result["content"][0]["text"]


def test_standalone_listener_exposes_only_mcp_and_stops_cleanly(tmp_path):
    app, _, _, profile, local_token = _make_app(tmp_path, manage_listener=True)
    local_auth = {"Authorization": f"Bearer {local_token}"}
    port = _free_port()

    with TestClient(app) as client:
        remote_token = client.post(
            "/api/remote-mcp/token/generate", headers=local_auth
        ).json()["token"]
        upd = client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"enabled": True, "host": "127.0.0.1", "port": port},
        )
        assert upd.status_code == 200
        assert upd.json()["listener"]["listening"] is True
        assert upd.json()["listener"]["bound_port"] == port

        # Saving settings a second time on the same host/port must not deadlock
        upd2 = client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={
                "enabled": True,
                "host": "127.0.0.1",
                "port": port,
                "allowed_hosts": ["mcp.example.com"],
            },
        )
        assert upd2.status_code == 200
        assert upd2.json()["listener"]["listening"] is True
        assert upd2.json()["allowed_hosts"] == ["mcp.example.com"]
        assert (
            client.post("/api/remote-mcp/token/generate", headers=local_auth).status_code
            == 200
        )
        remote_token = client.post(
            "/api/remote-mcp/token/copy", headers=local_auth
        ).json()["token"]

        base = f"http://127.0.0.1:{port}"
        with httpx.Client(trust_env=False, timeout=5.0) as direct:
            # Standalone port MUST NOT expose /api/* or /
            assert direct.get(f"{base}/api/profiles").status_code == 404
            assert direct.post(f"{base}/api/shutdown").status_code == 404
            assert direct.get(f"{base}/").status_code == 404

            # /mcp works with valid Bearer token
            r = direct.post(
                f"{base}/mcp",
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {remote_token}",
                },
                json=_rpc_call_tool("list_profiles"),
            )
            assert r.status_code == 200
            data = json.loads(r.json()["result"]["content"][0]["text"])
            assert any(p["id"] == profile["id"] for p in data)

            # Turn off -> listener stops
            off = client.put(
                "/api/remote-mcp/settings",
                headers=local_auth,
                json={"enabled": False},
            )
            assert off.status_code == 200
            assert off.json()["listener"]["listening"] is False

            # Port is fully closed and immediately re-bindable
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                probe.bind(("127.0.0.1", port))


def test_host_allowlist_helpers():
    hosts = normalize_allowed_hosts(
        "https://ZC.190003.xyz/mcp\nmcp.example.com:8443, invalid host"
    )
    assert hosts == ["zc.190003.xyz", "mcp.example.com:8443"]
    assert is_host_allowed("127.0.0.1:18923", []) is True
    assert is_host_allowed("localhost", []) is True
    assert is_host_allowed("[::1]:18923", []) is True
    assert is_host_allowed("zc.190003.xyz", hosts) is True
    assert is_host_allowed("mcp.example.com:8443", hosts) is True
    assert is_host_allowed("evil.com", hosts) is False


def test_remote_mcp_headless_launch_toggle(tmp_path):
    from zencloak.core.sessions import SessionManager

    app, store, sessions, profile, local_token = _make_app(tmp_path)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        remote_token = client.post(
            "/api/remote-mcp/token/generate", headers=local_auth
        ).json()["token"]
        client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"enabled": True},
        )
        remote_headers = {**_MCP_HEADERS, "Authorization": f"Bearer {remote_token}"}

        # Default: headless_launch is False
        r1 = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool("launch_session", {"profile_id": profile["id"]}),
        )
        assert r1.status_code == 200
        assert sessions.launch_calls[-1]["headless"] is False

        # Enable headless_launch -> remote launch_session passes headless=True
        upd = client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"headless_launch": True},
        )
        assert upd.status_code == 200
        assert upd.json()["headless_launch"] is True

        r2 = client.post(
            "/mcp",
            headers=remote_headers,
            json=_rpc_call_tool("launch_session", {"profile_id": profile["id"]}),
        )
        assert r2.status_code == 200
        assert sessions.launch_calls[-1]["headless"] is True

    # Verify SessionManager._build_launch_kwargs respects headless=True
    mgr = SessionManager(data_root=store.data_dir)
    kwargs = mgr._build_launch_kwargs(profile, headless=True)
    assert kwargs["headless"] is True
    assert "--start-maximized" not in kwargs["args"]
    assert kwargs["viewport"] == {
        "width": int(profile["screen_width"]),
        "height": int(profile["screen_height"]),
    }


def test_headless_fingerprint_health_check_suppresses_new_tab_redirect_and_retries(
    tmp_path, monkeypatch
):
    """Regression: headless fingerprint_health_check must succeed 3 times in a row.

    Simulates Playwright's ``context.on("page", ...)`` hook (which would
    otherwise redirect the probe's blank page to ``start_url``) and a
    transient ``Execution context was destroyed`` error on evaluate.
    """
    from zencloak.core import sessions as sessions_mod
    from zencloak.core.sessions import SessionManager

    monkeypatch.setattr(sessions_mod.time, "sleep", lambda _s: None)

    probe_signals = {
        "webdriver": False,
        "userAgent": "Mozilla/5.0",
        "language": "en-US",
        "languages": ["en-US"],
        "timezone": "America/New_York",
        "screenWidth": 1920,
        "screenHeight": 1080,
        "deviceMemory": 8,
        "hardwareConcurrency": 8,
        "maxTouchPoints": 0,
        "pluginsCount": 5,
        "webrtcIps": [],
        "webgl": {"vendor": "Google Inc.", "renderer": "ANGLE"},
        "canvas": {"first": 12345, "second": 12345},
    }

    class FakeBrowser:
        def is_connected(self):
            return True

    class FakePage:
        def __init__(self, fail_once: bool = False):
            self.url = "about:blank"
            self.goto_calls: list[str] = []
            self.closed = False
            self._fail_once = fail_once
            self._eval_calls = 0

        def goto(self, url, **kwargs):
            self.goto_calls.append(url)
            self.url = url

        def evaluate(self, _script):
            self._eval_calls += 1
            if self.url != "about:blank":
                raise RuntimeError(
                    "Page.evaluate: Execution context was destroyed, "
                    "most likely because of a navigation"
                )
            if self._fail_once and self._eval_calls == 1:
                raise RuntimeError(
                    "Page.evaluate: Execution context was destroyed, "
                    "most likely because of a navigation"
                )
            return probe_signals

        def close(self):
            self.closed = True

    class FakeContext:
        def __init__(self):
            self.browser = FakeBrowser()
            self.pages = [FakePage()]
            self._page_listeners = []
            self.created_probe_pages: list[FakePage] = []

        def on(self, event, cb):
            if event == "page":
                self._page_listeners.append(cb)

        def add_init_script(self, _script):
            pass

        def new_page(self):
            # Make the 2nd probe page hit a transient navigation error once
            p = FakePage(fail_once=(len(self.created_probe_pages) == 1))
            self.created_probe_pages.append(p)
            for cb in list(self._page_listeners):
                cb(p)
            return p

        def close(self):
            pass

    ctx = FakeContext()
    store = ProfileStore(tmp_path, auto_init=True)
    profile = store.create_profile(
        {**default_profile_draft(), "name": "无头体检档案", "start_url": "https://www.google.com"}
    )
    mgr = SessionManager(
        data_root=store.data_dir,
        launcher=lambda **_kw: ctx,
    )
    local_token = "local-token"
    app = create_app(store, mgr, api_token=local_token, manage_remote_listener=False)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    try:
        with TestClient(app) as client:
            remote_token = client.post(
                "/api/remote-mcp/token/generate", headers=local_auth
            ).json()["token"]
            client.put(
                "/api/remote-mcp/settings",
                headers=local_auth,
                json={"enabled": True, "headless_launch": True},
            )
            remote_headers = {
                **_MCP_HEADERS,
                "Authorization": f"Bearer {remote_token}",
            }

            r_launch = client.post(
                "/mcp",
                headers=remote_headers,
                json=_rpc_call_tool("launch_session", {"profile_id": profile["id"]}),
            )
            assert r_launch.status_code == 200
            assert r_launch.json()["result"]["isError"] is False

            # Wait briefly for fake session thread to enter running state
            for _ in range(50):
                if mgr.status(profile["id"]).get("status") == "running":
                    break
                time.sleep(0.01)

            # Call fingerprint_health_check 3 times consecutively: all must succeed
            for i in range(3):
                r_hc = client.post(
                    "/mcp",
                    headers=remote_headers,
                    json=_rpc_call_tool(
                        "fingerprint_health_check",
                        {"profile_id": profile["id"]},
                        req_id=10 + i,
                    ),
                )
                assert r_hc.status_code == 200
                res = r_hc.json()["result"]
                assert res["isError"] is False, res
                report = json.loads(res["content"][0]["text"])
                assert "checks" in report and len(report["checks"]) > 0

            # None of the probe pages were hijacked to google.com
            assert len(ctx.created_probe_pages) == 3
            for p in ctx.created_probe_pages:
                assert "https://www.google.com" not in p.goto_calls
                assert p.closed is True
    finally:
        mgr.stop_all()


def test_per_ai_tokens_isolation_audit_attribution_and_legacy_migration(tmp_path):
    app, store, _, profile, local_token = _make_app(tmp_path)
    local_auth = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        client.put(
            "/api/remote-mcp/settings",
            headers=local_auth,
            json={"enabled": True, "allow_actions": False},
        )

        # Create separate tokens for two AI clients
        r_muse = client.post(
            "/api/remote-mcp/tokens", headers=local_auth, json={"name": "Muse-噜噜"}
        )
        assert r_muse.status_code == 200
        muse_token = r_muse.json()["token"]
        muse_id = r_muse.json()["token_meta"]["id"]

        r_claude = client.post(
            "/api/remote-mcp/tokens", headers=local_auth, json={"name": "Claude"}
        )
        assert r_claude.status_code == 200
        claude_token = r_claude.json()["token"]
        claude_id = r_claude.json()["token_meta"]["id"]
        assert muse_token != claude_token

        # Muse calls list_profiles -> succeeds
        res_muse = client.post(
            "/mcp",
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {muse_token}"},
            json=_rpc_call_tool("list_profiles"),
        )
        assert res_muse.status_code == 200
        assert res_muse.json()["result"]["isError"] is False

        # Claude calls disabled act_page -> fails with attribution to Claude
        res_claude = client.post(
            "/mcp",
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {claude_token}"},
            json=_rpc_call_tool(
                "act_page",
                {
                    "profile_id": profile["id"],
                    "index": 0,
                    "steps": [{"action": "click", "selector": "#btn"}],
                },
            ),
        )
        assert res_claude.status_code == 200
        assert res_claude.json()["result"]["isError"] is True

        # Check audit log entries carry client_name and NO raw tokens
        logs = client.get("/api/remote-mcp/logs?limit=20", headers=local_auth).json()[
            "entries"
        ]
        raw_log = (store.data_dir / "logs" / "remote_mcp_audit.jsonl").read_text(
            encoding="utf-8"
        )
        assert muse_token not in raw_log
        assert claude_token not in raw_log

        muse_entry = next(e for e in logs if e["tool"] == "list_profiles")
        claude_entry = next(e for e in logs if e["tool"] == "act_page")
        assert muse_entry["client_name"] == "Muse-噜噜"
        assert muse_entry["ok"] is True
        assert claude_entry["client_name"] == "Claude"
        assert claude_entry["ok"] is False

        # Revoking Claude only blocks Claude; Muse keeps working
        del_resp = client.delete(
            f"/api/remote-mcp/tokens/{claude_id}", headers=local_auth
        )
        assert del_resp.status_code == 200
        assert (
            client.post(
                "/mcp",
                headers={**_MCP_HEADERS, "Authorization": f"Bearer {claude_token}"},
                json=_rpc_call_tool("list_profiles"),
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/mcp",
                headers={**_MCP_HEADERS, "Authorization": f"Bearer {muse_token}"},
                json=_rpc_call_tool("list_profiles"),
            ).status_code
            == 200
        )

        # Rename Muse token and verify new name appears in subsequent audit log
        ren = client.patch(
            f"/api/remote-mcp/tokens/{muse_id}",
            headers=local_auth,
            json={"name": "Muse-主力"},
        )
        assert ren.status_code == 200
        assert ren.json()["tokens"][0]["name"] == "Muse-主力"

        client.post(
            "/mcp",
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {muse_token}"},
            json=_rpc_call_tool("list_sessions"),
        )
        logs2 = client.get("/api/remote-mcp/logs?limit=5", headers=local_auth).json()[
            "entries"
        ]
        assert logs2[0]["tool"] == "list_sessions"
        assert logs2[0]["client_name"] == "Muse-主力"

    # Legacy single-token config file must seamlessly migrate without breaking auth
    from zencloak.core.remote_mcp import RemoteMcpStore, _encrypt_token

    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    kind, enc = _encrypt_token("legacy-super-secret-token-value-123456")
    (legacy_dir / "remote_mcp.json").write_text(
        json.dumps(
            {
                "enabled": True,
                "token_storage": kind,
                "token_value": enc,
                "token_updated_at": "2026-12-26T06:33:23+00:00",
            }
        ),
        encoding="utf-8",
    )
    migrated = RemoteMcpStore(legacy_dir)
    info = migrated.verify_bearer("Bearer legacy-super-secret-token-value-123456")
    assert info is not None
    assert info["client_name"] == "默认令牌"
    assert len(migrated.get_settings()["tokens"]) == 1
