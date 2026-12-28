"""Lightweight Mini-RPA scheduled task runner backed by ZenCloak's act_page steps."""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .identifiers import is_valid_id
from .models import normalize_start_url


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_iso(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).timestamp()
    except ValueError:
        return None


class TaskScheduler:
    """Stores and executes periodic browser automation tasks (Mini-RPA)."""

    def __init__(
        self,
        *,
        data_dir: Path,
        handlers: dict[str, Callable[..., Any]],
        resolve_profile_name: Callable[[str | None], str | None],
    ) -> None:
        self.path = Path(data_dir) / "tasks.json"
        self._handlers = handlers
        self._resolve_profile_name = resolve_profile_name
        self._lock = threading.RLock()
        self._running_ids: set[str] = set()
        self._running_profiles: set[str] = set()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _read_unlocked(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [item for item in raw if isinstance(item, dict) and item.get("id")] if isinstance(raw, list) else []

    def _write_unlocked(self, tasks: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def _enrich(self, task: dict[str, Any]) -> dict[str, Any]:
        return {
            **task,
            "profile_name": self._resolve_profile_name(task.get("profile_id")),
            "running": task.get("id") in self._running_ids,
        }

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._enrich(t) for t in self._read_unlocked()]

    def create_task(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = " ".join(str(payload.get("name") or "").split()).strip()[:60]
        if not name:
            raise ValueError("任务名称不能为空")
        profile_id = str(payload.get("profile_id") or "").strip()
        if not is_valid_id(profile_id):
            raise ValueError("请选择有效的档案")
        raw_url = str(payload.get("url") or "").strip()
        url = normalize_start_url(raw_url) if raw_url else None
        steps = payload.get("steps") or []
        if not isinstance(steps, list):
            raise ValueError("steps 必须是数组")
        if not url and not steps:
            raise ValueError("请至少填写目标网址或执行步骤")
        try:
            interval = int(payload.get("interval_minutes") or 60)
        except (TypeError, ValueError) as exc:
            raise ValueError("执行间隔必须是整数分钟") from exc
        if not (5 <= interval <= 10080):
            raise ValueError("执行间隔必须在 5 到 10080 分钟（7 天）之间")

        task = {
            "id": uuid.uuid4().hex[:10],
            "name": name,
            "profile_id": profile_id,
            "url": url,
            "steps": steps,
            "interval_minutes": interval,
            "headless": bool(payload.get("headless", True)),
            "auto_stop": bool(payload.get("auto_stop", True)),
            "enabled": bool(payload.get("enabled", True)),
            "created_at": _utc_now(),
            "last_run_at": None,
            "last_status": None,
            "last_error": None,
        }
        with self._lock:
            tasks = self._read_unlocked()
            tasks.append(task)
            self._write_unlocked(tasks)
        return self._enrich(task)

    def update_task(self, task_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            tasks = self._read_unlocked()
            target = next((t for t in tasks if t["id"] == task_id), None)
            if target is None:
                raise KeyError("任务不存在")
            if "name" in patch and patch["name"] is not None:
                name = " ".join(str(patch["name"]).split()).strip()[:60]
                if not name:
                    raise ValueError("任务名称不能为空")
                target["name"] = name
            if "enabled" in patch:
                target["enabled"] = bool(patch["enabled"])
            if "headless" in patch:
                target["headless"] = bool(patch["headless"])
            if "auto_stop" in patch:
                target["auto_stop"] = bool(patch["auto_stop"])
            if "interval_minutes" in patch:
                try:
                    interval = int(patch["interval_minutes"])
                except (TypeError, ValueError) as exc:
                    raise ValueError("执行间隔必须是整数分钟") from exc
                if not (5 <= interval <= 10080):
                    raise ValueError("执行间隔必须在 5 到 10080 分钟之间")
                target["interval_minutes"] = interval
            if "url" in patch:
                raw_url = str(patch["url"] or "").strip()
                target["url"] = normalize_start_url(raw_url) if raw_url else None
            if "steps" in patch:
                if not isinstance(patch["steps"], list):
                    raise ValueError("steps 必须是数组")
                target["steps"] = patch["steps"]
            if not target.get("url") and not target.get("steps"):
                raise ValueError("请至少保留目标网址或执行步骤")
            self._write_unlocked(tasks)
            return self._enrich(target)

    def delete_task(self, task_id: str) -> None:
        with self._lock:
            tasks = self._read_unlocked()
            kept = [t for t in tasks if t["id"] != task_id]
            if len(kept) == len(tasks):
                raise KeyError("任务不存在")
            self._write_unlocked(kept)

    def _record_result(self, task_id: str, *, status: str, error: str | None = None) -> dict[str, Any] | None:
        with self._lock:
            tasks = self._read_unlocked()
            target = next((t for t in tasks if t["id"] == task_id), None)
            if target is None:
                return None
            target["last_run_at"] = _utc_now()
            target["last_status"] = status
            target["last_error"] = (" ".join(str(error).split())[:200]) if error else None
            self._write_unlocked(tasks)
            return self._enrich(target)

    def run_task_now(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            tasks = self._read_unlocked()
            task = next((t for t in tasks if t["id"] == task_id), None)
            if task is None:
                raise KeyError("任务不存在")
            pid = task["profile_id"]
            if task_id in self._running_ids:
                raise RuntimeError("该任务正在运行中")
            if pid in self._running_profiles:
                raise RuntimeError("该档案已有其他定时任务正在运行")
            self._running_ids.add(task_id)
            self._running_profiles.add(pid)

        launched_here = False
        try:
            # Check if session is already running or launching
            sessions_list = self._handlers["list_sessions"]() or []
            cur = next(
                (s for s in sessions_list if isinstance(s, dict) and s.get("profile_id") == pid),
                None,
            )
            cur_status = cur.get("status") if isinstance(cur, dict) else None
            if cur_status != "running":
                if cur_status != "launching":
                    self._handlers["launch_session"](pid, bool(task.get("headless", True)))
                    launched_here = True
                deadline = time.monotonic() + 30.0
                ready = False
                while time.monotonic() < deadline and not self._stop_event.is_set():
                    s_list = self._handlers["list_sessions"]() or []
                    st = next(
                        (s.get("status") for s in s_list if isinstance(s, dict) and s.get("profile_id") == pid),
                        None,
                    )
                    if st == "running":
                        ready = True
                        break
                    if st in {"error", "stopped"}:
                        raise RuntimeError("档案启动失败或已退出")
                    self._stop_event.wait(0.2)
                if not ready:
                    raise RuntimeError(
                        "调度器已停止" if self._stop_event.is_set() else "等待档案启动超时（30s）"
                    )

            page_index = 0
            if task.get("url"):
                opened = self._handlers["open_url"](
                    pid, {"url": task["url"], "background": True}
                )
                if isinstance(opened, dict) and opened.get("page_index") is not None:
                    page_index = int(opened["page_index"])
            if task.get("steps"):
                self._handlers["act_page"](
                    pid,
                    page_index,
                    {"steps": task["steps"], "return_snapshot": False},
                )
            updated = self._record_result(task_id, status="ok", error=None)
            return updated or self._enrich(task)
        except Exception as exc:  # noqa: BLE001
            err_msg = str(getattr(exc, "detail", None) or exc)
            self._record_result(task_id, status="error", error=err_msg)
            raise
        finally:
            if launched_here and task.get("auto_stop", True):
                try:
                    self._handlers["stop_session"](pid)
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                self._running_ids.discard(task_id)
                self._running_profiles.discard(pid)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop, name="zencloak-scheduler", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=3.0)

    def _loop(self) -> None:
        while not self._stop_event.wait(30.0):
            now = time.time()
            due_ids: list[str] = []
            with self._lock:
                for t in self._read_unlocked():
                    if not t.get("enabled") or t["id"] in self._running_ids:
                        continue
                    last_ts = _parse_iso(t.get("last_run_at"))
                    interval_sec = int(t.get("interval_minutes") or 60) * 60
                    if last_ts is None or (now - last_ts) >= interval_sec:
                        due_ids.append(t["id"])
            for tid in due_ids:
                if self._stop_event.is_set():
                    break
                try:
                    self.run_task_now(tid)
                except Exception:  # noqa: BLE001 - error already recorded on task
                    pass
