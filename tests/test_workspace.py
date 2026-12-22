from pathlib import Path

import pytest

from zencloak.core.workspace import (
    DEFAULT_WORKSPACE_APPS,
    HostGeometry,
    SlotSpec,
    WorkspaceManager,
    WorkspaceStore,
    compute_physical_rect,
)


class FakeWindowBackend:
    """In-memory stand-in for Win32WindowBackend so layout logic tests fast."""

    def __init__(self, host_hwnd: int = 1000) -> None:
        self.host_hwnd = host_hwnd
        self.geom = HostGeometry(
            client_x=100,
            client_y=50,
            client_w=1200,
            client_h=800,
            dpi_scale=1.25,
            visible=True,
            iconic=False,
        )
        self.profile_hwnds: dict[str, int] = {}
        self.alive: set[int] = {host_hwnd}
        self.docked_calls: list[tuple[int, int, int, int, int, int]] = []
        self.hidden_hwnds: list[int] = []
        self.detached_hwnds: list[int] = []
        self.released_hwnds: list[int] = []
        self.closed = False

    def add_profile_window(self, profile_id: str, hwnd: int) -> None:
        self.profile_hwnds[profile_id] = hwnd
        self.alive.add(hwnd)

    def is_window(self, hwnd: int | None) -> bool:
        return bool(hwnd and hwnd in self.alive)

    def find_host_hwnd(self, title: str = "ZenCloak") -> int | None:
        return self.host_hwnd if self.host_hwnd in self.alive else None

    def get_host_geometry(self, host_hwnd: int) -> HostGeometry | None:
        if host_hwnd != self.host_hwnd or host_hwnd not in self.alive:
            return None
        return self.geom

    def find_profile_hwnd(
        self,
        profile_id: str,
        data_root: Path,
        known_hwnd: int | None = None,
    ) -> int | None:
        if known_hwnd and known_hwnd in self.alive:
            return known_hwnd
        hwnd = self.profile_hwnds.get(profile_id)
        return hwnd if hwnd in self.alive else None

    def dock_window(
        self,
        hwnd: int,
        host_hwnd: int,
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> bool:
        if hwnd not in self.alive:
            return False
        self.docked_calls.append((hwnd, host_hwnd, left, top, width, height))
        return True

    def hide_window(self, hwnd: int) -> None:
        if hwnd in self.alive:
            self.hidden_hwnds.append(hwnd)

    def detach_window(self, hwnd: int) -> bool:
        if hwnd not in self.alive:
            return False
        self.detached_hwnds.append(hwnd)
        return True

    def release_window(self, hwnd: int) -> None:
        self.released_hwnds.append(hwnd)

    def close(self) -> None:
        self.closed = True


def test_workspace_store_defaults_and_persistence(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path)
    state = store.load()
    assert state["active_app_id"] == "muse"
    assert state["apps"][0]["url"] == "https://muse.ai/"
    assert len(state["apps"]) == len(DEFAULT_WORKSPACE_APPS)
    assert state["grid_mode"] == 2
    assert state["grid_slots"] == [None, None, None, None]

    updated = store.update_state(
        {
            "active_subtab": "grid",
            "grid_mode": 4,
            "grid_slots": ["aaaa1111bbbb", "cccc2222dddd"],
            "single_profile_id": "aaaa1111bbbb",
            "tag_filter": "muse",
        }
    )
    assert updated["active_subtab"] == "grid"
    assert updated["grid_mode"] == 4
    assert updated["grid_slots"] == ["aaaa1111bbbb", "cccc2222dddd", None, None]

    reloaded = WorkspaceStore(tmp_path).load()
    assert reloaded == updated


def test_workspace_store_add_and_delete_custom_app(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path)
    created = store.add_app("Perplexity", "perplexity.ai", icon="P", color="#0891b2")
    assert created["id"] == "perplexity"
    assert created["url"] == "https://perplexity.ai"
    assert created["builtin"] is False

    with pytest.raises(ValueError, match="内置应用不可删除"):
        store.delete_app("muse")

    store.update_state({"active_app_id": created["id"]})
    after_delete = store.delete_app(created["id"])
    assert all(a["id"] != created["id"] for a in after_delete["apps"])
    assert after_delete["active_app_id"] == "muse"


def test_compute_physical_rect_applies_dpi_and_client_origin() -> None:
    geom = HostGeometry(
        client_x=200,
        client_y=80,
        client_w=1600,
        client_h=1000,
        dpi_scale=1.5,
        visible=True,
        iconic=False,
    )
    slot = SlotSpec(profile_id="p1", x=300, y=60, width=600, height=500, dpr=1.0)
    assert compute_physical_rect(slot, geom) == (650, 170, 900, 750)


def test_workspace_manager_dock_hide_and_detach(tmp_path: Path) -> None:
    p1, p2 = "aaaa1111bbbb", "cccc2222dddd"
    backend = FakeWindowBackend()
    backend.add_profile_window(p1, 2001)
    backend.add_profile_window(p2, 2002)
    manager = WorkspaceManager(tmp_path, backend=backend, start_watcher=False)

    res = manager.sync_layout(
        [
            {"profile_id": p1, "x": 300, "y": 40, "width": 400, "height": 600},
            {"profile_id": p2, "x": 700, "y": 40, "width": 400, "height": 600},
        ],
        hidden=False,
    )
    assert res["hidden"] is False
    assert set(res["docked"]) == {p1, p2}
    assert res["pending"] == []
    assert len(backend.docked_calls) == 2
    assert backend.docked_calls[0] == (2001, 1000, 475, 100, 500, 750)

    # Switching to single profile hides the other docked window
    res2 = manager.sync_layout(
        [{"profile_id": p1, "x": 300, "y": 40, "width": 800, "height": 600}],
        hidden=False,
    )
    assert res2["docked"] == [p1]
    assert 2002 in backend.hidden_hwnds

    # Pausing/hiding hides all docked windows
    backend.hidden_hwnds.clear()
    res3 = manager.hide_all()
    assert res3["hidden"] is True
    assert set(backend.hidden_hwnds) == {2001, 2002}

    # Detaching restores the standalone window
    det = manager.detach(p1)
    assert det["detached"] is True
    assert backend.detached_hwnds == [2001]


def test_workspace_manager_hides_when_host_minimized(tmp_path: Path) -> None:
    p1 = "aaaa1111bbbb"
    backend = FakeWindowBackend()
    backend.add_profile_window(p1, 2001)
    manager = WorkspaceManager(tmp_path, backend=backend, start_watcher=False)

    manager.sync_layout(
        [{"profile_id": p1, "x": 100, "y": 50, "width": 500, "height": 500}],
        hidden=False,
    )
    backend.geom = HostGeometry(
        client_x=100,
        client_y=50,
        client_w=1200,
        client_h=800,
        dpi_scale=1.25,
        visible=True,
        iconic=True,
    )
    res = manager.sync_layout(
        [{"profile_id": p1, "x": 100, "y": 50, "width": 500, "height": 500}],
        hidden=False,
    )
    assert res["hidden"] is True
    assert 2001 in backend.hidden_hwnds


def test_workspace_manager_validation_and_release(tmp_path: Path) -> None:
    from zencloak.core.workspace import Win32WindowBackend

    # Non-12-hex IDs and NaN/Inf dimensions must be rejected safely.
    assert Win32WindowBackend._profile_browser_pids("chrome", tmp_path) == set()

    backend = FakeWindowBackend()
    p1 = "111122223333"
    backend.add_profile_window(p1, 4001)
    manager = WorkspaceManager(tmp_path, backend=backend, start_watcher=False)

    res = manager.sync_layout(
        [
            {"profile_id": "chrome", "x": 0, "y": 0, "width": 400, "height": 400},
            {"profile_id": p1, "x": float("nan"), "y": 0, "width": 400, "height": 400},
            {"profile_id": p1, "x": 10, "y": 20, "width": 500, "height": 500},
        ],
        hidden=False,
    )
    assert res["docked"] == [p1]

    manager.forget_profile(p1)
    assert backend.released_hwnds == [4001]

    manager.sync_layout(
        [{"profile_id": p1, "x": 10, "y": 20, "width": 500, "height": 500}],
        hidden=False,
    )
    manager.close()
    assert backend.released_hwnds == [4001, 4001]
    assert backend.closed is True


def test_workspace_store_validation_and_clear_refs(tmp_path: Path) -> None:
    store = WorkspaceStore(tmp_path)
    with pytest.raises(ValueError, match="grid_mode"):
        store.update_state({"grid_mode": "invalid"})
    with pytest.raises(ValueError, match="颜色"):
        store.add_app("BadColor", "https://example.com", color="red")
    with pytest.raises(ValueError, match="未知应用"):
        store.update_state({"active_app_id": "nope"})
    with pytest.raises(ValueError, match="未知子页签"):
        store.update_state({"active_subtab": "invalid"})
    with pytest.raises(ValueError, match="非法档案"):
        store.update_state({"single_profile_id": "chrome"})

    store.update_state(
        {"single_profile_id": "aaaa1111bbbb", "grid_slots": ["aaaa1111bbbb", "cccc2222dddd"]}
    )
    store.clear_profile_refs("aaaa1111bbbb")
    state = store.load()
    assert state["single_profile_id"] is None
    assert state["grid_slots"] == [None, "cccc2222dddd", None, None]


def test_workspace_api_routes(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from zencloak.api import create_app
    from zencloak.core.fingerprint import default_profile_draft
    from zencloak.core.profiles import ProfileStore
    from zencloak.core.sessions import SessionManager

    class _FakeBrowser:
        def is_connected(self) -> bool:
            return True

    class _FakePage:
        def __init__(self, url: str = "https://muse.ai/") -> None:
            self.url = url
            self.reloaded = 0

        def title(self) -> str:
            return "Muse"

        def goto(self, url: str, **kwargs) -> None:
            self.url = url

        def reload(self, **kwargs) -> None:
            self.reloaded += 1

    class _FakeContext:
        def __init__(self, app_url: str | None = None) -> None:
            self.browser = _FakeBrowser()
            self.pages = [_FakePage(app_url or "about:blank")]
            self.init_scripts: list[str] = []

        def add_init_script(self, script: str) -> None:
            self.init_scripts.append(script)

        def close(self) -> None:
            pass

    captured_kwargs: list[dict] = []

    def _fake_launcher(**kwargs):
        captured_kwargs.append(kwargs)
        app_arg = next(
            (a.split("=", 1)[1] for a in kwargs.get("args", []) if a.startswith("--app=")),
            None,
        )
        return _FakeContext(app_arg)

    store = ProfileStore(tmp_path, auto_init=True)
    profile = store.create_profile({**default_profile_draft(), "name": "Muse号1"})
    sessions = SessionManager(
        data_root=store.data_dir,
        launcher=_fake_launcher,
        window_fixup=lambda seed: True,
    )
    backend = FakeWindowBackend()
    backend.add_profile_window(profile["id"], 3001)
    ws_manager = WorkspaceManager(store.data_dir, backend=backend, start_watcher=False)

    app = create_app(store, sessions, workspace_manager=ws_manager)
    client = TestClient(app)

    try:
        # 1. State & custom apps
        r = client.get("/api/workspace/state")
        assert r.status_code == 200
        assert r.json()["active_app_id"] == "muse"

        r = client.post(
            "/api/workspace/apps",
            json={"name": "Notion AI", "url": "notion.so"},
        )
        assert r.status_code == 200
        custom_id = r.json()["app"]["id"]

        r = client.put(
            "/api/workspace/state",
            json={
                "active_subtab": "grid",
                "grid_mode": 4,
                "grid_slots": [profile["id"]],
            },
        )
        assert r.status_code == 200
        assert r.json()["grid_mode"] == 4
        assert r.json()["grid_slots"][0] == profile["id"]

        r = client.delete(f"/api/workspace/apps/{custom_id}")
        assert r.status_code == 200

        # Missing app returns 404; invalid layout / grid_mode return 400
        assert client.delete("/api/workspace/apps/does-not-exist").status_code == 404
        assert client.put("/api/workspace/state", json={"grid_mode": "bad"}).status_code == 400
        assert client.post("/api/workspace/layout", json={"slots": "bad"}).status_code == 400

        # 2. Open profile in workspace app mode with target slot rect
        r = client.post(
            "/api/workspace/open",
            json={
                "profile_id": profile["id"],
                "app_url": "https://muse.ai/",
                "slot": {"x": 280, "y": 56, "width": 700, "height": 680, "dpr": 1.25},
            },
        )
        assert r.status_code == 200
        assert r.json()["reused"] is False
        assert r.json()["app_url"] == "https://muse.ai/"

        # Wait briefly for fake launcher thread to enter running state
        import time

        deadline = time.time() + 3.0
        while time.time() < deadline:
            if sessions.status(profile["id"])["status"] == "running":
                break
            time.sleep(0.05)
        assert captured_kwargs, "launcher was not invoked"
        launch_kw = captured_kwargs[0]
        assert "--app=https://muse.ai/" in launch_kw.get("args", [])
        assert "--window-position=-32000,-32000" in launch_kw.get("args", [])
        assert any(a.startswith("--window-size=") for a in launch_kw.get("args", []))
        assert launch_kw.get("viewport") is None

        # 3. Reload & dock layout & hide & detach
        r = client.post(f"/api/workspace/profiles/{profile['id']}/reload")
        assert r.status_code == 200
        assert r.json()["ok"] is True

        r = client.post(
            "/api/workspace/layout",
            json={
                "hidden": False,
                "slots": [
                    {
                        "profile_id": profile["id"],
                        "x": 280,
                        "y": 56,
                        "width": 700,
                        "height": 680,
                    }
                ],
            },
        )
        assert r.status_code == 200
        assert r.json()["docked"] == [profile["id"]]

        r = client.post("/api/workspace/hide")
        assert r.status_code == 200
        assert r.json()["hidden"] is True

        r = client.post(f"/api/workspace/profiles/{profile['id']}/detach")
        assert r.status_code == 200
        assert r.json()["detached"] is True

        # 4. Quick proxy bind validation & happy path
        assert (
            client.post(
                f"/api/workspace/profiles/{profile['id']}/proxy-bind",
                json={"proxy_enabled": True, "proxy_mode": "mihomo", "proxy_subscription_id": None},
            ).status_code
            == 400
        )
        r = client.post(
            f"/api/workspace/profiles/{profile['id']}/proxy-bind",
            json={"proxy_enabled": True, "cn_direct": True},
        )
        assert r.status_code == 200
        assert r.json()["profile"]["proxy_enabled"] is True
        assert r.json()["restart_required"] is True
    finally:
        sessions.stop_all(wait=True)
        ws_manager.close()

