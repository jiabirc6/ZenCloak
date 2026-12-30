import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from zencloak.api import create_app
from zencloak.core.fingerprint import default_profile_draft
from zencloak.core.global_library import GlobalLibraryStore
from zencloak.core.mihomo import MihomoError, ProxyHandle, ProxyManager
from zencloak.core.profiles import ProfileStore
from zencloak.core.totp import generate_totp, normalize_totp_secret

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


class V12FakeSessions:
    def __init__(self, data_root: Path):
        self.data_root = data_root
        self._global_library = None
        self.running: dict[str, dict] = {}
        self.launch_calls: list[dict] = []
        self.stop_calls: list[str] = []
        self.act_calls: list[dict] = []
        self.recorded_queue: list[dict] = []
        self.network_responses: dict[str, list[dict]] = {}
        self.fail_read_once = False

    def status(self, profile_id=None):
        if profile_id:
            return self.running.get(
                profile_id, {"profile_id": profile_id, "status": "stopped"}
            )
        return list(self.running.values())

    def launch(self, profile, headless: bool = False):
        pid = profile["id"]
        self.launch_calls.append({"profile_id": pid, "headless": headless})
        info = {"profile_id": pid, "status": "running", "headless": headless}
        self.running[pid] = info
        return info

    def stop(self, profile_id, clear_cache=False):
        self.stop_calls.append(profile_id)
        self.running.pop(profile_id, None)
        return {"profile_id": profile_id, "status": "stopped"}

    def open_url(self, profile_id, url, background=False):
        return {"ok": True, "url": url, "page_index": 0, "background": background}

    def get_network_responses(self, profile_id, *, url_filter="", limit=20):
        items = list(self.network_responses.get(profile_id) or [])
        if url_filter:
            items = [i for i in items if url_filter.lower() in i["url"].lower()]
        return items[:limit]

    def run_page_op(self, profile_id, **kwargs):
        op = kwargs.get("op")
        if op == "read":
            if self.fail_read_once:
                self.fail_read_once = False
                raise RuntimeError("页面读取模拟超时")
            return {"url": "https://example.com", "title": "Ex", "text": "ok"}
        if op == "screenshot":
            shot = Path(kwargs["path"])
            shot.parent.mkdir(parents=True, exist_ok=True)
            shot.write_bytes(_TINY_PNG)
            return {"index": 0, "path": str(shot)}
        if op == "act":
            self.act_calls.append({"profile_id": profile_id, **kwargs})
            return {"ok": True, "steps_run": len(kwargs.get("steps") or [])}
        if op == "recorder_start":
            return {"ok": True, "url": "https://example.com/start"}
        if op == "recorder_poll":
            steps = list(self.recorded_queue)
            self.recorded_queue.clear()
            return {"ok": True, "steps": steps, "url": "https://example.com/start"}
        if op == "recorder_stop":
            steps = list(self.recorded_queue)
            self.recorded_queue.clear()
            return {"ok": True, "steps": steps, "url": "https://example.com/done"}
        raise AssertionError(f"Unexpected op: {op}")


def _rpc(name: str, arguments: dict | None = None) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _extract_mcp(resp) -> tuple[bool, str]:
    body = resp.json()
    res = body.get("result") or {}
    text = "\n".join(c.get("text", "") for c in (res.get("content") or []) if isinstance(c, dict))
    return bool(res.get("isError")), text


# ---------- Feature 1: Global Extensions & Bookmark Templates ----------
def test_global_extensions_and_bookmarks_sync(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    sessions = V12FakeSessions(store.data_dir)
    app = create_app(store, sessions, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    # Prepare an unpacked dummy extension
    ext_src = tmp_path / "ext_src" / "my-translator"
    ext_src.mkdir(parents=True)
    (ext_src / "manifest.json").write_text(
        json.dumps({"manifest_version": 3, "name": "Global Translator", "version": "1.2.3"}),
        encoding="utf-8",
    )

    with TestClient(app) as client:
        imp = client.post(
            "/api/global-extensions/import",
            headers=auth,
            json={"path": str(ext_src), "scope": "tags", "tags": "muse, 主力"},
        )
        assert imp.status_code == 200
        ext = imp.json()["extension"]
        assert ext["name"] == "Global Translator"
        assert ext["scope"] == "tags"
        assert ext["tags"] == ["muse", "主力"]

        lib = GlobalLibraryStore(tmp_path)
        assert len(lib.matching_extension_dirs({"tags": ["muse"]})) == 1
        assert len(lib.matching_extension_dirs({"tags": ["other"]})) == 0

        # Switch scope to all -> matches every profile
        upd = client.patch(
            f"/api/global-extensions/{ext['id']}",
            headers=auth,
            json={"scope": "all"},
        )
        assert upd.status_code == 200
        assert len(lib.matching_extension_dirs({"tags": []})) == 1

        # Global bookmarks
        bm = client.put(
            "/api/global-bookmarks",
            headers=auth,
            json={
                "bookmarks": [
                    {"title": "Muse", "url": "https://muse.ai/"},
                    {"title": "BrowserScan", "url": "https://browserscan.net/"},
                ]
            },
        )
        assert bm.status_code == 200
        assert len(bm.json()["bookmarks"]) == 2

        prof_dir = tmp_path / "data" / "p_test"
        added1 = lib.sync_bookmarks_to_profile(prof_dir)
        assert added1 == 2
        # Second sync skips duplicates
        added2 = lib.sync_bookmarks_to_profile(prof_dir)
        assert added2 == 0
        bm_json = json.loads((prof_dir / "Default" / "Bookmarks").read_text(encoding="utf-8"))
        urls = [c["url"] for c in bm_json["roots"]["bookmark_bar"]["children"]]
        assert urls == ["https://muse.ai/", "https://browserscan.net/"]

        # Remove global extension
        rm = client.delete(f"/api/global-extensions/{ext['id']}", headers=auth)
        assert rm.status_code == 200
        assert rm.json()["extensions"] == []


# ---------- Feature 2: 2FA TOTP & Account Status + Remote MCP Gate ----------
def test_totp_2fa_encryption_redaction_and_mcp_gate(tmp_path):
    # RFC 6238 deterministic check (SHA1 secret = "12345678901234567890" -> GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ)
    assert normalize_totp_secret("otpauth://totp/Test:u?secret=JBSW-Y3DP-EHPK-3PXP") == "JBSWY3DPEHPK3PXP"
    out = generate_totp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", now=59)
    assert out["code"] == "287082"
    assert out["remaining_seconds"] == 1

    store = ProfileStore(tmp_path, auto_init=True)
    sessions = V12FakeSessions(store.data_dir)
    app = create_app(store, sessions, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    with TestClient(app) as client:
        created = client.post(
            "/api/profiles",
            headers=auth,
            json={
                "name": "2FA测试号",
                "account_status": "verify",
                "totp_secret": "JBSWY3DPEHPK3PXP",
            },
        ).json()
        pid = created["id"]
        assert created["account_status"] == "verify"
        assert created["has_totp"] is True
        assert created["totp_key"] is None  # Redacted from API response

        # Secret on disk must be DPAPI encrypted (not plaintext)
        raw_disk = (tmp_path / "profiles" / f"{pid}.json").read_text(encoding="utf-8")
        assert "JBSWY3DPEHPK3PXP" not in raw_disk

        # Export must strip totp_key
        exported = client.get(f"/api/profiles/{pid}/export", headers=auth).json()
        assert exported["totp_key"] is None

        # Live code works via local API
        totp = client.get(f"/api/profiles/{pid}/totp", headers=auth).json()
        assert len(totp["code"]) == 6 and totp["code"].isdigit()

        # PUT with empty totp_secret preserves existing secret
        client.put(
            f"/api/profiles/{pid}",
            headers=auth,
            json={"notes": "keep 2fa", "totp_secret": None},
        )
        assert client.get(f"/api/profiles/{pid}/totp", headers=auth).status_code == 200

        # Remote MCP get_totp_code is DENIED unless allow_totp=True
        client.put("/api/remote-mcp/settings", headers=auth, json={"enabled": True})
        tok = client.post("/api/remote-mcp/tokens", headers=auth, json={"name": "AI-2FA"}).json()
        tid = tok["token_meta"]["id"]
        mcp_headers = {**_MCP_HEADERS, "Authorization": f"Bearer {tok['token']}"}

        r_deny = client.post("/mcp", headers=mcp_headers, json=_rpc("get_totp_code", {"profile_id": pid}))
        is_err, txt = _extract_mcp(r_deny)
        assert is_err and "2FA" in txt

        # Enable allow_totp for this token -> succeeds
        client.patch(f"/api/remote-mcp/tokens/{tid}", headers=auth, json={"allow_totp": True})
        r_ok = client.post("/mcp", headers=mcp_headers, json=_rpc("get_totp_code", {"profile_id": pid}))
        is_err, txt = _extract_mcp(r_ok)
        assert not is_err, txt
        assert len(json.loads(txt)["code"]) == 6

        # Clear 2FA secret -> 404
        client.put(f"/api/profiles/{pid}", headers=auth, json={"clear_totp": True})
        assert client.get(f"/api/profiles/{pid}/totp", headers=auth).status_code == 404


# ---------- Feature 3: Cookie Robot ----------
def test_cookie_robot_warmup_and_ssrf_block(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    p = store.create_profile({**default_profile_draft(), "name": "养号测试"})
    sessions = V12FakeSessions(store.data_dir)
    app = create_app(store, sessions, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    with TestClient(app) as client:
        # Private URL blocked
        bad = client.post(
            f"/api/profiles/{p['id']}/cookie-robot/start",
            headers=auth,
            json={"urls": ["http://127.0.0.1:8080/admin"]},
        )
        assert bad.status_code == 400

        # Valid warm-up runs & completes
        started = client.post(
            f"/api/profiles/{p['id']}/cookie-robot/start",
            headers=auth,
            json={
                "urls": ["https://example.com/", "https://example.org/"],
                "dwell_seconds": 2,
                "scrolls": 1,
                "headless": True,
                "auto_stop": True,
            },
        )
        assert started.status_code == 200
        deadline = time.monotonic() + 10.0
        st = {}
        while time.monotonic() < deadline:
            st = client.get(f"/api/profiles/{p['id']}/cookie-robot/status", headers=auth).json()
            if st["status"] in {"done", "error", "stopped"}:
                break
            time.sleep(0.05)
        assert st["status"] == "done"
        assert st["visited"] == 2
        assert sessions.launch_calls[0]["headless"] is True
        assert p["id"] in sessions.stop_calls


# ---------- Feature 4: Multi-Device Encrypted Sync ----------
def test_encrypted_folder_sync_push_pull_and_tamper_detection(tmp_path):
    sync_dir = tmp_path / "nas_share"
    store_a = ProfileStore(tmp_path / "pc_a", auto_init=False)
    store_a.create_profile({**default_profile_draft(), "name": "台式机档案1"})
    sessions_a = V12FakeSessions(store_a.data_dir)
    app_a = create_app(store_a, sessions_a, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    with TestClient(app_a) as client_a:
        cfg = client_a.put(
            "/api/sync/config",
            headers=auth,
            json={
                "mode": "folder",
                "folder_path": str(sync_dir),
                "passphrase": "sync-secret-pass-2026",
                "include_data": False,
            },
        )
        assert cfg.status_code == 200
        assert cfg.json()["has_saved_passphrase"] is True

        pushed = client_a.post("/api/sync/push", headers=auth, json={})
        assert pushed.status_code == 200
        assert pushed.json()["meta"]["profile_count"] == 1

        st = client_a.get("/api/sync/status", headers=auth).json()
        assert st["has_remote"] is True
        assert st["meta"]["profile_count"] == 1

    # Pull on machine B
    store_b = ProfileStore(tmp_path / "pc_b", auto_init=False)
    sessions_b = V12FakeSessions(store_b.data_dir)
    app_b = create_app(store_b, sessions_b, api_token="tok", manage_remote_listener=False)
    with TestClient(app_b) as client_b:
        client_b.put(
            "/api/sync/config",
            headers=auth,
            json={"mode": "folder", "folder_path": str(sync_dir)},
        )
        pulled = client_b.post(
            "/api/sync/pull",
            headers=auth,
            json={"passphrase": "sync-secret-pass-2026"},
        )
        assert pulled.status_code == 200
        names = [p["name"] for p in store_b.list_profiles()]
        assert "台式机档案1" in names

        # Tamper archive -> SHA-256 check rejects pull
        (sync_dir / "zencloak-sync.zip").write_bytes(b"corrupted-bytes")
        bad_pull = client_b.post(
            "/api/sync/pull",
            headers=auth,
            json={"passphrase": "sync-secret-pass-2026"},
        )
        assert bad_pull.status_code == 400
        assert "SHA-256" in bad_pull.json()["detail"]


# ---------- Feature 5 & 6: Recorder, Network Capture & Audit Error Screenshot ----------
def test_recorder_network_capture_and_audit_error_screenshot(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    p = store.create_profile({**default_profile_draft(), "name": "抓包与录制号"})
    sessions = V12FakeSessions(store.data_dir)
    sessions.launch(p, headless=True)
    sessions.network_responses[p["id"]] = [
        {"method": "GET", "url": "https://api.muse.ai/v1/quota", "status": 200, "body_preview": '{"left": 99}'},
        {"method": "GET", "url": "https://cdn.other.com/img.json", "status": 200, "body_preview": "{}"},
    ]
    app = create_app(store, sessions, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    with TestClient(app) as client:
        # Action recorder
        r_start = client.post(f"/api/sessions/{p['id']}/recorder/start", headers=auth, json={})
        assert r_start.status_code == 200
        sessions.recorded_queue.append({"action": "click", "selector": "#checkin-btn"})
        r_stop = client.post(f"/api/sessions/{p['id']}/recorder/stop", headers=auth, json={})
        assert r_stop.status_code == 200
        assert r_stop.json()["steps"] == [{"action": "click", "selector": "#checkin-btn"}]

        # Remote MCP get_network_responses + error screenshot capture
        client.put("/api/remote-mcp/settings", headers=auth, json={"enabled": True})
        tok = client.post("/api/remote-mcp/tokens", headers=auth, json={"name": "AI-Net"}).json()
        mcp_headers = {**_MCP_HEADERS, "Authorization": f"Bearer {tok['token']}"}

        r_net = client.post(
            "/mcp",
            headers=mcp_headers,
            json=_rpc("get_network_responses", {"profile_id": p["id"], "url_filter": "muse.ai"}),
        )
        is_err, txt = _extract_mcp(r_net)
        assert not is_err, txt
        net_items = json.loads(txt)
        assert len(net_items) == 1 and "quota" in net_items[0]["url"]

        # Trigger a read_page error -> audit log attaches screenshot_id -> downloadable PNG
        sessions.fail_read_once = True
        r_fail = client.post(
            "/mcp",
            headers=mcp_headers,
            json=_rpc("read_page", {"profile_id": p["id"], "index": 0}),
        )
        is_err, _ = _extract_mcp(r_fail)
        assert is_err

        logs = client.get("/api/remote-mcp/logs?limit=10", headers=auth).json()["entries"]
        fail_entry = next(e for e in logs if e["tool"] == "read_page" and not e["ok"])
        shot_id = fail_entry.get("screenshot_id")
        assert shot_id

        shot_resp = client.get(f"/api/remote-mcp/logs/shot/{shot_id}", headers=auth)
        assert shot_resp.status_code == 200
        assert shot_resp.content == _TINY_PNG

        # Invalid shot_id rejected
        assert client.get("/api/remote-mcp/logs/shot/../../etc", headers=auth).status_code == 404


# ---------- Feature 7: Proxy Auto-Failover ----------
def test_proxy_auto_failover_prefers_same_region_and_fails_closed(tmp_path):
    pm = ProxyManager(data_root=tmp_path)
    handle = ProxyHandle(
        profile_id="p1",
        node="JP-01",
        mixed_port=10001,
        controller_port=10002,
        dns_port=10003,
        secret="s",
        work_dir=tmp_path,
        config_path=tmp_path / "config.yaml",
        process=None,
    )
    nodes = [
        {"name": "JP-01"},
        {"name": "JP-02"},
        {"name": "JP-03"},
        {"name": "US-Fast"},
    ]
    delays = {"JP-01": None, "JP-02": 180, "JP-03": 95, "US-Fast": 40}
    selected: list[str] = []
    pm.probe_handle_node = lambda h, name, **kw: delays.get(name)
    pm._select_node = lambda h, name: selected.append(name)

    info = pm.ensure_healthy_node(handle, nodes, "JP-01")
    assert info["failed_over"] is True
    assert info["from"] == "JP-01"
    # Same-region JP-03 (95ms) beats US-Fast (40ms)
    assert info["to"] == "JP-03"
    assert handle.node == "JP-03"
    assert selected == ["JP-03"]

    # All unreachable -> raises MihomoError (fail-closed)
    pm.probe_handle_node = lambda h, name, **kw: None
    with pytest.raises(MihomoError):
        pm.ensure_healthy_node(handle, nodes, "JP-01")


# ---------- Feature 8: Multi-Window Synchronizer ----------
def test_multi_window_synchronizer_mirrors_master_and_broadcasts(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    p1 = store.create_profile({**default_profile_draft(), "name": "主控窗"})
    p2 = store.create_profile({**default_profile_draft(), "name": "从控窗A"})
    p3 = store.create_profile({**default_profile_draft(), "name": "从控窗B"})
    sessions = V12FakeSessions(store.data_dir)
    for prof in (p1, p2, p3):
        sessions.launch(prof, headless=True)

    app = create_app(store, sessions, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    with TestClient(app) as client:
        st = client.post(
            "/api/workspace/sync/start",
            headers=auth,
            json={
                "master_id": p1["id"],
                "slave_ids": [p2["id"], p3["id"]],
                "jitter_min_ms": 0,
                "jitter_max_ms": 10,
            },
        )
        assert st.status_code == 200
        assert st.json()["active"] is True

        # Push master click event -> mirrored to p2 & p3
        sessions.recorded_queue.append({"action": "click", "selector": "#submit"})
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if len(sessions.act_calls) >= 2:
                break
            time.sleep(0.05)

        replayed_pids = {c["profile_id"] for c in sessions.act_calls}
        assert replayed_pids == {p2["id"], p3["id"]}

        # One-shot broadcast URL across all 3
        bc = client.post(
            "/api/workspace/sync/broadcast",
            headers=auth,
            json={
                "profile_ids": [p1["id"], p2["id"], p3["id"]],
                "steps": [{"action": "goto", "url": "https://muse.ai/"}],
                "jitter_min_ms": 0,
                "jitter_max_ms": 5,
            },
        )
        assert bc.status_code == 200
        assert bc.json()["ok"] is True

        stopped = client.post("/api/workspace/sync/stop", headers=auth)
        assert stopped.status_code == 200
        assert stopped.json()["active"] is False


def test_remote_mcp_tunnel_health_disconnect_and_recovery_audit(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    sessions = V12FakeSessions(store.data_dir)
    app = create_app(store, sessions, api_token="tok", manage_remote_listener=False)
    auth = {"Authorization": "Bearer tok"}

    probe_state = {"ok": False}

    def fake_probe(host: str) -> dict:
        if probe_state["ok"]:
            return {
                "host": host,
                "ok": True,
                "status_code": 401,
                "latency_ms": 120,
                "error": None,
                "checked_at": "2026-12-30T00:00:00+00:00",
            }
        return {
            "host": host,
            "ok": False,
            "status_code": 530,
            "latency_ms": 85,
            "error": "Cloudflare 隧道已离线 (HTTP 530)",
            "checked_at": "2026-12-30T00:00:00+00:00",
        }

    app.state.remote_mcp._tunnel_prober = fake_probe

    with TestClient(app) as client:
        client.put(
            "/api/remote-mcp/settings",
            headers=auth,
            json={"enabled": True, "allowed_hosts": ["mcp.example.com"]},
        )
        r1 = client.get("/api/remote-mcp/tunnel-health?force=true", headers=auth).json()
        assert r1["all_ok"] is False
        assert r1["hosts"][0]["status_code"] == 530

        # Recovery logs a recovery entry
        probe_state["ok"] = True
        r2 = client.get("/api/remote-mcp/tunnel-health?force=true", headers=auth).json()
        assert r2["all_ok"] is True

        logs = client.get("/api/remote-mcp/logs?limit=10", headers=auth).json()["entries"]
        tunnel_logs = [e for e in logs if e.get("tool") == "tunnel_health"]
        assert len(tunnel_logs) == 2
        assert tunnel_logs[0]["ok"] is True and tunnel_logs[0]["client_name"] == "系统巡检"
        assert tunnel_logs[1]["ok"] is False and "530" in (tunnel_logs[1].get("error") or "")

