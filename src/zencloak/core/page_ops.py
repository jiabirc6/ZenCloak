"""In-browser page operations & fingerprint probe execution extracted from sessions.py."""

from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import urlsplit

from .health import PROBE_JS

RECORDER_START_JS = r"""(opts) => {
  const captureScroll = Boolean(opts && opts.captureScroll);
  if (window.__zcRecCleanup) {
    try { window.__zcRecCleanup(); } catch (_) {}
  }
  window.__zcRecordedSteps = [];
  const cssEscape = (s) => (window.CSS && CSS.escape) ? CSS.escape(s) : String(s).replace(/([^\w-])/g, '\\$1');
  const buildSelector = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return '#' + cssEscape(el.id);
    const tid = el.getAttribute && el.getAttribute('data-testid');
    if (tid) return `[data-testid="${tid.replace(/"/g, '\\"')}"]`;
    const dtest = el.getAttribute && el.getAttribute('data-test');
    if (dtest) return `[data-test="${dtest.replace(/"/g, '\\"')}"]`;
    const name = el.getAttribute && el.getAttribute('name');
    if (name && ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(el.tagName)) {
      return `${el.tagName.toLowerCase()}[name="${name.replace(/"/g, '\\"')}"]`;
    }
    const aria = el.getAttribute && el.getAttribute('aria-label');
    if (aria) return `${el.tagName.toLowerCase()}[aria-label="${aria.replace(/"/g, '\\"')}"]`;
    const parts = [];
    let cur = el;
    for (let depth = 0; cur && cur.nodeType === 1 && depth < 4; depth++) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) { parts.unshift('#' + cssEscape(cur.id)); break; }
      const parent = cur.parentElement;
      if (parent) {
        const sibs = Array.from(parent.children).filter((c) => c.tagName === cur.tagName);
        if (sibs.length > 1) part += `:nth-of-type(${sibs.indexOf(cur) + 1})`;
      }
      parts.unshift(part);
      cur = parent;
    }
    return parts.join(' > ');
  };
  const pushStep = (step) => {
    if (!Array.isArray(window.__zcRecordedSteps)) window.__zcRecordedSteps = [];
    if (window.__zcRecordedSteps.length >= 200) window.__zcRecordedSteps.shift();
    window.__zcRecordedSteps.push(step);
  };
  const onClick = (ev) => {
    const target = ev.target && ev.target.closest ? (ev.target.closest('button,a,input,select,textarea,[role="button"],[onclick]') || ev.target) : ev.target;
    const sel = buildSelector(target);
    if (sel) pushStep({ action: 'click', selector: sel });
  };
  const onChange = (ev) => {
    const el = ev.target;
    if (!el || !['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName)) return;
    if (el.type === 'password') return;
    const sel = buildSelector(el);
    if (sel) pushStep({ action: 'fill', selector: sel, value: String(el.value || '') });
  };
  const onKeyDown = (ev) => {
    if (ev.key === 'Enter') {
      const sel = buildSelector(ev.target);
      pushStep(sel ? { action: 'press', selector: sel, key: 'Enter' } : { action: 'press', key: 'Enter' });
    }
  };
  let lastScrollAt = 0;
  let lastScrollY = window.scrollY || 0;
  const onScroll = () => {
    if (!captureScroll) return;
    const now = Date.now();
    if (now - lastScrollAt < 500) return;
    const dy = Math.round((window.scrollY || 0) - lastScrollY);
    if (Math.abs(dy) < 40) return;
    lastScrollAt = now;
    lastScrollY = window.scrollY || 0;
    pushStep({ action: 'scroll', dy });
  };
  document.addEventListener('click', onClick, true);
  document.addEventListener('change', onChange, true);
  document.addEventListener('keydown', onKeyDown, true);
  if (captureScroll) window.addEventListener('scroll', onScroll, { passive: true });
  window.__zcRecCleanup = () => {
    document.removeEventListener('click', onClick, true);
    document.removeEventListener('change', onChange, true);
    document.removeEventListener('keydown', onKeyDown, true);
    if (captureScroll) window.removeEventListener('scroll', onScroll);
  };
  return { ok: true };
}"""

RECORDER_POLL_JS = r"""() => {
  const steps = Array.isArray(window.__zcRecordedSteps) ? window.__zcRecordedSteps.splice(0) : [];
  return { ok: true, installed: Boolean(window.__zcRecCleanup), steps, url: location.href };
}"""

RECORDER_STOP_JS = r"""() => {
  const steps = Array.isArray(window.__zcRecordedSteps) ? window.__zcRecordedSteps.splice(0) : [];
  if (window.__zcRecCleanup) {
    try { window.__zcRecCleanup(); } catch (_) {}
    window.__zcRecCleanup = null;
  }
  return { ok: true, steps, url: location.href };
}"""


def execute_probe(
    context: Any,
    session: dict[str, Any] | None = None,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Any:
    """Run ``PROBE_JS`` on a clean temporary ``about:blank`` page with nav-race retry."""
    if session is not None:
        session["_suppress_new_page_hook"] = True
    try:
        page = context.new_page()
    except Exception as exc:  # noqa: BLE001 - surfaced to run_probe caller
        if session is not None:
            session["_suppress_new_page_hook"] = False
        return exc
    try:
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                url = getattr(page, "url", "") or ""
                if url and url != "about:blank" and hasattr(page, "goto"):
                    page.goto("about:blank", wait_until="domcontentloaded")
                return page.evaluate(PROBE_JS)
            except Exception as exc:  # noqa: BLE001 - retry transient nav races
                last_exc = exc
                msg = str(exc).lower()
                is_nav_race = (
                    "execution context was destroyed" in msg
                    or "most likely because of a navigation" in msg
                )
                if not is_nav_race or attempt == 2:
                    return exc
                sleep_fn(1.0)
                if hasattr(page, "goto"):
                    try:
                        page.goto("about:blank", wait_until="domcontentloaded")
                    except Exception:  # noqa: BLE001
                        pass
        return last_exc
    finally:
        if session is not None:
            session["_suppress_new_page_hook"] = False
        try:
            page.close()
        except Exception:  # noqa: BLE001 - page may already be gone
            pass


def run_page_steps(
    page: Any,
    steps: list[dict[str, Any]],
    *,
    error_cls: type[Exception],
    return_snapshot: bool = True,
    max_chars: int = 12000,
) -> dict[str, Any]:
    """Execute a sequence of page actions in a single round-trip."""
    if not steps:
        raise error_cls("steps 不能为空")
    snapshot_text: str | None = None
    for step in steps:
        if not isinstance(step, dict):
            raise error_cls("每个步骤必须是对象")
        action = str(step.get("action") or "").strip().lower()
        if action == "goto":
            url = str(step.get("url") or "").strip()
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise error_cls("仅支持 http/https URL")
            page.goto(url, wait_until="domcontentloaded", timeout=15000)
        elif action == "click":
            selector = str(step.get("selector") or "").strip()
            if not selector:
                raise error_cls("click 缺少 selector")
            page.locator(selector).first.click(timeout=10000)
        elif action == "fill":
            selector = str(step.get("selector") or "").strip()
            if not selector:
                raise error_cls("fill 缺少 selector")
            value = "" if step.get("value") is None else str(step.get("value"))
            page.locator(selector).first.fill(value, timeout=10000)
        elif action == "press":
            key = str(step.get("key") or "").strip()
            if not key:
                raise error_cls("press 缺少 key")
            selector = str(step.get("selector") or "").strip()
            if selector:
                page.locator(selector).first.press(key, timeout=10000)
            else:
                page.keyboard.press(key)
        elif action == "wait":
            selector = str(step.get("selector") or "").strip()
            ms = int(step.get("ms") or 0)
            if selector:
                timeout_ms = min(ms if ms > 0 else 10000, 30000)
                page.locator(selector).first.wait_for(
                    state="visible", timeout=timeout_ms
                )
            else:
                page.wait_for_timeout(min(max(ms, 100), 10000))
        elif action == "scroll":
            dx = int(step.get("dx") or 0)
            dy = int(step.get("dy") or 400)
            try:
                if hasattr(page, "mouse") and hasattr(page.mouse, "wheel"):
                    page.mouse.wheel(dx, dy)
                else:
                    page.evaluate("([x, y]) => window.scrollBy(x, y)", [dx, dy])
            except Exception:  # noqa: BLE001
                page.evaluate("([x, y]) => window.scrollBy(x, y)", [dx, dy])
        elif action == "snapshot":
            snapshot_text = page.locator("body").aria_snapshot()[:max_chars]
        else:
            raise error_cls(f"未知页面动作: {action}")
    if return_snapshot and snapshot_text is None:
        snapshot_text = page.locator("body").aria_snapshot()[:max_chars]
    result: dict[str, Any] = {
        "url": page.url,
        "title": page.title(),
        "completed": len(steps),
    }
    if snapshot_text is not None:
        result["snapshot"] = snapshot_text
    return result


def execute_page_op(
    context: Any,
    item: dict[str, Any],
    *,
    error_cls: type[Exception],
) -> Any:
    """Execute one queued page operation (list/read/snapshot/act/screenshot/etc.)."""
    op = item["op"]
    try:
        pages = list(context.pages)
        if op == "list":
            return [
                {"index": position, "url": page.url, "title": page.title()}
                for position, page in enumerate(pages)
            ]
        index = item["index"]
        if index is None or index < 0 or index >= len(pages):
            raise error_cls(f"页面不存在（共 {len(pages)} 个，索引 {index}）")
        page = pages[index]
        if op == "read":
            text = page.inner_text("body", timeout=10000)
            limit = item["max_chars"] or 12000
            return {
                "url": page.url,
                "title": page.title(),
                "text": text[:limit],
            }
        if op == "snapshot":
            snap = page.locator("body").aria_snapshot()
            limit = item["max_chars"] or 12000
            return {
                "url": page.url,
                "title": page.title(),
                "snapshot": snap[:limit],
            }
        if op == "act":
            return run_page_steps(
                page,
                item.get("steps") or [],
                error_cls=error_cls,
                return_snapshot=bool(item.get("return_snapshot", True)),
                max_chars=item["max_chars"] or 12000,
            )
        if op == "locate":
            page.bring_to_front()
            return {"ok": True}
        if op == "reload":
            page.reload(wait_until="domcontentloaded", timeout=30000)
            return {"ok": True, "url": page.url}
        if op == "navigate":
            target_url = str(item.get("url") or "").strip()
            parsed = urlsplit(target_url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
                raise error_cls("仅支持 http/https URL")
            page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            return {"ok": True, "url": page.url}
        if op == "recorder_start":
            capture_scroll = bool(item.get("capture_scroll", False))
            res = page.evaluate(RECORDER_START_JS, {"captureScroll": capture_scroll})
            return {"ok": True, "url": page.url, **(res if isinstance(res, dict) else {})}
        if op == "recorder_poll":
            res = page.evaluate(RECORDER_POLL_JS)
            return res if isinstance(res, dict) else {"ok": True, "steps": []}
        if op == "recorder_stop":
            res = page.evaluate(RECORDER_STOP_JS)
            return res if isinstance(res, dict) else {"ok": True, "steps": []}
        if op == "clear_viewport":
            if hasattr(context, "new_cdp_session"):
                cdp = context.new_cdp_session(page)
                try:
                    cdp.send("Emulation.clearDeviceMetricsOverride")
                    return {"ok": True}
                finally:
                    cdp.detach()
            return {"ok": False}
        if op == "set_bounds":
            bounds = item.get("bounds") or {}
            if not hasattr(context, "new_cdp_session"):
                return {"ok": False}
            cdp = context.new_cdp_session(page)
            try:
                info = cdp.send("Browser.getWindowForTarget")
                window_id = info.get("windowId") if isinstance(info, dict) else None
                if window_id is not None:
                    cdp.send(
                        "Browser.setWindowBounds",
                        {"windowId": window_id, "bounds": bounds},
                    )
                    return {"ok": True}
            finally:
                cdp.detach()
            return {"ok": False}
        # op == "screenshot"
        if not item["path"]:
            raise error_cls("缺少截图保存路径")
        page.screenshot(path=item["path"], full_page=False)
        return {"path": item["path"]}
    except Exception as exc:  # noqa: BLE001 - surfaced to run_page_op caller
        return exc
