"""Single-instance lock.

On Windows, uses a per-data-dir Named Mutex (``CreateMutexW``) instead of an
``msvcrt.locking`` file lock. File locks stay wedged when a hard-exited
``pythonw``/``os._exit`` process lingers in the kernel waiting on a child
handle, forcing a reboot to clear ``zencloak.lock``. A Windows Named Mutex is
automatically marked ``WAIT_ABANDONED`` the instant its owning thread exits,
so a new launch cleanly takes over without ever getting stuck.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import sys
import threading
from ctypes import wintypes
from pathlib import Path

_WAIT_OBJECT_0 = 0x00000000
_WAIT_ABANDONED = 0x00000080

_INPROC_LOCK = threading.Lock()
_INPROC_HELD: set[str] = set()


def _mutex_name(path: Path) -> str:
    canonical = os.path.normcase(str(path.resolve()))
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    return f"Local\\ZenCloak-Instance-{digest}"


class InstanceLock:
    """Single-instance lock scoped to a data directory."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._handle: int | None = None
        self._name: str | None = None
        self._file_handle = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform != "win32":
            return self._acquire_file()

        name = _mutex_name(self.path)
        with _INPROC_LOCK:
            if name in _INPROC_HELD:
                return False

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [
                wintypes.LPVOID,
                wintypes.BOOL,
                wintypes.LPCWSTR,
            ]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.CreateMutexW(None, False, name)
            if not handle:
                return False

            wait_rc = kernel32.WaitForSingleObject(handle, 0)
            if wait_rc not in (_WAIT_OBJECT_0, _WAIT_ABANDONED):
                kernel32.CloseHandle(handle)
                return False

            self._handle = int(handle)
            self._name = name
            _INPROC_HELD.add(name)
            return True

    def release(self) -> None:
        if sys.platform != "win32":
            self._release_file()
            return
        with _INPROC_LOCK:
            handle = self._handle
            name = self._name
            self._handle = None
            self._name = None
            if name is not None:
                _INPROC_HELD.discard(name)
            if handle:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
                kernel32.ReleaseMutex.restype = wintypes.BOOL
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle.restype = wintypes.BOOL
                try:
                    # Win32 mutexes are thread-owned; ReleaseMutex only
                    # succeeds on the thread that acquired ownership.
                    if not kernel32.ReleaseMutex(handle):
                        import warnings

                        warnings.warn(
                            f"ReleaseMutex failed (err={ctypes.get_last_error()})",
                            RuntimeWarning,
                            stacklevel=2,
                        )
                finally:
                    kernel32.CloseHandle(handle)

    def _acquire_file(self) -> bool:
        import fcntl

        self.path.touch(exist_ok=True)
        handle = open(self.path, "r+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return False
        self._file_handle = handle
        return True

    def _release_file(self) -> None:
        if self._file_handle is None:
            return
        import fcntl

        handle = self._file_handle
        self._file_handle = None
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
