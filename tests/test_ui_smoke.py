import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
CREATE_NO_WINDOW = 0x08000000


@pytest.mark.skipif(not Path(CHROME).exists(), reason="Chrome not available")
def test_ui_node_dropdown_selects_and_saves():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    with tempfile.TemporaryDirectory(prefix="zencloak-node-") as data_dir:
        proc = subprocess.Popen(
            [
                sys.executable, "-u", "-m", "zencloak",
                "--headless-ui", "--data-dir", data_dir,
            ],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            url = api_token = None
            for _ in range(120):
                line = proc.stdout.readline()
                if not line:
                    break
                match = re.search(r"http://127\.0\.0\.1:\d+", line)
                if match and url is None:
                    url = match.group(0)
                token_match = re.search(r"API token: (\S+)", line)
                if token_match and api_token is None:
                    api_token = token_match.group(1)
                if url and api_token:
                    break
            assert url and api_token, "UI server did not start"

            headers = {"Authorization": f"Bearer {api_token}"}
            request = urllib.request.Request(
                url + "/api/profiles", headers={**headers, "Content-Type": "application/json"},
                data=json.dumps({"name": "节点测试"}).encode(), method="POST",
            )
            profile = json.loads(urllib.request.urlopen(request, timeout=5).read())
            source = """
proxies:
  - {name: 美国A, type: vless, server: 1.2.3.4, port: 443}
  - {name: 美国B, type: ss, server: 5.6.7.8, port: 8388}
"""
            request = urllib.request.Request(
                url + "/api/proxy/subscriptions/import", headers={**headers, "Content-Type": "application/json"},
                data=json.dumps({"source": source, "name": "测试订阅"}).encode(), method="POST",
            )
            sub = json.loads(urllib.request.urlopen(request, timeout=10).read())

            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=CHROME, headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.evaluate("localStorage.setItem('zencloak_api_token', %s)" % json.dumps(api_token))
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#profileList .profile-item", timeout=10000)
                page.locator("#profileList .profile-item", has_text="节点测试").click()
                page.wait_for_timeout(400)

                page.locator(".tab[data-tab='proxy']").click()
                page.locator("#proxyBuiltin").check()
                page.locator("#proxySubscription").select_option(sub["id"])
                page.wait_for_timeout(500)

                trigger = page.locator("#proxyNodeTrigger")
                assert "选择节点" in trigger.inner_text()
                trigger.click()
                rows = page.locator("#proxyNodeList .node-row")
                assert rows.count() == 2
                rows.nth(1).click()
                assert "美国B" in trigger.inner_text()

                page.locator("#saveBtn").click()
                page.wait_for_timeout(800)
                request = urllib.request.Request(
                    url + f"/api/profiles/{profile['id']}", headers=headers
                )
                saved = json.loads(urllib.request.urlopen(request, timeout=5).read())
                assert saved["proxy_node"] == "美国B"
                assert saved["proxy_subscription_id"] == sub["id"]
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.skipif(not Path(CHROME).exists(), reason="Chrome not available")
def test_sidebar_list_scrolls_and_keeps_footer_visible():
    """The profile list must scroll itself, not push the footer buttons away.

    Regression: ``.profile-list`` had neither ``flex:1`` nor ``overflow``, while
    ``.sidebar`` carried ``overflow-y:auto``. Past a certain profile count the
    list grew out of the panel, ``margin-top:auto`` on the footer had no slack
    left, and the footer buttons were drawn across the last rows. Measured with
    ten profiles at 1280x819 before the fix: the last row's box ran 586-641
    while the footer started at 603, so three rows crossed it.

    The regression: ``.profile-list`` had neither ``flex:1`` nor ``overflow``,
    while ``.sidebar`` carried ``overflow-y:auto``. Past a certain profile count
    the list grew out of the panel, ``margin-top:auto`` on the footer had no
    slack left, and the footer buttons were drawn across the last rows.

    Two tempting instruments were measured against the broken CSS and both were
    wrong, so neither is used here:

    * ``elementFromPoint`` over the footer band - false negative. The footer
      follows the list in the DOM, so it paints on top and wins the hit test
      even while three rows were drawn across it.
    * comparing each row's rect against the footer rect - false positive. With
      clipping on, rows scrolled out of view keep their layout boxes below the
      list, so the comparison still reports a crossing with the fix applied.

    What holds in both directions is the overflow contract itself: the list
    clips (``overflow-y:auto``) and takes the free space (``flex:1``), the
    sidebar does not scroll, the footer sits below the list's clipped edge and
    inside the viewport, and the list actually scrolls without moving it. Each
    of those was checked against the broken CSS and fails there.
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    with tempfile.TemporaryDirectory(prefix="zencloak-sidebar-") as data_dir:
        proc = subprocess.Popen(
            [
                sys.executable, "-u", "-m", "zencloak",
                "--headless-ui", "--data-dir", data_dir,
            ],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            url = api_token = None
            for _ in range(120):
                line = proc.stdout.readline()
                if not line:
                    break
                match = re.search(r"http://127\.0\.0\.1:\d+", line)
                if match and url is None:
                    url = match.group(0)
                token_match = re.search(r"API token: (\S+)", line)
                if token_match and api_token is None:
                    api_token = token_match.group(1)
                if url and api_token:
                    break
            assert url and api_token, "UI server did not start"

            headers = {"Authorization": f"Bearer {api_token}"}
            # A "Local" profile already exists; add enough to overflow the panel.
            for index in range(9):
                request = urllib.request.Request(
                    url + "/api/profiles",
                    headers={**headers, "Content-Type": "application/json"},
                    data=json.dumps({"name": f"overflow-{index:02d}"}).encode(),
                    method="POST",
                )
                urllib.request.urlopen(request, timeout=5).read()

            probe = """() => {
              const list = document.querySelector('.profile-list');
              const foot = document.querySelector('.sidebar-foot');
              const side = document.querySelector('.sidebar');
              const fb = foot.getBoundingClientRect();
              const lb = list.getBoundingClientRect();
              return {
                count: document.querySelectorAll('.profile-item').length,
                listOverflowY: getComputedStyle(list).overflowY,
                listFlexGrow: getComputedStyle(list).flexGrow,
                sidebarOverflowY: getComputedStyle(side).overflowY,
                listScrollH: list.scrollHeight,
                listClientH: list.clientHeight,
                listBottom: Math.round(lb.bottom),
                footTop: Math.round(fb.top),
                footBottom: Math.round(fb.bottom),
                scrollTop: Math.round(list.scrollTop),
                viewportH: window.innerHeight,
              };
            }"""

            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=CHROME, headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 819})
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.evaluate(
                    "localStorage.setItem('zencloak_api_token', %s)"
                    % json.dumps(api_token)
                )
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#profileList .profile-item", timeout=10000)
                page.wait_for_timeout(1000)

                box = page.evaluate(probe)

                # Guard: without enough rows overflowing, this proves nothing.
                assert box["count"] >= 10, f"not enough profiles: {box}"
                assert box["listScrollH"] > box["listClientH"], (
                    f"列表本应溢出: {box}"
                )

                # The list clips and takes the free space; the sidebar does not
                # scroll. On the broken CSS these read visible / 0 / auto.
                assert box["listOverflowY"] == "auto", box
                assert box["listFlexGrow"] == "1", box
                assert box["sidebarOverflowY"] == "hidden", box

                # Because the list clips, the footer starts below its bottom
                # edge and stays inside the viewport. On the broken CSS the
                # footer was pushed out and painted across the rows.
                assert box["footTop"] >= box["listBottom"], (
                    f"底部按钮与列表区域重叠: list bottom={box['listBottom']}, "
                    f"foot top={box['footTop']}"
                )
                assert box["footBottom"] <= box["viewportH"], box

                # Scrolling the list moves the rows but not the footer.
                before = box["footTop"]
                page.evaluate(
                    "() => { const l = document.querySelector('.profile-list');"
                    " l.scrollTop = l.scrollHeight; }"
                )
                page.wait_for_timeout(400)
                after = page.evaluate(probe)
                assert after["scrollTop"] > 0, "列表没有滚动"
                assert after["footTop"] == before, (
                    f"底部按钮跟着列表滚动了: {before} -> {after['footTop']}"
                )
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.skipif(not Path(CHROME).exists(), reason="Chrome not available")
def test_appearance_switches_between_light_and_dark():
    """The appearance picker drives data-theme, and the themes differ.

    Two palettes live in styles.css: the bare ``:root`` (dark) and
    ``:root[data-theme="light"]``. The picker stores one of three choices -
    light, dark, system - and "system" resolves here rather than in CSS, so
    only the two resolved values ever reach the DOM.
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    with tempfile.TemporaryDirectory(prefix="zencloak-theme-") as data_dir:
        proc = subprocess.Popen(
            [
                sys.executable, "-u", "-m", "zencloak",
                "--headless-ui", "--data-dir", data_dir,
            ],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            url = api_token = None
            for _ in range(120):
                line = proc.stdout.readline()
                if not line:
                    break
                match = re.search(r"http://127\.0\.0\.1:\d+", line)
                if match and url is None:
                    url = match.group(0)
                token_match = re.search(r"API token: (\S+)", line)
                if token_match and api_token is None:
                    api_token = token_match.group(1)
                if url and api_token:
                    break
            assert url and api_token, "UI server did not start"

            probe = """() => {
              const g = (sel, prop) => {
                const el = document.querySelector(sel);
                return el ? getComputedStyle(el)[prop] : null;
              };
              const lum = (rgb) => {
                const m = /rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/.exec(rgb || '');
                return m ? (0.299 * +m[1] + 0.587 * +m[2] + 0.114 * +m[3]) : null;
              };
              const bodyBg = getComputedStyle(document.body).backgroundColor;
              const bodyInk = getComputedStyle(document.body).color;
              return {
                theme: document.documentElement.dataset.theme,
                pref: document.documentElement.dataset.themePref,
                htmlClasses: document.documentElement.className,
                htmlAttrs: document.documentElement.getAttributeNames(),
                matched: document.querySelectorAll('[data-theme-choice]').length,
                cards: document.querySelectorAll('.theme-card').length,
                selected: [...document.querySelectorAll('.theme-card.selected')]
                            .map((c) => c.dataset.themeChoice),
                sidebarBg: g('.sidebar', 'backgroundColor'),
                sidebarInk: g('.sidebar', 'color'),
                bodyBg: bodyBg,
                bodyInk: bodyInk,
                bodyLum: lum(bodyBg),
                inkLum: lum(bodyInk),
                panelBg: g('.profile-form, .panel, .main', 'backgroundColor'),
                launchBg: g('#launchBtn', 'backgroundColor'),
                launchInk: g('#launchBtn', 'color'),
                saveBg: g('#saveBtn', 'backgroundColor'),
                saveInk: g('#saveBtn', 'color'),
                openBg: g('#openUrlBtn', 'backgroundColor'),
                openInk: g('#openUrlBtn', 'color'),
              };
            }"""

            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=CHROME, headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 819})
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.evaluate(
                    "localStorage.setItem('zencloak_api_token', %s)"
                    % json.dumps(api_token)
                )
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#profileList .profile-item", timeout=10000)

                # Light is the default for a profile that has never chosen.
                page.wait_for_timeout(800)
                state = page.evaluate(probe)
                assert state["theme"] == "light", state
                assert state["pref"] == "light", state

                # Regression: the choice is mirrored onto <html> as
                # data-theme-pref. While it was named data-theme-choice, the
                # bare [data-theme-choice] selector also matched <html>, which
                # then had "selected" and aria-checked applied to it.
                assert "theme-choice" not in state["htmlAttrs"], state
                assert "selected" not in state["htmlClasses"], state
                assert state["matched"] == state["cards"] == 3, state
                assert state["selected"] == ["light"], state

                # Switching through the picker changes the palette.
                page.locator("#settingsBtn").click()
                page.wait_for_timeout(300)
                page.locator(".theme-card[data-theme-choice='dark']").click()
                page.wait_for_timeout(500)
                dark = page.evaluate(probe)
                assert dark["theme"] == "dark", dark
                assert dark["pref"] == "dark", dark
                assert dark["selected"] == ["dark"], dark
                assert dark["sidebarBg"] != state["sidebarBg"], (
                    f"侧栏底色没变: {state['sidebarBg']} -> {dark['sidebarBg']}"
                )
                assert dark["sidebarInk"] != state["sidebarInk"], (
                    f"侧栏文字色没变: {state['sidebarInk']} -> {dark['sidebarInk']}"
                )

                # Dark must reach the whole window, not just the rail. The
                # first cut of this feature only swapped the sidebar, which
                # left a bright panel beside a dark rail - reported as
                # "选择深色的时候右边不能也变成深色的吗".
                assert dark["bodyLum"] < 60, (
                    f"深色主题主区不够暗: {dark['bodyBg']} (lum={dark['bodyLum']})"
                )
                assert dark["bodyLum"] < state["bodyLum"], (
                    f"深色主区没有变暗: {state['bodyBg']} -> {dark['bodyBg']}"
                )
                assert dark["inkLum"] > 150, (
                    f"深色主题正文不够亮: {dark['bodyInk']}"
                )
                assert state["inkLum"] < 120, (
                    f"浅色主题正文不够深: {state['bodyInk']}"
                )

                # The toolbar buttons follow too. Both primaries carry a tinted
                # fill rather than a solid accent block, and the "save" button
                # is an outline rather than solid black.
                for name in ("launchBg", "openBg", "saveBg", "launchInk", "saveInk"):
                    assert dark[name] != state[name], (
                        f"{name} 没跟着主题变: {state[name]} -> {dark[name]}"
                    )
                for name in ("launchBg", "openBg"):
                    assert state[name] != "rgba(0, 0, 0, 0)", (
                        f"浅色 {name} 应该是淡色填充而不是透明"
                    )
                # save is an outline: transparent fill on light.
                assert state["saveBg"] == "rgba(0, 0, 0, 0)", (
                    f"浅色保存按钮应为描边式: {state['saveBg']}"
                )

                # The choice survives a reload, and no wrong-theme flash: the
                # inline head script resolves it before app.js runs.
                page.reload(wait_until="domcontentloaded")
                page.wait_for_timeout(800)
                again = page.evaluate(probe)
                assert again["theme"] == "dark", again
                assert again["pref"] == "dark", again

                # "system" resolves to one of the two palettes and remembers
                # that "system" was the choice.
                page.locator("#settingsBtn").click()
                page.wait_for_timeout(300)
                page.locator(".theme-card[data-theme-choice='system']").click()
                page.wait_for_timeout(500)
                system = page.evaluate(probe)
                assert system["pref"] == "system", system
                assert system["theme"] in {"light", "dark"}, system
                assert system["selected"] == ["system"], system
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.skipif(not Path(CHROME).exists(), reason="Chrome not available")
def test_workspace_mode_and_split_screen_ui():
    """Clicking 'Muse 工作台' opens the secondary menu with single, proxy pool & split grid."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    with tempfile.TemporaryDirectory(prefix="zencloak-ws-ui-") as data_dir:
        proc = subprocess.Popen(
            [
                sys.executable, "-u", "-m", "zencloak",
                "--headless-ui", "--data-dir", data_dir,
            ],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            url = api_token = None
            for _ in range(120):
                line = proc.stdout.readline()
                if not line:
                    break
                match = re.search(r"http://127\.0\.0\.1:\d+", line)
                if match and url is None:
                    url = match.group(0)
                token_match = re.search(r"API token: (\S+)", line)
                if token_match and api_token is None:
                    api_token = token_match.group(1)
                if url and api_token:
                    break
            assert url and api_token, "UI server did not start"

            headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}
            for name in ("Muse主号", "Muse小号"):
                req = urllib.request.Request(
                    url + "/api/profiles",
                    headers=headers,
                    data=json.dumps({"name": name, "tags": ["muse"]}).encode(),
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=5).read()

            sub_source = """
proxies:
  - {name: US-Node-1, type: vless, server: 1.2.3.4, port: 443}
  - {name: JP-Node-2, type: ss, server: 5.6.7.8, port: 8388}
"""
            req = urllib.request.Request(
                url + "/api/proxy/subscriptions/import",
                headers=headers,
                data=json.dumps({"source": sub_source, "name": "CC池"}).encode(),
                method="POST",
            )
            urllib.request.urlopen(req, timeout=10).read()

            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=CHROME, headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                errors: list[str] = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.evaluate("localStorage.setItem('zencloak_api_token', %s)" % json.dumps(api_token))
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#modeWorkspaceBtn", timeout=10000)

                # Enter Muse Workspace from left sidebar
                page.locator("#modeWorkspaceBtn").click()
                page.wait_for_selector("#workspaceShell:not([hidden])", timeout=5000)
                assert page.locator(".ws-account-card").count() >= 2

                # Switch to Proxy Pool subtab and verify pool + nodes + bindings
                page.locator(".ws-subtab[data-ws-tab='proxy']").click()
                page.wait_for_selector("#wsViewProxy:not([hidden])", timeout=5000)
                page.wait_for_selector(".ws-pool-card", timeout=5000)
                page.wait_for_selector(".ws-node-chip", timeout=5000)
                assert "CC池" in page.locator("#wsPoolList").inner_text()
                assert page.locator(".ws-node-chip").count() == 2
                assert page.locator(".ws-bind-row").count() >= 2

                # Switch to Multi-Screen Workbench and verify 2-split -> 4-split
                page.locator(".ws-subtab[data-ws-tab='grid']").click()
                page.wait_for_selector("#wsViewGrid:not([hidden])", timeout=5000)
                assert page.locator(".ws-grid-cell").count() == 2

                page.locator("#wsGrid4Btn").click()
                page.wait_for_timeout(200)
                assert page.locator(".ws-grid-cell").count() == 4

                # Return to Profiles view
                page.locator("#wsReturnProfilesBtn").click()
                page.wait_for_selector(".app:not([hidden])", timeout=5000)
                assert errors == [], f"JS errors: {errors}"
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


@pytest.mark.skipif(not Path(CHROME).exists(), reason="Chrome not available")
def test_settings_tabs_remote_mcp_tokens_and_clone_local_ui():
    """Verify tabbed settings modal, per-AI token creation, and R6 clone-local button."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    with tempfile.TemporaryDirectory(prefix="zencloak-rmcp-ui-") as data_dir:
        proc = subprocess.Popen(
            [
                sys.executable, "-u", "-m", "zencloak",
                "--headless-ui", "--data-dir", data_dir,
            ],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        try:
            url = api_token = None
            for _ in range(120):
                line = proc.stdout.readline()
                if not line:
                    break
                match = re.search(r"http://127\.0\.0\.1:\d+", line)
                if match and url is None:
                    url = match.group(0)
                token_match = re.search(r"API token: (\S+)", line)
                if token_match and api_token is None:
                    api_token = token_match.group(1)
                if url and api_token:
                    break
            assert url and api_token, "UI server did not start"

            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=CHROME, headless=True)
                page = browser.new_page(viewport={"width": 1280, "height": 860})
                errors: list[str] = []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.evaluate("localStorage.setItem('zencloak_api_token', %s)" % json.dumps(api_token))
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#settingsBtn", timeout=10000)

                # 1. Fingerprint tab: R6 clone-local button works without error
                page.locator('.tab[data-tab="fingerprint"]').click()
                page.locator("#cloneLocalFpBtn").click()
                page.wait_for_timeout(300)

                # 2. Settings modal: switch to Remote MCP tab & create a per-AI token
                page.locator("#settingsBtn").click()
                page.wait_for_selector("#settingsModal:not([hidden])", timeout=5000)
                page.locator('.settings-tab[data-settings-tab="remote-mcp"]').click()
                page.wait_for_selector("#remoteMcpNewTokenName", state="visible", timeout=5000)
                page.locator("#remoteMcpNewTokenName").fill("UI测试Agent")
                page.locator("#remoteMcpCreateTokenBtn").click()
                page.wait_for_selector(".remote-mcp-token-name", timeout=5000)
                assert "UI测试Agent" in page.locator(".remote-mcp-token-name").first.inner_text()

                # 3. Settings modal: switch to Scheduled Tasks & Library/Sync tabs
                page.locator('.settings-tab[data-settings-tab="tasks"]').click()
                page.wait_for_selector("#taskCreateBtn", state="visible", timeout=5000)
                page.locator('.settings-tab[data-settings-tab="library-sync"]').click()
                page.wait_for_selector("#syncPushBtn", state="visible", timeout=5000)

                assert errors == [], f"JS errors: {errors}"
                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
