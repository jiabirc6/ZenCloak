"""Multi-window Synchronizer: mirrors Master profile actions to Slave profiles with human jitter."""

from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable


class WindowSynchronizer:
    """Replicates master-window interactions to slave windows with randomized delay."""

    def __init__(self, handlers: dict[str, Callable[..., Any]]) -> None:
        self._handlers = handlers
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state: dict[str, Any] = {
            "active": False,
            "master_id": None,
            "slave_ids": [],
            "jitter_min_ms": 50,
            "jitter_max_ms": 220,
            "events_replayed": 0,
            "last_error": None,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {**self._state, "slave_ids": list(self._state["slave_ids"])}

    def start(
        self,
        *,
        master_id: str,
        slave_ids: list[str],
        jitter_min_ms: int = 50,
        jitter_max_ms: int = 220,
    ) -> dict[str, Any]:
        master = str(master_id or "").strip()
        slaves = []
        seen: set[str] = {master}
        for s in slave_ids or []:
            sid = str(s or "").strip()
            if sid and sid not in seen:
                seen.add(sid)
                slaves.append(sid)
        if not master:
            raise ValueError("请选择一个主控档案")
        if not slaves:
            raise ValueError("请至少包含一个其他运行中的从控档案")
        jmin = min(max(int(jitter_min_ms), 0), 2000)
        jmax = min(max(int(jitter_max_ms), jmin), 3000)

        with self._lifecycle_lock:
            self._stop_unlocked()
            # Inject recorder on master active tab (with scroll capture enabled)
            self._handlers["recorder_start"](master, 0, True)

            with self._lock:
                self._stop_event.clear()
                self._state = {
                    "active": True,
                    "master_id": master,
                    "slave_ids": slaves,
                    "jitter_min_ms": jmin,
                    "jitter_max_ms": jmax,
                    "events_replayed": 0,
                    "last_error": None,
                }
                self._thread = threading.Thread(
                    target=self._poll_loop,
                    args=(master, list(slaves), jmin, jmax),
                    name="zencloak-synchronizer",
                    daemon=True,
                )
                self._thread.start()
                return self.status()

    def stop(self) -> dict[str, Any]:
        with self._lifecycle_lock:
            return self._stop_unlocked()

    def _stop_unlocked(self) -> dict[str, Any]:
        with self._lock:
            master = self._state.get("master_id")
            was_active = bool(self._state.get("active"))
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            self._state["active"] = False
            self._state["master_id"] = None
            self._state["slave_ids"] = []
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        if was_active and master:
            try:
                self._handlers["recorder_stop"](master, 0)
            except Exception:  # noqa: BLE001
                pass
        return self.status()

    def broadcast(
        self,
        profile_ids: list[str],
        *,
        steps: list[dict[str, Any]],
        jitter_min_ms: int = 50,
        jitter_max_ms: int = 220,
    ) -> dict[str, Any]:
        """Broadcast one-shot steps (goto / fill / click / press / scroll) to profiles."""
        targets = [str(p).strip() for p in (profile_ids or []) if str(p).strip()]
        if not targets:
            raise ValueError("没有可同步的目标档案")
        if not steps:
            raise ValueError("steps 不能为空")
        jmin = min(max(int(jitter_min_ms), 0), 2000)
        jmax = min(max(int(jitter_max_ms), jmin), 3000)

        def _send(pid: str) -> dict[str, Any]:
            if jmax > 0:
                time.sleep(random.uniform(jmin, jmax) / 1000.0)
            try:
                self._handlers["act_page"](
                    pid, 0, {"steps": steps, "return_snapshot": False}
                )
                return {"profile_id": pid, "ok": True}
            except Exception as exc:  # noqa: BLE001
                return {"profile_id": pid, "ok": False, "error": str(exc)[:160]}

        with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
            results = list(pool.map(_send, targets))
        return {
            "ok": all(r["ok"] for r in results),
            "results": results,
        }

    def _poll_loop(
        self,
        master: str,
        slaves: list[str],
        jmin: int,
        jmax: int,
    ) -> None:
        last_url: str | None = None
        while not self._stop_event.wait(0.25):
            try:
                polled = self._handlers["recorder_poll"](master, 0)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._state["last_error"] = str(exc)[:160]
                    self._state["active"] = False
                return
            steps = list((polled or {}).get("steps") or [])
            cur_url = (polled or {}).get("url")
            # Re-inject recorder automatically after full-page navigation
            if isinstance(polled, dict) and polled.get("installed") is False:
                try:
                    self._handlers["recorder_start"](master, 0, True)
                except Exception:  # noqa: BLE001
                    pass
            if cur_url and last_url is not None and cur_url != last_url:
                if str(cur_url).startswith(("http://", "https://")):
                    steps.insert(0, {"action": "goto", "url": cur_url})
            if cur_url:
                last_url = cur_url
            if not steps:
                continue

            def _replay(sid: str) -> None:
                if jmax > 0:
                    time.sleep(random.uniform(jmin, jmax) / 1000.0)
                try:
                    self._handlers["act_page"](
                        sid, 0, {"steps": steps, "return_snapshot": False}
                    )
                except Exception:  # noqa: BLE001
                    pass

            with ThreadPoolExecutor(max_workers=min(8, len(slaves))) as pool:
                list(pool.map(_replay, slaves))
            with self._lock:
                self._state["events_replayed"] = int(self._state["events_replayed"]) + len(steps)
