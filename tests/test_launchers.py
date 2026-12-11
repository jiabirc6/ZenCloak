from pathlib import Path

import pytest

from zencloak.core.launchers import (
    KERNELS,
    _chrome_kwargs,
    find_system_chrome,
    kernel_availability,
    launch_extra_kernel,
)


def test_kernel_availability_reports_three(monkeypatch, tmp_path):
    fake_chrome = tmp_path / "chrome.exe"
    fake_chrome.write_text("exe", encoding="utf-8")
    monkeypatch.setenv("ZENCLOAK_CHROME_BINARY", str(fake_chrome))

    avail = kernel_availability()
    assert set(avail) == {"cloak", "camoufox", "chrome"}
    assert avail["cloak"][0] is True
    assert avail["chrome"] == (True, None)
    # camoufox 未安装时给出安装指引
    ok, reason = avail["camoufox"]
    assert ok is (reason is None)
    if not ok:
        assert "pip install" in reason


def test_kernel_availability_reports_missing_chrome(monkeypatch):
    monkeypatch.setenv("ZENCLOAK_CHROME_BINARY", "")
    avail = kernel_availability()
    ok, reason = avail["chrome"]
    assert ok is False
    assert "Google Chrome" in reason


def test_find_system_chrome_respects_env_override(monkeypatch, tmp_path):
    missing = tmp_path / "missing.exe"
    monkeypatch.setenv("ZENCLOAK_CHROME_BINARY", str(missing))
    assert find_system_chrome() is None

    fake = tmp_path / "chrome.exe"
    fake.write_text("exe", encoding="utf-8")
    monkeypatch.setenv("ZENCLOAK_CHROME_BINARY", str(fake))
    assert find_system_chrome() == Path(fake)


def test_kernels_metadata_shape():
    assert [k["id"] for k in KERNELS] == ["cloak", "camoufox", "chrome"]
    assert all(k["label"] and k["stealth"] for k in KERNELS)


def _profile(**over):
    base = {
        "id": "aaaaaaaaaaaa",
        "locale": "zh-HK",
        "timezone": "Asia/Hong_Kong",
        "user_agent": None,
        "proxy": None,
    }
    base.update(over)
    return base


def test_chrome_kwargs_lang_cdp_extension_no_proxy_and_stealth_flags():
    kwargs = _chrome_kwargs(
        _profile(),
        "C:/data/aaaaaaaaaaaa",
        None,
        55555,
        "C:/ext/newtab-v3",
        executable_path="C:/Program Files/Google/Chrome/Application/chrome.exe",
    )
    assert kwargs["executable_path"] == "C:/Program Files/Google/Chrome/Application/chrome.exe"
    assert kwargs["ignore_default_args"] == ["--enable-automation", "--disable-extensions"]
    assert kwargs["no_viewport"] is True
    assert "--disable-blink-features=AutomationControlled" in kwargs["args"]
    assert "--lang=zh-HK" in kwargs["args"]
    assert "--accept-lang=zh-HK,zh" in kwargs["args"]
    assert "--renderer-process-limit=4" in kwargs["args"]
    assert "--remote-debugging-port=55555" in kwargs["args"]
    assert "--load-extension=C:/ext/newtab-v3" in kwargs["args"]
    assert "--no-proxy-server" in kwargs["args"]
    assert "--disable-quic" not in kwargs["args"]
    assert kwargs["user_data_dir"] == "C:/data/aaaaaaaaaaaa"
    assert kwargs["timezone_id"] == "Asia/Hong_Kong"
    assert kwargs["locale"] == "zh-HK"
    assert "proxy" not in kwargs


def test_chrome_kwargs_proxy_server_and_manual_proxy():
    kwargs = _chrome_kwargs(_profile(), "dir", "socks5://127.0.0.1:1080", None, None)
    assert kwargs["proxy"] == {"server": "socks5://127.0.0.1:1080"}
    assert "--no-proxy-server" not in kwargs["args"]
    assert "--disable-quic" in kwargs["args"]
    assert "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost" in kwargs["args"]
    manual = _chrome_kwargs(
        _profile(proxy={"type": "http", "host": "p.example", "port": 8080,
                        "username": "u", "password": "p"}),
        "dir", None, None, None,
    )
    assert manual["proxy"]["server"] == "http://p.example:8080"
    assert manual["proxy"]["username"] == "u"
    assert (
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost, EXCLUDE p.example"
        in manual["args"]
    )


def test_chrome_kwargs_user_agent():
    kwargs = _chrome_kwargs(_profile(user_agent="CustomUA/1.0"), "dir", None, None, None)
    assert "--user-agent=CustomUA/1.0" in kwargs["args"]


def test_unknown_kernel_raises():
    with pytest.raises(RuntimeError, match="未知内核"):
        launch_extra_kernel("netscape", _profile(), None, None, None)


@pytest.mark.parametrize(
    "bad_id",
    ["../../../escaped", "..\\..\\escaped", "not-hex-here", "", "ABCDEFABCDEF", None],
)
def test_profile_dir_rejects_traversal_ids(tmp_path, bad_id):
    """Adapters validate the profile ID themselves.

    SessionManager already validates, but a direct adapter call must not be a
    way around that check.
    """
    from zencloak.core.launchers import _profile_dir

    with pytest.raises(ValueError):
        _profile_dir(tmp_path, _profile(id=bad_id))


def test_profile_dir_accepts_valid_id_and_stays_inside(tmp_path):
    from zencloak.core.launchers import _profile_dir

    resolved = _profile_dir(tmp_path, _profile())
    assert resolved == (tmp_path / "aaaaaaaaaaaa").resolve()
    assert resolved.is_relative_to(tmp_path.resolve())


def test_launch_chrome_rejects_traversal_before_launch(tmp_path):
    """The guard runs before Playwright is imported, so nothing is spawned."""
    with pytest.raises(ValueError):
        launch_extra_kernel(
            "chrome", _profile(id="../../escaped"), tmp_path, None, None, None
        )


def test_launch_chrome_raises_clear_error_when_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("ZENCLOAK_CHROME_BINARY", "")
    with pytest.raises(RuntimeError, match="Google Chrome"):
        launch_extra_kernel("chrome", _profile(), tmp_path, None, None, None)