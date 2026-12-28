"""Cookie Robot: automated organic warm-up browsing for fresh profiles."""

from __future__ import annotations

import random
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from .proxy_uri import validate_public_http_url

COOKIE_ROBOT_PRESETS: dict[str, dict[str, Any]] = {
    "general": {
        "label": "综合国际常用站",
        "urls": [
            "https://www.wikipedia.org/",
            "https://github.com/explore",
            "https://stackoverflow.com/questions",
            "https://www.bbc.com/news",
            "https://news.ycombinator.com/",
        ],
    },
    "ecommerce": {
        "label": "跨境电商常用站",
        "urls": [
            "https://www.amazon.com/",
            "https://www.ebay.com/",
            "https://www.etsy.com/",
            "https://www.walmart.com/",
            "https://www.bestbuy.com/",
        ],
    },
    "social": {
        "label": "社媒与内容站",
        "urls": [
            "https://www.reddit.com/r/popular/",
            "https://www.imdb.com/",
            "https://medium.com/",
            "https://www.pinterest.com/ideas/",
            "https://www.quora.com/",
        ],
    },
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_warmup_urls(raw_urls: list[str] | str | None, preset: str | None = None) -> list[str]:
    candidates: list[str] = []
    if preset and preset in COOKIE_ROBOT_PRESETS:
        candidates.extend(COOKIE_ROBOT_PRESETS[preset]["urls"])
    if isinstance(raw_urls, str):
        for line in raw_urls.splitlines():
            line = line.strip()
            if line:
                candidates.append(line)
    elif isinstance(raw_urls, list):
        for item in raw_urls:
            s = str(item or "").strip()
            if s:
                candidates.append(s)
    cleaned: list[str] = []
    seen: set[str] = set()
    for url in candidates:
        safe = validate_public_http_url(url, label="养号网址", resolve_dns=False)
        if safe not in seen:
            seen.add(safe)
            cleaned.append(safe)
    if not cleaned:
        raise ValueError("请至少提供一个有效的养号网址或选择预设")
    return cleaned[:20]


class CookieRobotRunner:
    """Runs background warm-up browsing tasks per profile."""

    def __init__(self, handlers: dict[str, Callable[..., Any]]) -> None:
        self._handlers = handlers
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._stops: dict[str, threading.Event] = {}

    def status(self, profile_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(profile_id)
            if not job:
                return {"profile_id": profile_id, "status": "idle"}
            return dict(job)

    def stop(self, profile_id: str) -> dict[str, Any]:
        with self._lock:
            ev = self._stops.get(profile_id)
            if ev is not None:
                ev.set()
            job = self._jobs.get(profile_id)
            if job and job.get("status") == "running":
                job["status"] = "stopping"
            return dict(job) if job else {"profile_id": profile_id, "status": "idle"}

    def start(
        self,
        profile_id: str,
        *,
        urls: list[str] | str | None = None,
        preset: str | None = None,
        dwell_seconds: int = 8,
        scrolls: int = 3,
        headless: bool = True,
        auto_stop: bool = True,
    ) -> dict[str, Any]:
        url_list = normalize_warmup_urls(urls, preset=preset)
        dwell = min(max(int(dwell_seconds or 8), 2), 60)
        scroll_count = min(max(int(scrolls or 3), 1), 8)

        stop_ev = threading.Event()
        job: dict[str, Any] = {
            "profile_id": profile_id,
            "status": "running",
            "current_index": 0,
            "total": len(url_list),
            "current_url": None,
            "visited": 0,
            "failed": 0,
            "error": None,
            "started_at": _utc_now(),
            "finished_at": None,
        }
        with self._lock:
            existing = self._jobs.get(profile_id)
            if existing and existing.get("status") in {"running", "stopping"}:
                raise RuntimeError("该档案正在执行养号任务")
            self._jobs[profile_id] = job
            self._stops[profile_id] = stop_ev

        t = threading.Thread(
            target=self._run_worker,
            args=(profile_id, url_list, dwell, scroll_count, bool(headless), bool(auto_stop), stop_ev),
            name=f"cookie-robot-{profile_id}",
            daemon=True,
        )
        t.start()
        return dict(job)

    def _update(self, profile_id: str, **fields: Any) -> None:
        with self._lock:
            if profile_id in self._jobs:
                self._jobs[profile_id].update(fields)

    def _run_worker(
        self,
        profile_id: str,
        urls: list[str],
        dwell: int,
        scroll_count: int,
        headless: bool,
        auto_stop: bool,
        stop_ev: threading.Event,
    ) -> None:
        launched_here = False
        try:
            sessions = self._handlers["list_sessions"]() or []
            cur = next(
                (s for s in sessions if isinstance(s, dict) and s.get("profile_id") == profile_id),
                None,
            )
            cur_status = cur.get("status") if isinstance(cur, dict) else None
            if cur_status != "running":
                if cur_status != "launching":
                    self._handlers["launch_session"](profile_id, headless)
                    launched_here = True
                deadline = time.monotonic() + 30.0
                ready = False
                while time.monotonic() < deadline and not stop_ev.is_set():
                    s_list = self._handlers["list_sessions"]() or []
                    st = next(
                        (s.get("status") for s in s_list if isinstance(s, dict) and s.get("profile_id") == profile_id),
                        None,
                    )
                    if st == "running":
                        ready = True
                        break
                    if st in {"error", "stopped"}:
                        raise RuntimeError("档案启动失败或已退出")
                    stop_ev.wait(0.25)
                if not ready:
                    raise RuntimeError("养号已取消" if stop_ev.is_set() else "等待档案启动超时")

            visited = 0
            failed = 0
            page_index: int | None = None
            per_step_ms = max(800, int((dwell * 1000) / max(scroll_count, 1)))
            for idx, url in enumerate(urls, start=1):
                if stop_ev.is_set():
                    break
                self._update(profile_id, current_index=idx, current_url=url)
                try:
                    if page_index is None:
                        opened = self._handlers["open_url"](
                            profile_id, {"url": url, "background": True}
                        )
                        if isinstance(opened, dict) and opened.get("page_index") is not None:
                            page_index = int(opened["page_index"])
                        else:
                            raise RuntimeError("无法在后台打开养号标签页")
                    else:
                        self._handlers["act_page"](
                            profile_id,
                            page_index,
                            {"steps": [{"action": "goto", "url": url}], "return_snapshot": False},
                        )
                    for _ in range(scroll_count):
                        if stop_ev.is_set():
                            break
                        dy = random.randint(240, 720)
                        wait_ms = int(per_step_ms * random.uniform(0.7, 1.3))
                        self._handlers["act_page"](
                            profile_id,
                            page_index,
                            {
                                "steps": [
                                    {"action": "scroll", "dy": dy},
                                    {"action": "wait", "ms": min(wait_ms, 8000)},
                                ],
                                "return_snapshot": False,
                            },
                        )
                    visited += 1
                except Exception:  # noqa: BLE001 - continue warming remaining URLs
                    failed += 1
                self._update(profile_id, visited=visited, failed=failed)

            final_status = "stopped" if stop_ev.is_set() else "done"
            self._update(
                profile_id,
                status=final_status,
                current_url=None,
                finished_at=_utc_now(),
            )
        except Exception as exc:  # noqa: BLE001
            err_msg = str(getattr(exc, "detail", None) or exc)[:200]
            self._update(
                profile_id,
                status="error",
                error=err_msg,
                finished_at=_utc_now(),
            )
        finally:
            if launched_here and auto_stop:
                try:
                    self._handlers["stop_session"](profile_id)
                except Exception:  # noqa: BLE001
                    pass
