import json
from pathlib import Path

from fastapi.testclient import TestClient

from zencloak.api import create_app
from zencloak.core.fingerprint import default_profile_draft
from zencloak.core.profiles import ProfileStore

_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": "127.0.0.1",
}


class Phase3FakeSessions:
    def __init__(self, data_root: Path):
        self.data_root = data_root
        self.running: dict[str, dict] = {}
        self.launch_calls: list[dict] = []
        self.stop_calls: list[str] = []
        self.open_url_calls: list[dict] = []
        self.act_calls: list[dict] = []
        self.probe_calls: list[str] = []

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

    def locate(self, profile_id):
        return {"profile_id": profile_id, "located": True}

    def open_url(self, profile_id, url, background=False):
        self.open_url_calls.append(
            {"profile_id": profile_id, "url": url, "background": background}
        )
        return {"ok": True, "url": url, "page_index": 0, "background": background}

    def run_probe(self, profile_id):
        self.probe_calls.append(profile_id)
        return {
            "webdriver": False,
            "user_agent": "Mozilla/5.0",
            "languages": ["zh-CN", "zh"],
            "timezone": "Asia/Shanghai",
            "hardware_concurrency": 8,
            "device_memory": 8,
            "screen": {"width": 1920, "height": 1080},
            "webgl": {"vendor": "Google Inc.", "renderer": "ANGLE"},
            "webrtc_ips": [],
            "plugins_count": 5,
            "canvas_ok": True,
        }

    def run_page_op(self, profile_id, **kwargs):
        op = kwargs.get("op")
        if op == "list":
            return [{"index": 0, "url": "https://example.com", "title": "Example"}]
        if op == "read":
            return {
                "index": 0,
                "url": "https://example.com",
                "title": "Example",
                "text": "hello world",
            }
        if op == "act":
            self.act_calls.append({"profile_id": profile_id, **kwargs})
            return {"ok": True, "steps_run": len(kwargs.get("steps") or [])}
        raise AssertionError(f"Unexpected op: {op}")


def _rpc_call_tool(name: str, arguments: dict | None = None, req_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def _parse_mcp_json(resp) -> dict:
    text = resp.text.strip()
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        for line in text.splitlines():
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    return json.loads(payload)
    return resp.json()


def _extract_tool_result(rpc_body: dict) -> tuple[bool, str]:
    result = rpc_body.get("result") or {}
    is_error = bool(result.get("isError"))
    chunks = result.get("content") or []
    text = "\n".join(c.get("text", "") for c in chunks if isinstance(c, dict))
    return is_error, text


def _make_app(tmp_path: Path):
    store = ProfileStore(tmp_path, auto_init=True)
    p1 = store.create_profile({**default_profile_draft(), "name": "Alpha"})
    p2 = store.create_profile({**default_profile_draft(), "name": "Beta"})
    sessions = Phase3FakeSessions(store.data_dir)
    local_token = "local-api-token-phase3"
    app = create_app(
        store,
        sessions,
        api_token=local_token,
        manage_remote_listener=False,
    )
    return app, store, sessions, p1, p2, local_token


def test_per_ai_profile_allowlist_and_action_override(tmp_path):
    app, _, sessions, p1, p2, local_token = _make_app(tmp_path)
    auth_local = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        # Enable remote MCP with global allow_actions=False
        resp = client.put(
            "/api/remote-mcp/settings",
            headers=auth_local,
            json={"enabled": True, "allow_actions": False},
        )
        assert resp.status_code == 200

        # Create token A restricted to p1, overriding allow_actions=True
        tok_a = client.post(
            "/api/remote-mcp/tokens",
            headers=auth_local,
            json={"name": "Muse-A"},
        ).json()
        tok_a_id = tok_a["token_meta"]["id"]
        tok_a_secret = tok_a["token"]
        patch_resp = client.patch(
            f"/api/remote-mcp/tokens/{tok_a_id}",
            headers=auth_local,
            json={"allowed_profile_ids": [p1["id"]], "allow_actions": True},
        )
        assert patch_resp.status_code == 200
        meta_a = next(t for t in patch_resp.json()["tokens"] if t["id"] == tok_a_id)
        assert meta_a["allowed_profile_ids"] == [p1["id"]]
        assert meta_a["allow_actions"] is True

        # Create token B unrestricted, explicitly forcing allow_actions=False
        tok_b = client.post(
            "/api/remote-mcp/tokens",
            headers=auth_local,
            json={"name": "Reader-B"},
        ).json()
        tok_b_id = tok_b["token_meta"]["id"]
        tok_b_secret = tok_b["token"]
        client.patch(
            f"/api/remote-mcp/tokens/{tok_b_id}",
            headers=auth_local,
            json={"allowed_profile_ids": [], "allow_actions": False},
        )

        # Launch both profiles
        sessions.launch(p1, headless=True)
        sessions.launch(p2, headless=True)

        headers_a = {**_MCP_HEADERS, "Authorization": f"Bearer {tok_a_secret}"}
        headers_b = {**_MCP_HEADERS, "Authorization": f"Bearer {tok_b_secret}"}

        # Token A list_profiles only sees p1
        r = client.post("/mcp", headers=headers_a, json=_rpc_call_tool("list_profiles"))
        assert r.status_code == 200
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert not is_err
        items = json.loads(txt)
        assert [item["id"] for item in items] == [p1["id"]]

        # Token A list_sessions only sees p1
        r = client.post("/mcp", headers=headers_a, json=_rpc_call_tool("list_sessions"))
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert not is_err
        sess_items = json.loads(txt)
        assert [item["profile_id"] for item in sess_items] == [p1["id"]]

        # Token A calling read_page on p2 is rejected
        r = client.post(
            "/mcp",
            headers=headers_a,
            json=_rpc_call_tool("read_page", {"profile_id": p2["id"], "index": 0}),
        )
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert is_err
        assert "白名单" in txt or "无权" in txt

        # Token A calling act_page on p1 succeeds despite global allow_actions=False
        r = client.post(
            "/mcp",
            headers=headers_a,
            json=_rpc_call_tool(
                "act_page",
                {"profile_id": p1["id"], "index": 0, "steps": [{"action": "wait", "ms": 100}]},
            ),
        )
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert not is_err, txt
        assert len(sessions.act_calls) == 1

        # Token A calling act_page with uppercase/padded " GOTO " to 127.0.0.1 is blocked (SSRF)
        r = client.post(
            "/mcp",
            headers=headers_a,
            json=_rpc_call_tool(
                "act_page",
                {
                    "profile_id": p1["id"],
                    "index": 0,
                    "steps": [{"action": " GOTO ", "url": "http://127.0.0.1:8080/secret"}],
                },
            ),
        )
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert is_err, txt
        assert len(sessions.act_calls) == 1

        # Flip global allow_actions=True; Token B still blocked because allow_actions=False
        client.put(
            "/api/remote-mcp/settings",
            headers=auth_local,
            json={"allow_actions": True},
        )
        r = client.post(
            "/mcp",
            headers=headers_b,
            json=_rpc_call_tool(
                "act_page",
                {"profile_id": p1["id"], "index": 0, "steps": [{"action": "wait", "ms": 100}]},
            ),
        )
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert is_err
        assert "禁用" in txt or "未开启" in txt


def test_phase3_new_mcp_tools_and_human_takeover(tmp_path):
    app, _, sessions, p1, p2, local_token = _make_app(tmp_path)
    auth_local = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        client.put(
            "/api/remote-mcp/settings",
            headers=auth_local,
            json={"enabled": True, "allow_actions": False},
        )
        tok = client.post(
            "/api/remote-mcp/tokens",
            headers=auth_local,
            json={"name": "Muse-Agent"},
        ).json()
        tok_id = tok["token_meta"]["id"]
        tok_secret = tok["token"]
        # Restrict to p1 only
        client.patch(
            f"/api/remote-mcp/tokens/{tok_id}",
            headers=auth_local,
            json={"allowed_profile_ids": [p1["id"]]},
        )

        sessions.launch(p1, headless=True)
        sessions.launch(p2, headless=True)
        headers = {**_MCP_HEADERS, "Authorization": f"Bearer {tok_secret}"}

        # 1. wait_for_selector works even when act_page is disabled (read-only wait)
        r = client.post(
            "/mcp",
            headers=headers,
            json=_rpc_call_tool(
                "wait_for_selector",
                {
                    "profile_id": p1["id"],
                    "index": 0,
                    "selector": "#login-btn",
                    "timeout_ms": 5000,
                },
            ),
        )
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert not is_err, txt
        assert sessions.act_calls[-1]["steps"] == [
            {"action": "wait", "selector": "#login-btn", "ms": 5000}
        ]

        # 2. batch_health_check only checks p1 (respects allowlist)
        r = client.post("/mcp", headers=headers, json=_rpc_call_tool("batch_health_check"))
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert not is_err, txt
        batch = json.loads(txt)
        assert isinstance(batch, list) and len(batch) == 1
        assert batch[0]["profile_id"] == p1["id"]
        assert batch[0]["ok"] is True
        assert sessions.probe_calls == [p1["id"]]

        # 3. request_human_takeover registers a pending banner & supports relaunch-headed
        r = client.post(
            "/mcp",
            headers=headers,
            json=_rpc_call_tool(
                "request_human_takeover",
                {"profile_id": p1["id"], "reason": "需要人工滑块验证"},
            ),
        )
        is_err, txt = _extract_tool_result(_parse_mcp_json(r))
        assert not is_err, txt
        takeover_data = json.loads(txt)
        assert takeover_data["ok"] is True
        takeover_id = takeover_data["takeover_id"]

        # Desktop UI polls /api/remote-mcp/takeovers
        pending = client.get("/api/remote-mcp/takeovers", headers=auth_local).json()["items"]
        assert len(pending) == 1
        assert pending[0]["id"] == takeover_id
        assert pending[0]["reason"] == "需要人工滑块验证"
        assert pending[0]["client_name"] == "Muse-Agent"

        # Relaunch headed stops headless, launches headed, and dismisses takeover
        relaunch = client.post(
            f"/api/remote-mcp/takeovers/{takeover_id}/relaunch-headed",
            headers=auth_local,
        )
        assert relaunch.status_code == 200
        assert relaunch.json()["session"]["headless"] is False
        assert p1["id"] in sessions.stop_calls
        assert sessions.launch_calls[-1] == {"profile_id": p1["id"], "headless": False}

        # Takeover queue is now empty
        after = client.get("/api/remote-mcp/takeovers", headers=auth_local).json()["items"]
        assert after == []


def test_mini_rpa_scheduled_tasks_crud_and_run_now(tmp_path):
    app, store, sessions, p1, _, local_token = _make_app(tmp_path)
    auth_local = {"Authorization": f"Bearer {local_token}"}

    with TestClient(app) as client:
        # Validation: interval < 5 rejected
        bad = client.post(
            "/api/tasks",
            headers=auth_local,
            json={
                "name": "太快了",
                "profile_id": p1["id"],
                "url": "https://example.com",
                "interval_minutes": 1,
            },
        )
        assert bad.status_code == 400

        # Create valid task
        created = client.post(
            "/api/tasks",
            headers=auth_local,
            json={
                "name": "每日保活",
                "profile_id": p1["id"],
                "url": "https://example.com/checkin",
                "steps": [{"action": "wait", "ms": 200}],
                "interval_minutes": 30,
                "headless": True,
                "auto_stop": True,
            },
        )
        assert created.status_code == 200
        task = created.json()
        task_id = task["id"]
        assert task["profile_name"] == "Alpha"
        assert task["enabled"] is True

        # List tasks
        listed = client.get("/api/tasks", headers=auth_local).json()
        assert len(listed) == 1
        assert listed[0]["id"] == task_id

        # Run task now -> launches headless, opens url, runs steps, auto-stops
        ran = client.post(f"/api/tasks/{task_id}/run", headers=auth_local)
        assert ran.status_code == 200
        ran_task = ran.json()
        assert ran_task["last_status"] == "ok"
        assert ran_task["last_error"] is None
        assert sessions.launch_calls == [{"profile_id": p1["id"], "headless": True}]
        assert sessions.open_url_calls == [
            {"profile_id": p1["id"], "url": "https://example.com/checkin", "background": True}
        ]
        assert len(sessions.act_calls) == 1
        assert sessions.stop_calls == [p1["id"]]

        # Persisted on disk
        tasks_file = store.data_dir / "tasks.json"
        assert tasks_file.exists()
        disk_tasks = json.loads(tasks_file.read_text(encoding="utf-8"))
        assert disk_tasks[0]["last_status"] == "ok"

        # Patch & delete
        patched = client.patch(
            f"/api/tasks/{task_id}",
            headers=auth_local,
            json={"enabled": False, "interval_minutes": 120},
        )
        assert patched.status_code == 200
        assert patched.json()["enabled"] is False
        assert patched.json()["interval_minutes"] == 120

        deleted = client.delete(f"/api/tasks/{task_id}", headers=auth_local)
        assert deleted.status_code == 200
        assert client.get("/api/tasks", headers=auth_local).json() == []
