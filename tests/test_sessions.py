import threading
import time
from pathlib import Path
from queue import Queue
from types import SimpleNamespace

import pytest

from zencloak.core.fingerprint import default_profile_draft
from zencloak.core.sessions import SessionError, SessionManager


class FakePage:
    def __init__(self, url="about:blank"):
        self.url = url
        self.urls = []
        self.closed = False
        self.fail_on = None
        self.evaluate_result = {"webdriver": False}
        self.evaluate_error = None
        self.title_text = "测试页面"
        self.body_text = "页面正文内容"
        self.screenshots = []

    def goto(self, url, **_):
        if url == self.fail_on:
            raise RuntimeError("goto failed")
        self.url = url
        self.urls.append(url)

    def evaluate(self, script):
        if self.evaluate_error:
            raise self.evaluate_error
        return self.evaluate_result

    def title(self):
        return self.title_text

    def inner_text(self, selector, **_):
        return self.body_text

    def screenshot(self, path=None, **_):
        self.screenshots.append(path)
        if path:
            Path(path).write_bytes(b"png")

    def wait_for_timeout(self, ms):
        self.waited = getattr(self, "waited", []) + [ms]

    def bring_to_front(self):
        self.brought_to_front = getattr(self, "brought_to_front", 0) + 1

    @property
    def keyboard(self):
        page = self

        class _Keyboard:
            def press(self, key):
                page.actions = getattr(page, "actions", []) + [("key", key)]

        return _Keyboard()

    def locator(self, selector):
        page = self

        class _Locator:
            @property
            def first(self):
                return self

            def aria_snapshot(self):
                return getattr(page, "aria_snapshot_text", "- document:\n  - button \"登录\"")

            def click(self, **_):
                page.actions = getattr(page, "actions", []) + [("click", selector)]

            def fill(self, value, **_):
                page.actions = getattr(page, "actions", []) + [("fill", selector, value)]

            def press(self, key, **_):
                page.actions = getattr(page, "actions", []) + [("press", selector, key)]

            def wait_for(self, **_):
                page.actions = getattr(page, "actions", []) + [("wait", selector)]

        return _Locator()
        Path(path).write_bytes(b"png")

    def close(self):
        self.closed = True


class FakeCDP:
    def __init__(self, context, closes_fail=False):
        self.context = context
        self.closed = []
        self.closes_fail = closes_fail
        self.created = 0
        self._ids = {}

    def _id_for(self, page):
        return self._ids.setdefault(id(page), f"t{len(self._ids)}")

    def send(self, method, params=None):
        if method == "Target.getTargets":
            return {
                "targetInfos": [
                    {"type": "page", "url": page.url, "targetId": self._id_for(page)}
                    for page in self.context.pages
                ]
            }
        if method == "Target.closeTarget":
            if self.closes_fail:
                self.closed.append(params["targetId"])
                return {}
            target = next(
                page
                for page in self.context.pages
                if self._id_for(page) == params["targetId"]
            )
            target.close()
            self.context.pages.remove(target)
            self.closed.append(params["targetId"])
            return {}
        if method == "Target.createTarget":
            self.context.pages.append(FakePage(params["url"]))
            self.created += 1
            return {"targetId": "t-new"}
        raise AssertionError(method)


class FakeBrowser:
    def __init__(self, context=None):
        self.connected = True
        self.context = context

    def is_connected(self):
        return self.connected

    def new_browser_cdp_session(self):
        return FakeCDP(self.context)


class FakeContext:
    def __init__(self):
        self.browser = FakeBrowser(self)
        self.page = None
        self.pages = [FakePage("about:blank")]
        self.closed = False
        self.fail_on = None
        self.evaluate_error = None
        self.init_scripts = []

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def new_page(self):
        page = FakePage()
        page.fail_on = self.fail_on
        page.evaluate_error = self.evaluate_error
        self.pages.append(page)
        if self.page is None:
            self.page = page
        return page

    def close(self):
        self.closed = True
        self.browser.connected = False


def _profile(profile_id="aaaaaaaaaaaa", seed=12345, start_url=None):
    draft = default_profile_draft()
    draft.update(
        {
            "id": profile_id,
            "name": f"档案-{profile_id}",
            "seed": seed,
            "start_url": start_url,
        }
    )
    return draft


class FakeProxyManager:
    def __init__(self):
        self.started = []
        self.stopped = []

    def load_nodes(self, sub_id):
        return [{"name": "美国节点", "type": "vless", "server": "1.2.3.4", "port": 443}]

    def start(self, profile_id, nodes, node_name=None, cn_direct=True):
        self.started.append((profile_id, node_name, cn_direct))
        return SimpleNamespace(mixed_port=17891)

    def stop(self, profile_id):
        self.stopped.append(profile_id)


def _manager(tmp_path, launcher=None, contexts=None, proxy_manager=None):
    if contexts is None:
        contexts = []

    def default_launcher(**kwargs):
        context = FakeContext()
        contexts.append((kwargs, context))
        return context

    manager = SessionManager(
        data_root=tmp_path,
        launcher=launcher or default_launcher,
        proxy_manager=proxy_manager,
        window_fixup=lambda seed: None,
    )
    return manager, contexts


def _wait_status(manager, profile_id, target, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if manager.status(profile_id)["status"] == target:
            return
        time.sleep(0.02)
    raise AssertionError(f"status != {target}: {manager.status(profile_id)}")


def _wait_url(context, url, timeout=3):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if any(url in page.urls for page in context.pages):
            return
        time.sleep(0.02)
    raise AssertionError(f"url not opened: {url}")


def test_launch_reaches_running_and_uses_profile_data_dir(tmp_path):
    manager, contexts = _manager(tmp_path)
    info = manager.launch(_profile())
    assert info["status"] == "launching"
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert contexts[0][0]["user_data_dir"] == str(tmp_path / "aaaaaaaaaaaa")
    assert contexts[0][0]["downloads_path"] == str(
        tmp_path / "aaaaaaaaaaaa" / "Downloads"
    )
    assert contexts[0][0]["accept_downloads"] is True


def test_launch_passes_fingerprint_and_behavior_kwargs(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile.update({"humanize": True, "human_preset": "careful"})
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    kwargs = contexts[0][0]
    assert "--fingerprint=12345" in kwargs["args"]
    assert "--lang=zh-CN" in kwargs["args"]
    assert "--fingerprint-locale=zh-CN" in kwargs["args"]
    assert "Asia/Shanghai" in kwargs["timezone"]
    assert kwargs["humanize"] is True
    assert kwargs["human_preset"] == "careful"
    assert kwargs["headless"] is False


def test_launch_lang_follows_profile_locale(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["locale"] = "en-US"
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    kwargs = contexts[0][0]
    assert "--lang=en-US" in kwargs["args"]
    assert "--fingerprint-locale=en-US" in kwargs["args"]
    assert "locale" not in kwargs


def test_launch_re_enables_translate_feature(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    args = contexts[0][0]["args"]
    enable_flags = [a for a in args if a.startswith("--enable-features=")]
    assert len(enable_flags) == 1
    assert "Translate" in enable_flags[0].split("=", 1)[1].split(",")
    disable = next(
        arg for arg in args if arg.startswith("--disable-features=")
    )
    assert ",Translate" not in disable
    import cloakbrowser.browser as cloak_browser

    assert any(
        "--disable-features=" in arg and "Translate" in arg
        for arg in cloak_browser.IGNORE_DEFAULT_ARGS
    )


def test_launch_starts_mihomo_proxy_and_passes_server(tmp_path):
    proxy = FakeProxyManager()
    manager, contexts = _manager(tmp_path, proxy_manager=proxy)
    profile = _profile()
    profile.update(
        {
            "proxy_enabled": True,
            "proxy_mode": "mihomo",
            "proxy_subscription_id": "sub123",
            "proxy_node": "美国节点",
        }
    )
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert proxy.started == [("aaaaaaaaaaaa", "美国节点", True)]
    assert contexts[0][0]["proxy"] == {"server": "socks5://127.0.0.1:17891"}
    manager.stop("aaaaaaaaaaaa")
    _wait_status(manager, "aaaaaaaaaaaa", "stopped")
    assert proxy.stopped == ["aaaaaaaaaaaa"]


def test_launch_builds_proxy_dict(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["proxy"] = {
        "type": "http",
        "host": "proxy.example",
        "port": 8080,
        "username": "user",
        "password": "pass",
    }
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert contexts[0][0]["proxy"] == {
        "server": "http://proxy.example:8080",
        "username": "user",
        "password": "pass",
    }


def test_launch_reuses_default_blank_page_for_start_url(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile(start_url="https://example.com"))
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert contexts[0][1].pages[0].urls == ["https://example.com"]
    assert contexts[0][1].pages[0].closed is False


def test_launch_keeps_single_blank_page_when_no_start_url(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert contexts[0][1].pages[0].closed is False


def test_launch_loads_newtab_extension_when_start_url_set(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile(start_url="https://example.com/path?q=1"))
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    load_args = [a for a in contexts[0][0]["args"] if a.startswith("--load-extension=")]
    assert len(load_args) == 1
    assert load_args[0].endswith("newtab-v3")


def test_launch_always_loads_newtab_extension(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    load_args = [a for a in contexts[0][0]["args"] if a.startswith("--load-extension=")]
    assert len(load_args) == 1
    assert load_args[0].endswith("newtab-v3")


def test_launch_never_disables_user_extensions(tmp_path):
    # cloakbrowser's extension_paths kwarg also emits
    # --disable-extensions-except, and Playwright defaults carry
    # --disable-extensions; either flag kills extensions the user loads
    # via developer mode. ZenCloak must not let either through.
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert not any(
        a.startswith("--disable-extensions-except")
        for a in contexts[0][0]["args"]
    )
    assert "--disable-extensions" not in contexts[0][0]["args"]


def test_open_url_after_running_opens_new_page(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    result = manager.open_url("aaaaaaaaaaaa", "https://detect.example")
    _wait_url(contexts[0][1], "https://detect.example")
    assert result["opened"] is True


def test_open_url_reports_failure_when_goto_fails(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    contexts[0][1].fail_on = "https://broken.example"
    result = manager.open_url("aaaaaaaaaaaa", "https://broken.example")
    assert result["opened"] is False


def test_sweep_replaces_broken_new_tabs(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    context = contexts[0][1]
    ntp = context.new_page()
    ntp.url = "chrome://new-tab-page-third-party/loading"
    cdp = FakeCDP(context)
    manager._sweep_new_tabs(cdp)
    assert ntp.closed is True
    assert any(p.url == "about:blank" for p in context.pages)


def test_open_url_when_stopped_raises(tmp_path):
    manager, _ = _manager(tmp_path)
    with pytest.raises(SessionError):
        manager.open_url("aaaaaaaaaaaa", "https://detect.example")


def test_second_launch_while_running_raises(tmp_path):
    manager, _ = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    with pytest.raises(SessionError):
        manager.launch(_profile())


def test_stop_reaches_stopped_and_closes_context(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    info = manager.stop("aaaaaaaaaaaa")
    assert info["status"] == "stopping"
    _wait_status(manager, "aaaaaaaaaaaa", "stopped")
    assert contexts[0][1].closed is True


def test_stop_all_closes_all_contexts_and_joins_threads(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile("aaaaaaaaaaaa"))
    manager.launch(_profile("bbbbbbbbbbbb"))
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    _wait_status(manager, "bbbbbbbbbbbb", "running")
    manager.stop_all()
    _wait_status(manager, "aaaaaaaaaaaa", "stopped")
    _wait_status(manager, "bbbbbbbbbbbb", "stopped")
    assert all(context.closed for _, context in contexts)
    with manager._lock:
        threads = [s["thread"] for s in manager._sessions.values() if s.get("thread")]
    assert all(not thread.is_alive() for thread in threads)


def test_stop_does_not_deadlock_on_a_session_that_is_not_running(tmp_path):
    """``stop()`` must not call ``status()`` while holding ``self._lock``.

    Both take the same ``threading.Lock``, which is not reentrant. The old
    body returned ``self.status(profile_id)`` from *inside* the ``with`` block
    for any session that was not launching or running, so the call re-entered
    the lock on the same thread and hung forever.

    The reach is wider than the stopped case: ``stop_all()`` walks every
    session, so a single non-running entry hung the whole teardown. The tray
    Exit and the ``/api/shutdown`` route both go through it, which is why
    quitting left the process alive with the window gone - reproduced live
    before the fix, where ``shutdown.log`` stopped after
    ``sessions.stop_all begin``.

    Existing tests only ever stopped *running* sessions, so they exercised the
    second ``return`` (outside the lock) and never this one.
    """
    manager, _ = _manager(tmp_path)
    # Seed a session in a state that takes the early-return branch.
    with manager._lock:
        manager._sessions["cccccccccccc"] = {
            "profile_id": "cccccccccccc",
            "status": "stopped",
            "started_at": None,
            "stopped_at": None,
            "error": None,
            "stop_event": threading.Event(),
            "urls": Queue(),
            "context": None,
            "thread": None,
            "cdp_port": None,
            "closer": None,
        }

    result: list = []

    def call_stop() -> None:
        manager.stop("cccccccccccc")
        result.append("returned")

    worker = threading.Thread(target=call_stop, daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "stop() 在非运行状态的会话上死锁了"
    assert result == ["returned"]


def test_stop_all_survives_a_mix_of_session_states(tmp_path):
    """A single non-running entry must not hang the whole stop_all pass."""
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile("aaaaaaaaaaaa"))
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    # An entry that is no longer running, which is what the live profile list
    # looks like after one profile has already been stopped.
    with manager._lock:
        manager._sessions["dddddddddddd"] = {
            "profile_id": "dddddddddddd",
            "status": "stopped",
            "started_at": None,
            "stopped_at": None,
            "error": None,
            "stop_event": threading.Event(),
            "urls": Queue(),
            "context": None,
            "thread": None,
            "cdp_port": None,
            "closer": None,
        }

    done: list = []
    worker = threading.Thread(
        target=lambda: (manager.stop_all(), done.append("returned")), daemon=True
    )
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "stop_all() 在混合状态下死锁了"
    assert done == ["returned"]
    _wait_status(manager, "aaaaaaaaaaaa", "stopped")
    assert contexts[0][1].closed is True


def test_launcher_error_records_error(tmp_path):
    def broken_launcher(**_):
        raise RuntimeError("boom")

    manager, _ = _manager(tmp_path, launcher=broken_launcher)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "error")
    assert "boom" in manager.status("aaaaaaaaaaaa")["error"]


def test_status_for_unknown_profile_is_stopped(tmp_path):
    manager, _ = _manager(tmp_path)
    assert manager.status("missing")["status"] == "stopped"


def test_run_probe_returns_signals_from_session_thread(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    signals = manager.run_probe("aaaaaaaaaaaa")
    assert signals == {"webdriver": False}
    probe_page = contexts[0][1].pages[-1]
    assert probe_page.closed is True


def test_run_probe_wraps_evaluate_failure(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    contexts[0][1].evaluate_error = RuntimeError("boom")
    with pytest.raises(SessionError, match="指纹探测失败"):
        manager.run_probe("aaaaaaaaaaaa")


def test_run_probe_requires_running_session(tmp_path):
    manager, _ = _manager(tmp_path)
    with pytest.raises(SessionError, match="档案未运行"):
        manager.run_probe("aaaaaaaaaaaa")


def test_run_page_op_list_read_screenshot(tmp_path):
    manager, _ = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    pages = manager.run_page_op("aaaaaaaaaaaa", "list")
    assert len(pages) == 1
    assert pages[0]["index"] == 0
    assert pages[0]["title"] == "测试页面"

    content = manager.run_page_op("aaaaaaaaaaaa", "read", index=0)
    assert content["url"] == "about:blank"
    assert content["title"] == "测试页面"
    assert content["text"] == "页面正文内容"

    trimmed = manager.run_page_op("aaaaaaaaaaaa", "read", index=0, max_chars=2)
    assert trimmed["text"] == "页面"

    shot_path = tmp_path / "shot.png"
    result = manager.run_page_op("aaaaaaaaaaaa", "screenshot", index=0, path=str(shot_path))
    assert result["path"] == str(shot_path)
    assert shot_path.read_bytes() == b"png"


def test_run_page_op_snapshot_and_act(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    snap = manager.run_page_op("aaaaaaaaaaaa", "snapshot", index=0)
    assert "button" in snap["snapshot"]

    acted = manager.run_page_op(
        "aaaaaaaaaaaa",
        "act",
        index=0,
        steps=[
            {"action": "goto", "url": "https://example.com"},
            {"action": "fill", "selector": "#email", "value": "a@b.com"},
            {"action": "click", "selector": "button"},
            {"action": "wait", "ms": 200},
        ],
    )
    assert acted["url"] == "https://example.com"
    assert acted["completed"] == 4
    assert "button" in acted["snapshot"]
    page = contexts[0][1].pages[0]
    assert page.actions == [("fill", "#email", "a@b.com"), ("click", "button")]
    assert page.waited == [200]

    with pytest.raises(SessionError, match="未知页面动作"):
        manager.run_page_op(
            "aaaaaaaaaaaa", "act", index=0, steps=[{"action": "invalid"}]
        )


def test_open_url_background_restores_focus_and_returns_page_index(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    first_page = contexts[0][1].pages[0]

    res = manager.open_url("aaaaaaaaaaaa", "https://example.com", background=True)
    assert res["opened"] is True
    assert res["page_index"] == 1
    assert getattr(first_page, "brought_to_front", 0) == 1


def test_run_page_op_rejects_unknown_op_and_bad_index(tmp_path):
    manager, _ = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    with pytest.raises(SessionError, match="未知页面操作"):
        manager.run_page_op("aaaaaaaaaaaa", "delete")
    with pytest.raises(SessionError, match="页面不存在"):
        manager.run_page_op("aaaaaaaaaaaa", "read", index=99)


def test_run_page_op_requires_running_session(tmp_path):
    manager, _ = _manager(tmp_path)
    with pytest.raises(SessionError, match="档案未运行"):
        manager.run_page_op("aaaaaaaaaaaa", "list")


def test_launch_without_proxy_forces_direct_connection(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    kwargs = contexts[0][0]
    assert "--no-proxy-server" in kwargs["args"]
    assert "proxy" not in kwargs


def test_launch_with_mihomo_proxy_does_not_force_direct(tmp_path):
    proxy = FakeProxyManager()
    manager, contexts = _manager(tmp_path, proxy_manager=proxy)
    profile = _profile()
    profile.update(
        {
            "proxy_enabled": True,
            "proxy_mode": "mihomo",
            "proxy_subscription_id": "sub123",
            "proxy_node": "美国节点",
        }
    )
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    kwargs = contexts[0][0]
    assert "--no-proxy-server" not in kwargs["args"]
    assert kwargs["proxy"] == {"server": "socks5://127.0.0.1:17891"}


def test_launch_with_manual_proxy_does_not_force_direct(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["proxy"] = {
        "type": "http",
        "host": "proxy.example",
        "port": 8080,
        "username": "",
        "password": "",
    }
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    kwargs = contexts[0][0]
    assert "--no-proxy-server" not in kwargs["args"]
    assert kwargs["proxy"]["server"] == "http://proxy.example:8080"


def test_is_broken_new_tab_covers_all_variants():
    from zencloak.core.sessions import SessionManager

    broken = SessionManager._is_broken_new_tab
    assert broken("chrome://new-tab-page-third-party/index.html")
    assert broken("chrome://new-tab-page/")
    assert broken("chrome://newtab")
    assert not broken("chrome-extension://abcdef/newtab.html")  # 扩展空白页是正常形态
    assert not broken("about:blank")
    assert not broken("https://www.google.com/")
    assert not broken("https://example.com/docs/newtab.html")


def test_sweep_covers_plain_ntp_and_extension_variants(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    context = contexts[0][1]
    ntp = context.new_page()
    ntp.url = "chrome://new-tab-page/"
    ext_page = context.new_page()
    ext_page.url = "chrome-extension://abc/newtab.html"
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("zencloak.core.sessions.time.sleep", lambda s: None)
    manager._sweep_new_tabs(FakeCDP(context))
    monkeypatch.undo()
    assert ntp.closed is True
    assert ext_page.closed is False  # 扩展空白页不受影响


def test_sweep_does_not_multiply_when_closes_are_ignored(tmp_path):
    """Crash-restore mode ignores closeTarget; sweep must not then create."""
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    context = contexts[0][1]
    for url in ("chrome://new-tab-page/", "chrome://new-tab-page-third-party/"):
        page = context.new_page()
        page.url = url
    cdp = FakeCDP(context, closes_fail=True)
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("zencloak.core.sessions.time.sleep", lambda s: None)
    for _ in range(5):
        manager._sweep_new_tabs(cdp)
    monkeypatch.undo()
    assert len(context.pages) == 3  # 无增殖（原 1 空白 + 2 NTP 原样保留）
    assert cdp.created == 0  # 一次都没补建


def test_launch_cdp_attach_exposes_endpoint(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["cdp_attach"] = True
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    args = contexts[0][0]["args"]
    port_arg = next(arg for arg in args if arg.startswith("--remote-debugging-port="))
    port = port_arg.split("=")[1]
    assert port.isdigit()
    status = manager.status("aaaaaaaaaaaa")
    assert status["cdp_endpoint"] == f"http://127.0.0.1:{port}"


def test_launch_without_cdp_attach_has_no_debug_port(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    args = contexts[0][0]["args"]
    assert not any(arg.startswith("--remote-debugging-port=") for arg in args)
    assert manager.status("aaaaaaaaaaaa")["cdp_endpoint"] is None


def test_launch_registers_voices_init_script_by_default(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["locale"] = "zh-HK"
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    ctx = contexts[0][1]
    assert any("Microsoft Tracy" in s for s in ctx.init_scripts)


def test_launch_skips_voices_init_script_when_disabled(tmp_path):
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["spoof_voices"] = False
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    ctx = contexts[0][1]
    assert ctx.init_scripts == []


def test_disable_features_includes_native_occlusion(tmp_path):
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    args = contexts[0][0]["args"]
    disable = next(arg for arg in args if arg.startswith("--disable-features="))
    assert "CalculateNativeWinOcclusion" in disable
    assert ",Translate" not in disable


def test_kernel_chrome_routes_to_extra_adapter(tmp_path, monkeypatch):
    import zencloak.core.sessions as sessions_mod

    calls = []
    closer_calls = []
    fake_ctx = FakeContext()

    def fake_launch(kernel, profile, data_root, proxy_server, cdp_port, ext_dir=None):
        calls.append((kernel, ext_dir))
        return fake_ctx, lambda: closer_calls.append(kernel)

    monkeypatch.setattr(sessions_mod, "launch_extra_kernel", fake_launch)
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["kernel"] = "chrome"
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert calls == [("chrome", manager._extension_dir(profile))]
    # cloak 的注入 launcher 不应被使用
    assert contexts == []
    manager.stop("aaaaaaaaaaaa")
    _wait_status(manager, "aaaaaaaaaaaa", "stopped")
    assert closer_calls == ["chrome"]


def test_kernel_camoufox_skips_extension_dir(tmp_path, monkeypatch):
    import zencloak.core.sessions as sessions_mod

    calls = []
    fake_ctx = FakeContext()

    def fake_launch(kernel, profile, data_root, proxy_server, cdp_port, ext_dir=None):
        calls.append((kernel, ext_dir))
        return fake_ctx, lambda: None

    monkeypatch.setattr(sessions_mod, "launch_extra_kernel", fake_launch)
    manager, _ = _manager(tmp_path)
    profile = _profile()
    profile["kernel"] = "camoufox"
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert calls == [("camoufox", None)]


def test_kernel_camoufox_missing_surfaces_install_hint(tmp_path, monkeypatch):
    import zencloak.core.sessions as sessions_mod

    def raise_missing(*_a, **_k):
        raise RuntimeError('Camoufox 未安装：pip install "zencloak[camoufox]" 后执行 python -m camoufox fetch')

    monkeypatch.setattr(sessions_mod, "launch_extra_kernel", raise_missing)
    manager, _ = _manager(tmp_path)
    profile = _profile()
    profile["kernel"] = "camoufox"
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "error")
    assert "Camoufox 未安装" in manager.status("aaaaaaaaaaaa")["error"]


def test_auto_timezone_adopts_the_egress_timezone(tmp_path, monkeypatch):
    """With the option on, the session runs on the IP's timezone.

    The stored profile keeps what the user set: only the session's copy is
    changed, so a later launch without the option reverts to the saved value.
    """
    import zencloak.core.sessions as sessions_mod

    monkeypatch.setattr(
        sessions_mod,
        "lookup_ip_geo",
        lambda url=None, timeout=10.0, **_: {"timezone": "America/Los_Angeles"},
    )
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["auto_timezone"] = True
    assert profile["timezone"] != "America/Los_Angeles"

    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    launched_kwargs = contexts[0][0]
    assert launched_kwargs["timezone"] == "America/Los_Angeles"
    # The profile the caller passed is untouched.
    assert profile["timezone"] != "America/Los_Angeles"
    manager.stop_all()


def test_auto_timezone_off_keeps_the_stored_timezone(tmp_path, monkeypatch):
    import zencloak.core.sessions as sessions_mod

    called = []
    monkeypatch.setattr(
        sessions_mod,
        "lookup_ip_geo",
        lambda url=None, timeout=10.0, **_: called.append(url) or {"timezone": "UTC"},
    )
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["auto_timezone"] = False

    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    assert contexts[0][0]["timezone"] == profile["timezone"]
    assert not called, "未开启时不应发起出口 IP 查询"
    manager.stop_all()


def test_auto_timezone_survives_a_failed_lookup(tmp_path, monkeypatch):
    """A geo lookup that fails must not stop the profile from launching."""
    import zencloak.core.sessions as sessions_mod

    def boom(*_a, **_k):
        raise sessions_mod.ConsistencyError("network down")

    monkeypatch.setattr(sessions_mod, "lookup_ip_geo", boom)
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["auto_timezone"] = True

    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    assert contexts[0][0]["timezone"] == profile["timezone"]
    manager.stop_all()


def test_auto_timezone_ignores_a_lookup_without_a_timezone(tmp_path, monkeypatch):
    import zencloak.core.sessions as sessions_mod

    monkeypatch.setattr(
        sessions_mod, "lookup_ip_geo", lambda url=None, timeout=10.0, **_: {"ip": "1.2.3.4"}
    )
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["auto_timezone"] = True

    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert contexts[0][0]["timezone"] == profile["timezone"]
    manager.stop_all()


def test_auto_timezone_uses_the_manual_proxy_url(tmp_path, monkeypatch):
    """The lookup must leave by the same route the browser will."""
    import zencloak.core.sessions as sessions_mod

    seen = []
    monkeypatch.setattr(
        sessions_mod,
        "lookup_ip_geo",
        lambda url=None, timeout=10.0, **_: seen.append(url) or {"timezone": "Asia/Tokyo"},
    )
    manager, contexts = _manager(tmp_path)
    profile = _profile()
    profile["auto_timezone"] = True
    profile["proxy_enabled"] = True
    profile["proxy_mode"] = "manual"
    profile["proxy"] = {
        "type": "socks5", "host": "10.0.0.1", "port": 1080,
        "username": "", "password": "",
    }

    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    assert seen == ["socks5://10.0.0.1:1080"]
    assert contexts[0][0]["timezone"] == "Asia/Tokyo"
    manager.stop_all()


def test_launch_loads_user_extensions(tmp_path):
    manager, contexts = _manager(tmp_path)
    user_ext = tmp_path / "aaaaaaaaaaaa" / "extensions" / "user-foo"
    user_ext.mkdir(parents=True)
    (user_ext / "manifest.json").write_text("{}", encoding="utf-8")
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    load_args = [a for a in contexts[0][0]["args"] if a.startswith("--load-extension=")]
    assert len(load_args) == 1
    assert "newtab-v3" in load_args[0]
    assert "user-foo" in load_args[0]


def test_launch_maximizes_into_real_work_area(tmp_path):
    # The screen fingerprint (e.g. 1080 tall) is taller than the real work
    # area (screen minus taskbar); without --start-maximized the persisted
    # window placement hides the page bottom behind the Windows taskbar.
    manager, contexts = _manager(tmp_path)
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert "--start-maximized" in contexts[0][0]["args"]


def test_launch_remaximizes_profile_window(tmp_path):
    # Stale persisted placement hides the page bottom behind the taskbar;
    # after launch the window must be re-maximized into the real work area.
    import threading

    calls = []
    done = threading.Event()

    def fake_fixup(seed):
        calls.append(seed)
        done.set()

    manager, contexts = _manager(tmp_path)
    manager._window_fixup = fake_fixup
    manager.launch(_profile())
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    assert done.wait(timeout=2), "window fixup was not invoked"
    assert calls == [12345]
    # 别泄漏空转的会话线程（会抢 GIL，影响后续测试）
    manager.stop_all()


def test_maximize_gives_up_when_window_never_appears(monkeypatch):
    from types import SimpleNamespace
    from zencloak.core import window

    monkeypatch.setattr(
        window.subprocess, "run",
        lambda *a, **kw: SimpleNamespace(stdout=""),
    )
    monkeypatch.setattr(window.time, "sleep", lambda _: None)
    assert window.maximize_profile_window(12345, timeout=0.05) is False


def test_maximize_stops_at_first_window_handle(monkeypatch):
    from types import SimpleNamespace
    from zencloak.core import window

    calls = []
    monkeypatch.setattr(
        window.subprocess, "run",
        lambda *a, **kw: calls.append(kw.get("timeout")) or
        SimpleNamespace(stdout="60099486"),
    )
    monkeypatch.setattr(window.time, "sleep", lambda _: None)
    assert window.maximize_profile_window(12345, timeout=5) is True
    assert len(calls) == 1


def test_launch_writes_native_prefs_and_fail_closed_proxy_args(tmp_path):
    import json

    proxy = FakeProxyManager()
    manager, contexts = _manager(tmp_path, proxy_manager=proxy)
    profile = {
        **_profile(),
        "name": "美区主号",
        "locale": "en-US",
        "proxy_enabled": True,
        "proxy_mode": "mihomo",
        "proxy_subscription_id": "sub123",
    }
    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")

    kwargs = contexts[0][0]
    assert "--accept-lang=en-US,en" in kwargs["args"]
    assert "--disable-quic" in kwargs["args"]
    assert "--renderer-process-limit=4" in kwargs["args"]
    assert any(
        a.startswith("--enable-features=Translate,HighEfficiencyModeAvailable,MemorySaverModeAvailable")
        for a in kwargs["args"]
    )

    prefs_path = tmp_path / "aaaaaaaaaaaa" / "Default" / "Preferences"
    prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
    assert prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert prefs["webrtc"]["multiple_routes_enabled"] is False
    assert prefs["profile"]["name"] == "美区主号"
    manager.stop_all()


def test_stop_with_clear_cache_removes_cache_but_keeps_cookies(tmp_path):
    manager, _ = _manager(tmp_path)
    profile = _profile()
    profile_dir = tmp_path / "aaaaaaaaaaaa"
    cache_dir = profile_dir / "Default" / "Cache"
    cache_dir.mkdir(parents=True)
    (cache_dir / "f_00001").write_text("junk", encoding="utf-8")
    cookies = profile_dir / "Default" / "Cookies"
    cookies.write_text("session-cookie", encoding="utf-8")

    manager.launch(profile)
    _wait_status(manager, "aaaaaaaaaaaa", "running")
    manager.stop("aaaaaaaaaaaa", clear_cache=True)
    _wait_status(manager, "aaaaaaaaaaaa", "stopped")

    assert not cache_dir.exists()
    assert cookies.read_text(encoding="utf-8") == "session-cookie"
