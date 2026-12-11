import json

import pytest
from fastapi.testclient import TestClient

from zencloak.api import create_app
from zencloak.core.fingerprint import default_profile_draft

from pathlib import Path
from zencloak.core.profiles import ProfileStore
from zencloak.core.sessions import SessionError


class FakeSessions:
    def __init__(self, data_root=None):
        self.sessions = {}
        self.opened = []
        self.data_root = Path(data_root) if data_root else Path("browser-data")

    def profile_dir(self, profile_id):
        """Mirror the real resolver, including its traversal rejection."""
        root = self.data_root.resolve()
        candidate = (root / profile_id).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError(f"非法档案 ID: {profile_id!r}")
        return candidate

    def status(self, profile_id=None):
        if profile_id is None:
            return [
                self.status(pid)
                for pid, status in sorted(self.sessions.items())
                if status["status"] != "stopped"
            ]
        return self.sessions.get(
            profile_id,
            {
                "profile_id": profile_id,
                "status": "stopped",
                "started_at": None,
                "stopped_at": None,
                "error": None,
            },
        )

    def launch(self, profile):
        profile_id = profile["id"]
        if self.sessions.get(profile_id, {}).get("status") == "running":
            raise RuntimeError("已在运行")
        self.sessions[profile_id] = {
            "profile_id": profile_id,
            "status": "running",
            "started_at": "2026-01-01T00:00:00+00:00",
            "stopped_at": None,
            "error": None,
        }
        return self.status(profile_id)

    def stop(self, profile_id, clear_cache: bool = False):
        self.cleared_cache = getattr(self, "cleared_cache", [])
        if clear_cache:
            self.cleared_cache.append(profile_id)
        self.sessions[profile_id] = {
            "profile_id": profile_id,
            "status": "stopped",
            "started_at": None,
            "stopped_at": "2026-01-01T00:00:00+00:00",
            "error": None,
        }
        return self.status(profile_id)

    def open_url(self, profile_id, url, background=False):
        if self.sessions.get(profile_id, {}).get("status") != "running":
            raise SessionError("档案未运行")
        self.opened.append((profile_id, url, background))
        return {**self.status(profile_id), "opened": True, "page_index": 1}

    def locate(self, profile_id):
        if self.sessions.get(profile_id, {}).get("status") != "running":
            raise SessionError("档案未运行")
        return {"ok": True}

    def arrange_windows(self, mode: str = "grid"):
        if mode not in {"grid", "split-grid", "maximize"}:
            raise SessionError(f"不支持的排布模式: {mode}")
        running = [pid for pid, s in self.sessions.items() if s.get("status") == "running"]
        return {"arranged": len(running), "mode": mode}
    def run_page_op(self, profile_id, op, index=None, max_chars=None, path=None, timeout=30.0, **kwargs):
        if self.sessions.get(profile_id, {}).get("status") != "running":
            raise SessionError("档案未运行")
        if op == "list":
            return [{"index": 0, "url": "https://example.com", "title": "Example"}]
        if op == "read":
            return {"url": "https://example.com", "title": "Example", "text": "正文" * 10}
        if op == "snapshot":
            return {"url": "https://example.com", "title": "Example", "snapshot": "- button \"提交\""}
        if op == "act":
            return {"url": "https://example.com", "title": "Example", "completed": len(kwargs.get("steps") or [])}
        if op == "screenshot":
            Path(path).write_bytes(b"png")
            return {"path": path}
        raise SessionError("未知页面操作")

    def run_probe(self, profile_id):
        if self.sessions.get(profile_id, {}).get("status") != "running":
            raise SessionError("档案未运行")
        return {
            "webdriver": False,
            "userAgent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/146.0.0.0",
            "language": "en-US",
            "languages": ["en-US"],
            "timezone": "America/New_York",
            "screenWidth": 1920,
            "screenHeight": 1080,
            "deviceMemory": 16,
            "hardwareConcurrency": 8,
            "webrtcIps": [],
            "webgl": {"vendor": "v", "renderer": "r"},
            "canvas": {"first": 1, "second": 2},
        }


@pytest.fixture()
def client(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    sessions = FakeSessions(data_root=tmp_path / "browser-data")
    api_client = TestClient(create_app(store, sessions, api_token="test-token"))
    api_client.headers.update({"Authorization": "Bearer test-token"})
    return api_client, store, sessions


def _draft(name="新档案"):
    return {**default_profile_draft(), "name": name}


def test_health(client):
    api_client, _, _ = client
    response = api_client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_proxy_subscription_import_and_list(client):
    api_client, _, _ = client
    source = """
proxies:
  - {name: 直连, type: direct}
  - name: 美国节点
    type: vless
    server: 1.2.3.4
    port: 443
"""
    response = api_client.post(
        "/api/proxy/subscriptions/import",
        json={"source": source, "name": "测试订阅"},
    )
    assert response.status_code == 200
    meta = response.json()
    assert meta["name"] == "测试订阅"
    assert meta["nodes"][0]["region"] == "US"
    subs = api_client.get("/api/proxy/subscriptions").json()
    assert any(item["id"] == meta["id"] for item in subs)
    nodes = api_client.get(
        f"/api/proxy/subscriptions/{meta['id']}/nodes"
    ).json()
    assert nodes[0]["name"] == "美国节点"


class FakeProxyManager:
    def status(self, profile_id):
        if profile_id == "aaaaaaaaaaaa":
            return {
                "profile_id": profile_id,
                "status": "running",
                "node": "美国节点",
                "mixed_port": 17891,
                "controller_port": 19091,
                "error": None,
                "started_at": "2026-01-01T00:00:00+00:00",
            }
        return {"profile_id": profile_id, "status": "stopped"}

    def detect_exit_ip(self, profile_id):
        return "1.2.3.4"


def test_session_proxy_status(client):
    api_client, store, _ = client
    manager = FakeProxyManager()
    api_client = TestClient(
        create_app(store, FakeSessions(), api_token="test-token", proxy_manager=manager)
    )
    api_client.headers.update({"Authorization": "Bearer test-token"})
    response = api_client.get("/api/sessions/aaaaaaaaaaaa/proxy/status")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "running"
    assert data["exit_ip"] == "1.2.3.4"


def test_list_profiles_includes_auto_initialized_local_profile(client):
    api_client, _, _ = client
    profiles = api_client.get("/api/profiles").json()
    assert len(profiles) == 1
    assert profiles[0]["name"] == "本地档案"


def test_create_profile_returns_persisted_profile(client):
    api_client, store, _ = client
    response = api_client.post("/api/profiles", json=_draft("工作档案"))
    assert response.status_code == 200
    profile = response.json()
    assert profile["name"] == "工作档案"
    assert store.get_profile(profile["id"]) == profile


def test_create_profile_with_partial_payload_uses_defaults(client):
    api_client, _, _ = client
    response = api_client.post("/api/profiles", json={"name": "简档"})
    assert response.status_code == 200
    profile = response.json()
    assert profile["name"] == "简档"
    assert 10000 <= profile["seed"] <= 99999
    assert profile["timezone"] == "Asia/Shanghai"
    assert profile["cn_direct"] is True


def test_create_profile_rejects_invalid_payload(client):
    api_client, _, _ = client
    payload = _draft()
    payload["seed"] = 42
    response = api_client.post("/api/profiles", json=payload)
    assert response.status_code == 400


def test_get_missing_profile_returns_404(client):
    api_client, _, _ = client
    assert api_client.get("/api/profiles/missing").status_code == 404


def test_update_profile(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    created["name"] = "改名档案"
    created["seed"] = 54321
    response = api_client.put(f"/api/profiles/{created['id']}", json=created)
    assert response.status_code == 200
    updated = response.json()
    assert updated["name"] == "改名档案"
    assert updated["seed"] == 54321


def test_delete_profile_then_404(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    assert api_client.delete(f"/api/profiles/{created['id']}").status_code == 204
    assert api_client.get(f"/api/profiles/{created['id']}").status_code == 404


def test_sessions_reports_all_profiles(client):
    api_client, _, _ = client
    sessions = api_client.get("/api/sessions").json()
    assert len(sessions) == 1
    assert sessions[0]["status"] == "stopped"


def test_launch_endpoint_starts_profile(client):
    api_client, _, _ = client
    profile = api_client.post("/api/profiles", json=_draft("启动档案")).json()
    response = api_client.post(f"/api/sessions/{profile['id']}/launch")
    assert response.status_code == 200
    assert response.json()["status"] == "running"


def test_launch_endpoint_missing_profile_returns_404(client):
    api_client, _, _ = client
    assert api_client.post("/api/sessions/missing/launch").status_code == 404


def test_stop_endpoint_returns_stopped(client):
    api_client, _, sessions = client
    profile = api_client.post("/api/profiles", json=_draft()).json()
    api_client.post(f"/api/sessions/{profile['id']}/launch")
    response = api_client.post(f"/api/sessions/{profile['id']}/stop")
    assert response.status_code == 200
    assert response.json()["status"] == "stopped"

    cleared = api_client.post(f"/api/sessions/{profile['id']}/stop?clear_cache=true")
    assert cleared.status_code == 200
    assert profile["id"] in sessions.cleared_cache


def test_open_url_endpoint_requires_running_session(client):
    api_client, _, _ = client
    profile = api_client.post("/api/profiles", json=_draft()).json()
    closed = api_client.post(
        f"/api/sessions/{profile['id']}/open", json={"url": "https://example.com"}
    )
    assert closed.status_code == 409
    api_client.post(f"/api/sessions/{profile['id']}/launch")
    opened = api_client.post(
        f"/api/sessions/{profile['id']}/open", json={"url": "https://example.com"}
    )
    assert opened.status_code == 200


def test_open_url_endpoint_rejects_non_http_scheme(client):
    api_client, _, _ = client
    profile = api_client.post("/api/profiles", json=_draft()).json()
    api_client.post(f"/api/sessions/{profile['id']}/launch")
    response = api_client.post(
        f"/api/sessions/{profile['id']}/open",
        json={"url": "file:///C:/Windows/win.ini"},
    )
    assert response.status_code == 400


def test_engine_endpoint_returns_health_keys(client):
    api_client, _, _ = client
    response = api_client.get("/api/engine")
    assert response.status_code == 200
    assert "available" in response.json()
    assert "version" in response.json()


def test_health_does_not_require_token(client):
    api_client, _, _ = client
    response = api_client.get("/api/health")
    assert response.status_code == 200


def test_api_requires_token(client):
    api_client, _, _ = client
    response = api_client.get("/api/profiles", headers={"Authorization": ""})
    assert response.status_code == 401


def test_export_import_roundtrip(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft("导出档案")).json()
    exported = api_client.get(f"/api/profiles/{created['id']}/export")
    assert exported.status_code == 200
    data = exported.json()
    assert data["id"] == created["id"]
    imported = api_client.post("/api/profiles/import", json=data)
    assert imported.status_code == 200
    imported_profile = imported.json()
    assert imported_profile["id"] != created["id"]
    assert imported_profile["name"] == created["name"]


def test_duplicate_profile(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft("原档案")).json()
    duplicated = api_client.post(f"/api/profiles/{created['id']}/duplicate")
    assert duplicated.status_code == 200
    copy = duplicated.json()
    assert copy["id"] != created["id"]
    assert copy["name"] == "原档案 副本"


def test_delete_moves_profile_to_recycle_bin(client):
    api_client, store, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    data_dir = store.profile_data_dir(created["id"])
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "cookies").write_text("x", encoding="utf-8")
    assert api_client.delete(f"/api/profiles/{created['id']}").status_code == 204
    assert api_client.get(f"/api/profiles/{created['id']}").status_code == 404
    recycled = api_client.get("/api/recycle-bin").json()
    assert [p["id"] for p in recycled] == [created["id"]]
    restored = api_client.post(f"/api/recycle-bin/{created['id']}/restore")
    assert restored.status_code == 200
    assert api_client.get(f"/api/profiles/{created['id']}").status_code == 200
    assert store.profile_data_dir(created["id"]).exists()


def test_recycle_bin_permanent_delete(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    api_client.delete(f"/api/profiles/{created['id']}")
    assert (
        api_client.delete(f"/api/recycle-bin/{created['id']}").status_code == 204
    )
    assert api_client.get("/api/recycle-bin").json() == []


def test_batch_launch_and_stop(client):
    api_client, _, _ = client
    first = api_client.post("/api/profiles", json=_draft("甲")).json()
    second = api_client.post("/api/profiles", json=_draft("乙")).json()
    launched = api_client.post(
        "/api/sessions/batch-launch",
        json={"ids": [first["id"], second["id"]]},
    )
    assert launched.status_code == 200
    assert all(item["ok"] for item in launched.json())
    stopped = api_client.post(
        "/api/sessions/batch-stop",
        json={"ids": [first["id"], second["id"]]},
    )
    assert stopped.status_code == 200
    assert all(item["ok"] for item in stopped.json())


def test_batch_launch_reports_missing_profile(client):
    api_client, _, _ = client
    results = api_client.post(
        "/api/sessions/batch-launch", json={"ids": ["missingprofile"]}
    ).json()
    assert results[0]["ok"] is False


def test_open_downloads_opens_profile_folder(monkeypatch, client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    opened = []
    monkeypatch.setattr("zencloak.api.os.startfile", opened.append)
    response = api_client.post(f"/api/profiles/{created['id']}/open-downloads")
    assert response.status_code == 200
    assert opened and opened[0].endswith("Downloads")
    assert response.json()["opened"] is True



class RunningProxyManager(FakeProxyManager):
    def status(self, profile_id):
        base = super().status(profile_id)
        if "mixed_port" not in base:
            base = {**base, "mixed_port": 17891}
        return {**base, "status": "running"}


def _consistency_client(monkeypatch, tmp_path, geo=None):
    store = ProfileStore(tmp_path, auto_init=True)
    api_client = TestClient(
        create_app(
            store,
            FakeSessions(),
            api_token="test-token",
            proxy_manager=RunningProxyManager(),
        )
    )
    api_client.headers.update({"Authorization": "Bearer test-token"})
    monkeypatch.setattr(
        "zencloak.api.lookup_ip_geo",
        lambda proxy_url=None, timeout=10.0, fetch=None: geo
        or {
            "ip": "5.6.7.8",
            "country": "US",
            "city": "New York",
            "timezone": "America/New_York",
        },
    )
    return api_client, store


def _enable_builtin_proxy(api_client, profile_id):
    profile = api_client.get(f"/api/profiles/{profile_id}").json()
    api_client.put(
        f"/api/profiles/{profile_id}",
        json={**profile, "proxy_enabled": True, "proxy_mode": "mihomo"},
    )


def test_session_consistency_requires_proxy(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    response = api_client.get(f"/api/sessions/{created['id']}/consistency")
    assert response.status_code == 200
    data = response.json()
    assert data["checked"] is False
    assert "未启用代理" in data["reason"]


def test_session_consistency_reports_timezone_mismatch(monkeypatch, tmp_path):
    api_client, _ = _consistency_client(monkeypatch, tmp_path)
    created = api_client.post("/api/profiles", json=_draft()).json()
    _enable_builtin_proxy(api_client, created["id"])
    response = api_client.get(f"/api/sessions/{created['id']}/consistency")
    assert response.status_code == 200
    data = response.json()
    assert data["checked"] is True
    assert data["ip"] == "5.6.7.8"
    assert data["ip_timezone"] == "America/New_York"
    assert "timezone" in [w["kind"] for w in data["warnings"]]


def test_session_consistency_when_proxy_stopped(client, monkeypatch):
    api_client, _, _ = client  # fixture client has no proxy_manager -> 503 path
    created = api_client.post("/api/profiles", json=_draft()).json()
    profile = api_client.get(f"/api/profiles/{created['id']}").json()
    api_client.put(
        f"/api/profiles/{created['id']}",
        json={**profile, "proxy_enabled": True, "proxy_mode": "mihomo"},
    )
    response = api_client.get(f"/api/sessions/{created['id']}/consistency")
    assert response.status_code == 503


def test_session_apply_ip_timezone(monkeypatch, tmp_path):
    api_client, store = _consistency_client(monkeypatch, tmp_path)
    created = api_client.post("/api/profiles", json=_draft()).json()
    _enable_builtin_proxy(api_client, created["id"])
    assert created["timezone"] == "Asia/Shanghai"
    response = api_client.post(f"/api/sessions/{created['id']}/apply-ip-timezone")
    assert response.status_code == 200
    assert response.json()["timezone"] == "America/New_York"
    assert store.get_profile(created["id"])["timezone"] == "America/New_York"


def test_session_apply_ip_timezone_already_consistent(monkeypatch, tmp_path):
    api_client, _ = _consistency_client(
        monkeypatch,
        tmp_path,
        geo={
            "ip": "5.6.7.8",
            "country": "CN",
            "city": "Shanghai",
            "timezone": "Asia/Shanghai",
        },
    )
    created = api_client.post("/api/profiles", json=_draft()).json()
    _enable_builtin_proxy(api_client, created["id"])
    response = api_client.post(f"/api/sessions/{created['id']}/apply-ip-timezone")
    assert response.status_code == 409


def test_session_health_check_requires_running(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    response = api_client.post(f"/api/sessions/{created['id']}/health-check")
    assert response.status_code == 409
    assert "档案未运行" in response.json()["detail"]


def test_session_health_check_returns_report(client, monkeypatch):
    api_client, store, sessions = client
    monkeypatch.setattr(
        "zencloak.api.lookup_ip_geo",
        lambda proxy_url=None, timeout=10.0, fetch=None: {
            "ip": "5.6.7.8",
            "country": "US",
            "city": "New York",
            "timezone": "America/New_York",
        },
    )
    created = api_client.post("/api/profiles", json=_draft()).json()
    profile = {
        **store.get_profile(created["id"]),
        "timezone": "America/New_York",
        "locale": "en-US",
    }
    store.update_profile(created["id"], profile)
    sessions.launch(store.get_profile(created["id"]))
    response = api_client.post(f"/api/sessions/{created['id']}/health-check")
    assert response.status_code == 200
    report = response.json()
    ids = [check["id"] for check in report["checks"]]
    assert {"webdriver", "user_agent", "language", "timezone", "webrtc",
            "canvas", "geo_timezone", "geo_locale"} <= set(ids)
    assert report["summary"]["fail"] == 0
    statuses = {check["id"]: check["status"] for check in report["checks"]}
    assert statuses["geo_timezone"] == "pass"


def test_session_pages_list_content_screenshot(client):
    api_client, store, sessions = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    sessions.launch(store.get_profile(created["id"]))

    response = api_client.get(f"/api/sessions/{created['id']}/pages")
    assert response.status_code == 200
    assert response.json()[0]["title"] == "Example"

    response = api_client.get(f"/api/sessions/{created['id']}/pages/0/content")
    assert response.status_code == 200
    assert response.json()["text"].startswith("正文")

    response = api_client.post(f"/api/sessions/{created['id']}/pages/0/screenshot")
    assert response.status_code == 200
    assert Path(response.json()["path"]).read_bytes() == b"png"

    snap = api_client.get(f"/api/sessions/{created['id']}/pages/0/snapshot")
    assert snap.status_code == 200
    assert "提交" in snap.json()["snapshot"]

    act = api_client.post(
        f"/api/sessions/{created['id']}/pages/0/act",
        json={"steps": [{"action": "click", "selector": "button"}]},
    )
    assert act.status_code == 200
    assert act.json()["completed"] == 1

    bad_act = api_client.post(
        f"/api/sessions/{created['id']}/pages/0/act",
        json={"steps": []},
    )
    assert bad_act.status_code == 400


def test_session_pages_require_running(client):
    api_client, _, _ = client
    created = api_client.post("/api/profiles", json=_draft()).json()
    response = api_client.get(f"/api/sessions/{created['id']}/pages")
    assert response.status_code == 409
    response = api_client.post(f"/api/sessions/{created['id']}/pages/0/screenshot")
    assert response.status_code == 409


def test_proxy_subscription_refresh(client, monkeypatch):
    api_client, _, _ = client
    monkeypatch.setattr(
        "zencloak.api.refresh_subscription",
        lambda root, sub_id: {"id": sub_id, "name": "x", "nodes": [], "providers": {}},
    )
    response = api_client.post("/api/proxy/subscriptions/abc123def456/refresh")
    assert response.status_code == 200

    monkeypatch.setattr(
        "zencloak.api.refresh_subscription",
        lambda root, sub_id: (_ for _ in ()).throw(ValueError("订阅不存在")),
    )
    response = api_client.post("/api/proxy/subscriptions/missing/refresh")
    assert response.status_code == 404


def test_proxy_subscription_delete_flow(client):
    api_client, store, _ = client
    source = """
proxies:
  - {name: 测试节点, type: vless, server: 1.2.3.4, port: 443}
"""
    meta = api_client.post(
        "/api/proxy/subscriptions/import", json={"source": source, "name": "待删"}
    ).json()

    # 被档案引用时拒绝删除
    created = api_client.post("/api/profiles", json=_draft()).json()
    profile = api_client.get(f"/api/profiles/{created['id']}").json()
    api_client.put(
        f"/api/profiles/{created['id']}",
        json={**profile, "proxy_enabled": True, "proxy_mode": "mihomo",
              "proxy_subscription_id": meta["id"]},
    )
    response = api_client.delete(f"/api/proxy/subscriptions/{meta['id']}")
    assert response.status_code == 409
    assert "正被 1 个档案使用" in response.json()["detail"]

    # 解除引用后可删除
    api_client.put(
        f"/api/profiles/{created['id']}",
        json={**profile, "proxy_enabled": False, "proxy_subscription_id": None},
    )
    response = api_client.delete(f"/api/proxy/subscriptions/{meta['id']}")
    assert response.status_code == 200


def test_proxy_subscription_rename_and_force_delete(client):
    api_client, _, _ = client
    source = """
proxies:
  - {name: 测试节点, type: vless, server: 1.2.3.4, port: 443}
"""
    meta = api_client.post(
        "/api/proxy/subscriptions/import", json={"source": source, "name": "原名"}
    ).json()
    renamed = api_client.patch(
        f"/api/proxy/subscriptions/{meta['id']}", json={"name": "新机场名"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "新机场名"

    created = api_client.post("/api/profiles", json=_draft()).json()
    profile = api_client.get(f"/api/profiles/{created['id']}").json()
    api_client.put(
        f"/api/profiles/{created['id']}",
        json={**profile, "proxy_enabled": True, "proxy_mode": "mihomo",
              "proxy_subscription_id": meta["id"]},
    )

    forced = api_client.delete(f"/api/proxy/subscriptions/{meta['id']}?force=true")
    assert forced.status_code == 200
    assert forced.json()["unbound"] == 1
    assert api_client.get(f"/api/profiles/{created['id']}").json()["proxy_subscription_id"] is None
    subs = api_client.get("/api/proxy/subscriptions").json()
    assert meta["id"] not in [s["id"] for s in subs]

    response = api_client.delete("/api/proxy/subscriptions/deadbeef123456")
    assert response.status_code == 404


class SpeedTestManager(FakeProxyManager):
    def __init__(self):
        self.calls = []

    def test_nodes(self, nodes, url=None, timeout_ms=5000, workers=16):
        self.calls.append([n["name"] for n in nodes])
        return [
            {
                "node": n["name"],
                "delay_ms": 12.3 if n["name"] == "快节点" else None,
                "error": None if n["name"] == "快节点" else "timeout",
            }
            for n in nodes
        ]


def _speedtest_client(tmp_path):
    store = ProfileStore(tmp_path, auto_init=True)
    manager = SpeedTestManager()
    api_client = TestClient(
        create_app(store, FakeSessions(), api_token="test-token", proxy_manager=manager)
    )
    api_client.headers.update({"Authorization": "Bearer test-token"})
    return api_client, manager


def test_proxy_nodes_test_batch(tmp_path):
    api_client, manager = _speedtest_client(tmp_path)
    source = """
proxies:
  - {name: 快节点, type: vless, server: 1.2.3.4, port: 443}
  - {name: 慢节点, type: vless, server: 5.6.7.8, port: 443}
"""
    meta = api_client.post(
        "/api/proxy/subscriptions/import", json={"source": source}
    ).json()
    response = api_client.post(
        "/api/proxy/nodes/test-batch",
        json={
            "subscription_id": meta["id"],
            "nodes": ["快节点", "慢节点", "不存在的节点"],
        },
    )
    assert response.status_code == 200
    results = {r["node"]: r for r in response.json()["results"]}
    assert results["快节点"]["latency_ms"] == 12.3
    assert results["快节点"]["error"] is None
    assert results["慢节点"]["latency_ms"] is None
    assert results["慢节点"]["error"] == "timeout"
    assert "不存在的节点" not in results
    assert manager.calls == [["快节点", "慢节点"]]


def test_proxy_node_test_single(tmp_path):
    api_client, _ = _speedtest_client(tmp_path)
    source = """
proxies:
  - {name: 快节点, type: vless, server: 1.2.3.4, port: 443}
"""
    meta = api_client.post(
        "/api/proxy/subscriptions/import", json={"source": source}
    ).json()
    response = api_client.post(
        "/api/proxy/nodes/test",
        json={"subscription_id": meta["id"], "node": "快节点"},
    )
    assert response.status_code == 200
    assert response.json() == {"node": "快节点", "latency_ms": 12.3}

    response = api_client.post(
        "/api/proxy/nodes/test",
        json={"subscription_id": meta["id"], "node": "慢节点"},
    )
    assert response.status_code == 404


def test_proxy_nodes_test_batch_requires_list(client):
    api_client, _, _ = client
    response = api_client.post(
        "/api/proxy/nodes/test-batch", json={"subscription_id": "x", "nodes": []}
    )
    assert response.status_code == 400


def test_backup_export_import_roundtrip(client):
    api_client, store, _ = client
    resp = api_client.post("/api/backup/export", json={"passphrase": "test-passphrase-123"})
    assert resp.status_code == 200
    data = resp.json()
    assert Path(data["path"]).exists()
    assert data["profiles"]

    # 同库恢复（multipart 上传）：已有档案默认跳过
    archive_bytes = Path(data["path"]).read_bytes()

    def _import(passphrase):
        return api_client.post(
            "/api/backup/import",
            files={"file": ("backup.zip", archive_bytes, "application/zip")},
            data={"passphrase": passphrase},
        )

    resp = _import("test-passphrase-123")
    assert resp.status_code == 200
    assert resp.json()["skipped_existing"]

    # 口令过短 / 口令错误
    assert (
        api_client.post("/api/backup/export", json={"passphrase": "x"}).status_code == 400
    )
    assert _import("wrong-passphrase-999").status_code == 400


def test_backup_export_skips_running_profile(client):
    api_client, store, sessions = client
    profile = store.create_profile(_draft("运行中"))
    sessions.launch(profile)
    resp = api_client.post("/api/backup/export", json={"passphrase": "test-passphrase-123"})
    data = resp.json()
    assert profile["id"] in data["skipped_running"]
    assert profile["id"] not in data["profiles"]


def test_kernels_endpoint(client, monkeypatch, tmp_path):
    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_text("exe", encoding="utf-8")
    monkeypatch.setenv("ZENCLOAK_CHROME_BINARY", str(fake_chrome))
    api_client, _, _ = client
    resp = api_client.get("/api/kernels")
    assert resp.status_code == 200
    kernels = resp.json()
    assert [k["id"] for k in kernels] == ["cloak", "camoufox", "chrome"]
    by_id = {k["id"]: k for k in kernels}
    assert by_id["cloak"]["available"] is True
    assert by_id["chrome"]["available"] is True


def test_legacy_chromium_kernel_migrates_to_chrome(client):
    api_client, store, _ = client
    draft = {**_draft("旧内核迁移"), "kernel": "chromium"}
    created = store.create_profile(draft)
    assert created["kernel"] == "chrome"


def test_cookie_export_returns_netcape_and_json(client):
    api_client, store, sessions = client
    profile = store.create_profile(_draft("Cookie 档案"))
    ns = api_client.get(f"/api/profiles/{profile['id']}/cookies?fmt=netscape")
    assert ns.status_code == 200
    assert ns.json()["format"] == "netscape"
    assert "Netscape HTTP Cookie File" in ns.json()["content"]

    js = api_client.get(f"/api/profiles/{profile['id']}/cookies?fmt=json")
    assert js.status_code == 200
    assert js.json()["content"].strip().startswith("[")


def test_cookie_export_rejects_an_unknown_format(client):
    api_client, store, _ = client
    profile = store.create_profile(_draft())
    response = api_client.get(f"/api/profiles/{profile['id']}/cookies?fmt=xml")
    assert response.status_code == 400


def test_cookie_import_writes_into_the_profile_jar(client):
    api_client, store, sessions = client
    profile = store.create_profile(_draft("导入目标"))
    body = {
        "content": "example.com\tTRUE\t/\tFALSE\t1893456000\tsid\tabc123\n"
    }
    response = api_client.post(f"/api/profiles/{profile['id']}/cookies", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["imported"] == 1

    # Read it back through the API, which exercises the same jar.
    exported = api_client.get(f"/api/profiles/{profile['id']}/cookies?fmt=json")
    assert exported.json()["count"] == 1
    import json as _json

    cookies = _json.loads(exported.json()["content"])
    assert cookies[0]["name"] == "sid"
    assert cookies[0]["value"] == "abc123"


def test_cookie_import_is_refused_while_the_profile_runs(client):
    """Chromium holds the jar open, so a running profile must be rejected."""
    api_client, store, sessions = client
    profile = store.create_profile(_draft("运行中"))
    sessions.sessions[profile["id"]] = {
        "profile_id": profile["id"],
        "status": "running",
        "started_at": None,
        "stopped_at": None,
        "error": None,
    }
    response = api_client.post(
        f"/api/profiles/{profile['id']}/cookies",
        json={"content": "a.com\tTRUE\t/\tFALSE\t0\tn\tv\n"},
    )
    assert response.status_code == 409
    assert "停止" in response.json()["detail"]


def test_cookie_import_rejects_empty_and_malformed_content(client):
    api_client, store, _ = client
    profile = store.create_profile(_draft())
    url = f"/api/profiles/{profile['id']}/cookies"

    assert api_client.post(url, json={"content": "   "}).status_code == 400
    assert api_client.post(url, json={"content": "not a cookie file"}).status_code == 400
    assert api_client.post(url, json={}).status_code == 400


def test_cookie_export_unknown_profile_is_404(client):
    api_client, _, _ = client
    assert api_client.get("/api/profiles/ffffffffffff/cookies").status_code == 404


def test_cookie_export_writes_files_and_reports_where(client):
    """The export must land on disk; the browser is not asked to save it.

    pywebview cancels downloads unless ALLOW_DOWNLOADS is set, and the default
    is off, so the Blob-based export produced no file at all.
    """
    from pathlib import Path

    api_client, store, _ = client
    profile = store.create_profile(_draft("导出档案"))
    api_client.post(
        f"/api/profiles/{profile['id']}/cookies",
        json={"content": "example.com\tTRUE\t/\tFALSE\t0\tsid\tabc\n"},
    )

    response = api_client.post(f"/api/profiles/{profile['id']}/cookies/export", json={})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["count"] == 1
    assert len(body["files"]) == 2, "应同时写出 cookies.txt 与 cookies.json"

    names = sorted(Path(f["path"]).name for f in body["files"])
    assert any(n.endswith(".txt") for n in names)
    assert any(n.endswith(".json") for n in names)
    for item in body["files"]:
        path = Path(item["path"])
        assert path.is_file()
        assert path.stat().st_size > 0


def test_cookie_export_of_an_empty_jar_is_404(client):
    api_client, store, _ = client
    profile = store.create_profile(_draft("空档案"))
    response = api_client.post(f"/api/profiles/{profile['id']}/cookies/export", json={})
    assert response.status_code == 404


def test_profile_export_writes_json(client):
    from pathlib import Path
    import json as _json

    api_client, store, _ = client
    profile = store.create_profile(_draft("导出我"))
    response = api_client.post(f"/api/profiles/{profile['id']}/export", json={})
    assert response.status_code == 200, response.text
    path = Path(response.json()["files"][0]["path"])
    assert path.is_file()
    saved = _json.loads(path.read_text(encoding="utf-8"))
    assert saved["name"] == "导出我"
    assert saved["id"] == profile["id"]


def test_exports_open_rejects_a_path_outside_the_export_dir(client):
    """A path from a request must not be able to launch an arbitrary file."""
    api_client, _, _ = client
    response = api_client.post(
        "/api/exports/open", json={"path": "C:\\Windows\\System32\\calc.exe"}
    )
    assert response.status_code == 400
    assert "导出目录" in response.json()["detail"]


def test_exports_open_accepts_the_export_directory_itself(client, monkeypatch):
    import zencloak.api as api_module

    api_client, store, _ = client
    opened = []
    monkeypatch.setattr(api_module.os, "startfile", lambda p: opened.append(p))
    response = api_client.post("/api/exports/open", json={"path": ""})
    assert response.status_code == 200
    assert opened and opened[0].endswith("exports")


def test_export_honours_the_profiles_export_dir(client, tmp_path):
    """The chosen folder must actually be used, not just stored."""
    from pathlib import Path

    api_client, store, _ = client
    custom = tmp_path / "自定义导出"
    profile = store.create_profile(_draft("有目录的档案"))
    store.update_profile(profile["id"], {"export_dir": str(custom)})

    api_client.post(
        f"/api/profiles/{profile['id']}/cookies",
        json={"content": "example.com\tTRUE\t/\tFALSE\t0\tsid\tabc\n"},
    )
    response = api_client.post(f"/api/profiles/{profile['id']}/cookies/export", json={})
    assert response.status_code == 200, response.text
    for item in response.json()["files"]:
        assert Path(item["path"]).parent == custom, "没有落到档案指定的导出目录"
    assert custom.is_dir()

    profile_export = api_client.post(f"/api/profiles/{profile['id']}/export", json={})
    assert Path(profile_export.json()["files"][0]["path"]).parent == custom


def test_export_dir_defaults_to_the_shared_exports_folder(client):
    from pathlib import Path

    api_client, store, _ = client
    profile = store.create_profile(_draft("默认目录"))
    response = api_client.post(f"/api/profiles/{profile['id']}/export", json={})
    assert Path(response.json()["files"][0]["path"]).parent == store.root / "exports"


def test_open_export_dir_falls_back_to_the_profiles_folder(client, monkeypatch):
    import zencloak.api as api_module

    api_client, store, _ = client
    custom = store.root / "自定义"
    profile = store.create_profile(_draft("打开目录"))
    store.update_profile(profile["id"], {"export_dir": str(custom)})

    opened = []
    monkeypatch.setattr(api_module.os, "startfile", lambda p: opened.append(p))
    response = api_client.post(
        f"/api/profiles/{profile['id']}/open-export-dir", json={"path": ""}
    )
    assert response.status_code == 200
    assert opened == [str(custom)]


def test_export_dir_rejects_a_relative_path_on_write(client):
    """Validation happens at the model, so a bad path cannot be stored at all."""
    from pydantic import ValidationError

    _, store, _ = client
    profile = store.create_profile(_draft("坏路径"))
    with pytest.raises(ValidationError):
        store.update_profile(profile["id"], {"export_dir": "relative/path"})


# ---------------------------------------------------------------------------
# Per-profile extension management
# ---------------------------------------------------------------------------


def _write_extension_dir(root: Path, name="Muse", version="2.0.65"):
    ext = root / name
    ext.mkdir(parents=True)
    (ext / "manifest.json").write_text(
        json.dumps({"manifest_version": 3, "name": name, "version": version}),
        encoding="utf-8",
    )
    return ext


def test_extension_import_list_delete_roundtrip(client, tmp_path):
    api_client, _, _ = client
    profile_id = api_client.get("/api/profiles").json()[0]["id"]

    listed = api_client.get(f"/api/profiles/{profile_id}/extensions")
    assert listed.status_code == 200
    assert listed.json() == {"extensions": []}

    src = _write_extension_dir(tmp_path)
    imported = api_client.post(
        f"/api/profiles/{profile_id}/extensions/import", json={"path": str(src)}
    )
    assert imported.status_code == 200
    body = imported.json()
    assert body["extension"]["name"] == "Muse"
    assert body["extension"]["version"] == "2.0.65"
    assert body["restart_required"] is False

    listed = api_client.get(f"/api/profiles/{profile_id}/extensions")
    assert [item["name"] for item in listed.json()["extensions"]] == ["Muse"]

    ext_id = body["extension"]["id"]
    deleted = api_client.delete(f"/api/profiles/{profile_id}/extensions/{ext_id}")
    assert deleted.status_code == 200
    assert deleted.json()["removed"] is True
    assert api_client.get(f"/api/profiles/{profile_id}/extensions").json() == {
        "extensions": []
    }


def test_extension_import_rejects_bad_source(client, tmp_path):
    api_client, _, _ = client
    profile_id = api_client.get("/api/profiles").json()[0]["id"]
    missing = api_client.post(
        f"/api/profiles/{profile_id}/extensions/import",
        json={"path": str(tmp_path / "nope")},
    )
    assert missing.status_code == 400
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    bad = api_client.post(
        f"/api/profiles/{profile_id}/extensions/import", json={"path": str(empty_dir)}
    )
    assert bad.status_code == 400


def test_extension_endpoints_require_existing_profile(client):
    api_client, _, _ = client
    response = api_client.get("/api/profiles/doesnotexist/extensions")
    assert response.status_code == 404


def test_rotate_proxy_and_traffic_endpoints(monkeypatch, tmp_path):
    import io
    import urllib.request
    from fastapi.testclient import TestClient
    from zencloak.api import create_app
    from zencloak.core.mihomo import ProxyManager
    from zencloak.core.profiles import ProfileStore

    store = ProfileStore(tmp_path)
    api_client = TestClient(
        create_app(store, FakeSessions(), api_token="test-token", proxy_manager=ProxyManager(tmp_path)),
        headers={"Authorization": "Bearer test-token"},
    )
    profile = store.create_profile(_draft("家宽测试"))

    # Missing rotation URL returns 400
    assert api_client.post(f"/api/profiles/{profile['id']}/rotate-proxy").status_code == 400

    # SSRF URL rejected at validation
    bad_save = api_client.put(
        f"/api/profiles/{profile['id']}",
        json={**profile, "proxy_rotation_url": "http://127.0.0.1:8080/rotate"},
    )
    assert bad_save.status_code == 400

    updated = api_client.put(
        f"/api/profiles/{profile['id']}",
        json={**profile, "proxy_rotation_url": "https://api.example.com/rotate?k=1"},
    )
    assert updated.status_code == 200

    class FakeResp(io.BytesIO):
        status = 200
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    class FakeOpener:
        def open(self, req, timeout=15):
            assert req.full_url == "https://api.example.com/rotate?k=1"
            return FakeResp(b'{"ip":"1.2.3.4"}')

    monkeypatch.setattr(urllib.request, "build_opener", lambda *a, **k: FakeOpener())
    rot = api_client.post(f"/api/profiles/{profile['id']}/rotate-proxy")
    assert rot.status_code == 200
    assert rot.json()["ok"] is True
    assert "1.2.3.4" in rot.json()["preview"]

    runtime_dir = tmp_path / "runtime" / profile["id"]
    runtime_dir.mkdir(parents=True)
    (runtime_dir / "mihomo.log").write_text(
        'time="2026-12-11T15:00:00Z" level=info msg="[TCP] 127.0.0.1:1 --> x.com:443 match Match using GLOBAL"\n',
        encoding="utf-8",
    )
    traffic = api_client.get(f"/api/sessions/{profile['id']}/proxy/traffic")
    assert traffic.status_code == 200
    assert traffic.json()["items"][0]["target"] == "x.com:443"


def test_favorite_locate_arrange_and_metrics_endpoints(client):
    api_client, store, sessions = client
    profile = store.create_profile(_draft("置顶测试"))
    assert profile["favorite"] is False

    updated = api_client.put(
        f"/api/profiles/{profile['id']}",
        json={**profile, "favorite": True},
    )
    assert updated.status_code == 200
    assert updated.json()["favorite"] is True

    # Locate requires running session
    assert api_client.post(f"/api/sessions/{profile['id']}/locate").status_code == 409

    sessions.launch(profile)
    assert api_client.post(f"/api/sessions/{profile['id']}/locate").json() == {"ok": True}
    arranged = api_client.post("/api/sessions/arrange", json={"mode": "split-grid"})
    assert arranged.status_code == 200
    assert arranged.json() == {"arranged": 1, "mode": "split-grid"}
    assert api_client.post("/api/sessions/arrange", json={"mode": "bad"}).status_code == 400

    metrics = api_client.get("/api/sessions/metrics")
    assert metrics.status_code == 200
    assert "metrics" in metrics.json()
