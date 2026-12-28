from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from zencloak.api import create_app
from zencloak.core.profiles import ProfileStore
from zencloak.core.updater import (
    UpdateChecker,
    is_allowed_release_url,
    is_newer_version,
)


class _DummySessions:
    def __init__(self, data_root: Path):
        self.data_root = data_root

    def status(self, profile_id=None):
        return [] if profile_id is None else {"profile_id": profile_id, "status": "stopped"}


def test_version_comparison_and_url_allowlist():
    assert is_newer_version("v0.11.0", "0.10.0") is True
    assert is_newer_version("0.10.1", "0.10.0") is True
    assert is_newer_version("0.10.0", "0.10.0") is False
    assert is_newer_version("0.9.9", "0.10.0") is False
    assert is_newer_version("0.11.0", "0.11.0-rc1") is True
    assert is_newer_version("0.11.0-rc1", "0.11.0") is False

    assert is_allowed_release_url("https://github.com/jiabirc6/ZenCloak/releases/tag/v0.11.0")
    assert not is_allowed_release_url("https://github.com/jiabirc6/ZenCloak/releases/../../attacker/repo")
    assert not is_allowed_release_url("https://objects.githubusercontent.com/anything")
    assert not is_allowed_release_url("https://evil.example.com/ZenCloak.exe")
    assert not is_allowed_release_url("file:///C:/Windows/System32/calc.exe")


def test_update_check_endpoint_caches_and_picks_dir_installer(tmp_path):
    calls = 0

    def fake_fetch(_url: str) -> dict:
        nonlocal calls
        calls += 1
        return {
            "tag_name": "v0.99.0",
            "name": "ZenCloak 0.99.0",
            "html_url": "https://github.com/jiabirc6/ZenCloak/releases/tag/v0.99.0",
            "published_at": "2026-12-28T00:00:00Z",
            "body": "## 更新内容\n- 新增应用内更新检测",
            "assets": [
                {
                    "name": "ZenCloak-Setup-0.99.0.exe",
                    "browser_download_url": "https://github.com/jiabirc6/ZenCloak/releases/download/v0.99.0/ZenCloak-Setup-0.99.0.exe",
                },
                {
                    "name": "ZenCloak-Setup-0.99.0-dir.exe",
                    "browser_download_url": "https://github.com/jiabirc6/ZenCloak/releases/download/v0.99.0/ZenCloak-Setup-0.99.0-dir.exe",
                },
            ],
        }

    store = ProfileStore(tmp_path, auto_init=True)
    checker = UpdateChecker(current_version="0.10.0", fetcher=fake_fetch)
    app = create_app(
        store,
        _DummySessions(store.data_dir),
        api_token="tok",
        update_checker=checker,
    )
    headers = {"Authorization": "Bearer tok"}

    with TestClient(app) as client:
        r1 = client.get("/api/update/check", headers=headers)
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["ok"] is True
        assert d1["has_update"] is True
        assert d1["latest_version"] == "0.99.0"
        assert d1["asset_name"] == "ZenCloak-Setup-0.99.0-dir.exe"
        assert "新增应用内更新检测" in d1["notes"]
        assert calls == 1

        # Cached second call
        r2 = client.get("/api/update/check", headers=headers)
        assert r2.status_code == 200
        assert calls == 1

        # Force refresh bypasses cache
        r3 = client.get("/api/update/check?force=true", headers=headers)
        assert r3.status_code == 200
        assert calls == 2

        # /api/update/open blocks non-official URLs
        bad = client.post(
            "/api/update/open",
            headers=headers,
            json={"url": "https://evil.example.com/payload.exe"},
        )
        assert bad.status_code == 400

        with patch("zencloak.api.webbrowser.open") as mock_open:
            ok = client.post(
                "/api/update/open",
                headers=headers,
                json={"url": d1["download_url"]},
            )
            assert ok.status_code == 200
            mock_open.assert_called_once_with(d1["download_url"])


def test_update_check_offline_error_returns_clean_payload_and_is_not_cached(tmp_path):
    calls = 0

    def failing_fetch(_url: str) -> dict:
        nonlocal calls
        calls += 1
        raise RuntimeError("network offline")

    store = ProfileStore(tmp_path, auto_init=True)
    checker = UpdateChecker(current_version="0.10.0", fetcher=failing_fetch)
    app = create_app(
        store,
        _DummySessions(store.data_dir),
        api_token="tok",
        update_checker=checker,
    )
    with TestClient(app) as client:
        r1 = client.get("/api/update/check", headers={"Authorization": "Bearer tok"})
        assert r1.status_code == 200
        data = r1.json()
        assert data["ok"] is False
        assert data["has_update"] is False
        assert "network offline" in (data["error"] or "")
        # Errors must not be cached for 30 min
        client.get("/api/update/check", headers={"Authorization": "Bearer tok"})
        assert calls == 2
